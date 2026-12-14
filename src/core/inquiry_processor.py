from __future__ import annotations
import logging
import unicodedata
import re
import uuid
from datetime import datetime, timedelta

from src.ai.content_checker import ContentChecker
from src.ai.draft_generator import DraftGenerator
from src.core.models import STATUS_AWAITING_SEND, Inquiry, Property
from src.core.reflection import Reflection, identify
from src.email_builder import template_store as ts
from src.email_builder.assembler import EmailAssembler
from src.email_builder.send_gate import (
    GATE_AUTO, GATE_BLOCKED, GATE_CONFIRM, SendGate, is_business_hours
)
from src.integrations.gmail_client import GmailClient
from src.integrations.sheets_client import HOURS_NOTE_KEY, SheetsClient
from src.integrations.wp_client import WordPressClient
from src.matching import area, portal_matcher, scoring_config
from src.matching.property_scorer import PropertyScorer

logger = logging.getLogger(__name__)

# Explicit phrases only. 「不要」 alone appears in ordinary replies (「保証人は不要
# ですか」), and mistaking that for an opt-out would silently cut off a live lead.
_OPT_OUT_PHRASES = ("配信停止", "配信不要", "配信を停止", "送信停止", "停止希望",
                    "今後の連絡は不要", "連絡不要", "unsubscribe")


def _is_opt_out(body: str) -> bool:
    """Is this reply asking us to stop mailing?"""
    text = unicodedata.normalize("NFKC", str(body or "")).lower()
    return any(p.lower() in text for p in _OPT_OUT_PHRASES)

# imap_tools yields a 1900-01-01 sentinel when the Date header is missing or
# unparseable. It is truthy, so it used to be stored verbatim.
_EARLIEST_PLAUSIBLE_YEAR = 2000

# 問い合わせ物件 column, rewritten when a portal name resolves to a building.
_PROPERTY_NAME_COL = 5
_PROPERTY_URL_COL = 6

# The AI-written 来店誘導前の一言 (spec 7-3) was withdrawn on the client's
# instruction: the generated sentence read unnaturally and they asked for it
# to be dropped outright rather than replaced. Set True to reinstate.
_INCLUDE_VISIT_INVITATION = False


def _received_at(raw: dict) -> datetime:
    """The message's Date, or now when it is absent or implausible."""
    dt = raw.get("date")
    if not isinstance(dt, datetime) or dt.year < _EARLIEST_PLAUSIBLE_YEAR:
        return datetime.now()
    return dt


_PROP_URL_PATTERN = re.compile(r"https?://rentmagazine\.jp/\S+")
# Property name in Japanese/ASCII quotes — the most common way customers refer
# to a listing, e.g. 「都市生活を楽しみたい方に」の物件を内見希望です。
_PROP_QUOTED_PATTERN = re.compile(r"[「『\"”]([^「」『』\"”\n\r]{2,40})[」』\"”]")
# Labelled name with an explicit separator (portal/forwarded formats).
# Requires a real separator after the label so it can't grab "について" from "物件について".
_PROP_NAME_PATTERN = re.compile(
    r"(?:物件名|お問い合わせ物件|問い合わせ物件|ご希望物件)[：:　][\s]*([^\n\r「」]{2,40})"
)


class InquiryProcessor:
    """
    Orchestrates the full pipeline for one polling cycle:
    fetch → parse → NG check → property lookup → AI draft → NG check → send gate.
    """

    # Published-status memories, declared on the class as well as in __init__
    # because several tests build a processor with __new__; a missing attribute
    # here would abort the cycle rather than skip a diagnostic.
    _last_config_status = None

    def __init__(
        self,
        gmail: GmailClient,
        sheets: SheetsClient,
        wp: WordPressClient,
        checker: ContentChecker,
        generator: DraftGenerator,
        scorer: PropertyScorer,
        gate: SendGate,
        company: dict,
        followup_cfg: dict | None = None,
        wp_refresh_minutes: int = 30,
        templates=None,
        notify_cfg: dict | None = None,
    ):
        self._gmail = gmail
        self._sheets = sheets
        self._wp = wp
        self._checker = checker
        self._generator = generator
        self._scorer = scorer
        self._gate = gate
        self._company = company
        self._wp_refresh_minutes = int(wp_refresh_minutes)
        self._templates = templates
        self._last_template_status = None
        self._last_ai_status = None
        self._last_config_status = None
        # Fault notification. The recipient normally comes from the 設定 sheet
        # so it can be changed without a deploy, but a Sheets outage is exactly
        # when a notice matters most and that sheet is what is unreachable —
        # hence the cache and the settings.yaml fallback behind it.
        notify_cfg = notify_cfg or {}
        self._notify_fallback = str(notify_cfg.get("fallback_address") or "").strip()
        self._stall_cycles = max(1, int(notify_cfg.get("stall_cycles") or 3))
        self._notify_interval = int(notify_cfg.get("interval_seconds") or 0)
        # Refreshed once per cycle; added to immediately when an opt-out arrives
        # so a later mail in the same batch already sees it.
        self._suppressed: set[str] = set()
        # 取引態様 display, re-read each cycle from the 設定 sheet so the client
        # can act on their adviser's answer without a deploy. Default on: the
        # statutory duty is on us until they establish otherwise.
        self._show_deal_type = True
        # Replaced each cycle from the 設定 sheet. The defaults are the agreed
        # specification, so selection still works before the first read and if
        # the sheet is unreadable.
        self._scoring = scoring_config.ScoringConfig()
        # The emergency stop, re-read each cycle. False here rather than True so
        # a processor built for a test does not refuse to send; production sets
        # it from the sheet before the first mail is drafted.
        self._halted = False
        # The operator's 営業時間外案内文. None means the 設定 row is absent and the
        # built-in wording applies; "" means they emptied it deliberately.
        self._hours_note: str | None = None
        followup_cfg = followup_cfg or {}
        self._followup_enabled = followup_cfg.get("enabled", False)
        steps = followup_cfg.get("steps", [{"days": 2}])
        self._followup_first_days = int(steps[0]["days"]) if steps else 2

    # Returned by _poll_once when the template check stopped the cycle. That
    # halt is already mailed by _templates_ready and shown as a red banner in
    # the panel, so it must not raise the generic stall notice as well — but it
    # is not a healthy cycle either, so it leaves the counter untouched.
    _TEMPLATE_HALT = "__template_halt__"

    # Class-level defaults: several tests build a processor with __new__ and
    # never run __init__, and a notice must not fail on a missing attribute.
    _notify_fallback = ""
    _notify_to_cache = ""
    _stall_cycles = 3
    _notify_interval = 0
    _consecutive_skips = 0
    _last_skip_reason: str | None = None
    _stall_notified = False

    def run_cycle(self) -> None:
        """Called once per poll interval.

        Runs the cycle, then accounts for how it went. The service survives
        every fault by design — it logs and polls again — so without this a
        lasting Sheets outage is indistinguishable from a quiet week to anyone
        not reading the log (client, 2026-12-01).
        """
        # Cleared each cycle so a sheet that has been tidied stops being
        # reported; the reads below set it again if the problem is still there.
        self._sheets.sheet_shape_warning = None
        try:
            reason = self._poll_once()
        except Exception as e:
            # main.py keeps its own backstop; catching here is what lets a
            # cycle that raises every time count towards the stall notice.
            logger.exception("Unexpected error in poll cycle: %s", e)
            reason = f"予期しないエラー（{e.__class__.__name__}）"
        self._record_cycle_outcome(reason)

    def _poll_once(self) -> str | None:
        """One cycle. None when it completed, otherwise why it was skipped."""
        logger.info("─── Poll cycle start ───")

        # Refresh the NG word list first. Without it nothing can be screened, so
        # skip the whole cycle rather than process mail unchecked. Mail stays
        # unread because the IMAP fetch below never runs.
        try:
            self._checker.reload_ng_words(self._sheets.read_ng_words())
        except Exception as e:
            logger.error("Could not load NG words (%s) — skipping this cycle so "
                         "no mail is processed unscreened", e)
            return "NGワードリストを読み取れませんでした（スプレッドシート）"

        if not self._templates_ready():
            # Stop before reading any mail. Nothing is recorded and nothing is
            # sent, so fixing the sheet is the entire repair: the next cycle
            # picks these reflections up from the mailbox as usual. The client
            # chose this over silently reverting to the built-in wording, which
            # they would have had no way to notice (2026-10-07).
            return self._TEMPLATE_HALT

        try:
            self._suppressed = self._sheets.read_suppressed()
        except Exception:
            # Fail closed would mean mailing nobody; fail open would mean mailing
            # someone who asked us to stop. Neither is acceptable, so skip the
            # cycle: the mail stays unread and is picked up once Sheets recovers.
            logger.exception("Could not read the suppression list — skipping cycle")
            return "配信停止リストを読み取れませんでした（スプレッドシート）"

        self._show_deal_type = self._sheets.read_config_value(
            "取引態様をメールに表示") .strip().lower() not in ("false", "no", "off", "いいえ")

        # Read before anything is drafted, so a stop pulled mid-cycle takes
        # effect on the next cycle rather than part-way through this one.
        self._halted = self._sheets.read_send_halted()
        if self._halted:
            logger.warning("全自動送信停止 is set — every mail this cycle will "
                           "wait for confirmation")
        self._publish_config_health()
        self._hours_note = self._sheets.read_config_text(HOURS_NOTE_KEY)

        # Selection thresholds live in the 設定 sheet so the client can tune them
        # without a deploy. Re-read every cycle: an edit should take effect on
        # the next poll rather than at the next restart.
        self._scoring = scoring_config.from_sheet(self._sheets.read_config_value)
        self._scorer.set_config(self._scoring)

        self._refresh_listings()
        self._sweep_interrupted()

        try:
            emails = self._gmail.fetch_recent()
        except Exception as e:
            logger.error("IMAP fetch failed — skipping this cycle: %s", e)
            return "メールを受信できませんでした（Gmail）"
        logger.info("Fetched %d email(s) to consider", len(emails))

        auto_conditions = self._sheets.read_auto_send_conditions()
        try:
            seen_ids = self._sheets.read_seen_message_ids()
        except Exception as e:
            # Carrying on without the set was the wrong trade-off: it re-ingests
            # every reflection still inside the lookback window as a fresh row,
            # which is what a single Sheets 500 did on 2026-11-26, duplicating
            # thirteen inquiries at once. Nothing is lost by stopping instead —
            # the fetch marks no mail seen and the window is days wide, so the
            # next cycle sees exactly the same mail a few minutes later.
            logger.error("Could not read recorded Message-IDs (%s) — skipping "
                         "this cycle rather than risk duplicate rows; the next "
                         "cycle will re-read the same mail", e)
            return "受信メッセージIDを読み取れませんでした（スプレッドシート）"

        for raw in emails:
            try:
                self._process_one(raw, auto_conditions, seen_ids)
            except Exception as e:
                logger.exception("Unhandled error processing email uid=%s: %s",
                                 raw.get("uid"), e)

        logger.info("─── Poll cycle end ───")
        return None

    TEMPLATE_STATUS_KEY = "テンプレート状態"
    _TEMPLATE_OK = "正常"
    CONFIG_STATUS_KEY = "設定読み取り状態"

    def _publish_config_health(self) -> None:
        """Say in the sheet why the 設定 sheet is not being read cleanly.

        A settings read that fails holds every mail, and until now it did so in
        the log only: the client switched auto-send on, nothing sent, and the
        reason was invisible to them for a day (client, 2026-12-11). Published
        and mailed on change, like the template and AI statuses.
        """
        if getattr(self._sheets, "halt_from_error", False):
            status = ("設定シートを読み取れないため、安全側として自動送信を停止して"
                      "います。復旧すると自動的に再開します")
        elif getattr(self._sheets, "sheet_shape_warning", None):
            status = (f"シート「{self._sheets.sheet_shape_warning}」で、見出しの"
                      "ない列に値が入力されています。見出しのある列のみ読み取って"
                      "動作していますが、不要な値は削除してください")
        else:
            status = self._TEMPLATE_OK
        if status == self._last_config_status:
            return
        if self._last_config_status is not None:
            self._notify_admin("設定読み取り", status)
        try:
            self._sheets.set_config(self.CONFIG_STATUS_KEY, status,
                                    "設定シートの読み取り状況（システムが自動更新）")
        except Exception:
            logger.exception("Could not publish %s", self.CONFIG_STATUS_KEY)
        self._last_config_status = status

    def _templates_ready(self) -> bool:
        """Re-read the templates and publish their health. False stops the cycle.

        Only the 1st mail gates ingestion — a broken 2nd template must not stop
        new inquiries being answered. Follow-ups check their own kind before
        sending.
        """
        if self._templates is None:
            return True
        self._templates.refresh()
        errors = self._templates.all_errors()
        status = self._TEMPLATE_OK
        if errors:
            status = " / ".join(f"{kind}: {'; '.join(msgs)}"
                                for kind, msgs in errors.items())
        # Published separately: "the AI check could not run" is an operational
        # problem the client must fix (API credit), not a fault in their wording,
        # and showing it as a template error sent them hunting for bad text that
        # was never there.
        ai_status = ("AI判定を実行できませんでした（Claude APIの残高不足などが考えられます）。"
                     "NGワードの検査のみ実施しています。"
                     if self._templates.check_unavailable() else self._TEMPLATE_OK)
        if ai_status != self._last_ai_status:
            self._sheets.set_config("AI判定状態", ai_status,
                                    "差別表現チェックの実行状況（システムが自動更新）")
            if self._last_ai_status is not None:
                # Only on a change, and never on the first cycle after a restart
                # — otherwise every deploy would mail during an ongoing outage.
                self._notify_admin("AI判定", ai_status)
            self._last_ai_status = ai_status

        if status != self._last_template_status:
            if self._last_template_status is not None:
                self._notify_admin("テンプレート", status)
            # Written only on change: the panel reads this, and rewriting an
            # unchanged cell every five minutes is pointless Sheets traffic.
            self._sheets.set_config(self.TEMPLATE_STATUS_KEY, status,
                                    "メールテンプレートの検証結果（システムが自動更新）")
            self._last_template_status = status
        blocking = self._templates.blocking_errors(ts.FIRST)
        if blocking:
            logger.error("1st mail template is unusable — skipping this cycle: %s",
                         "; ".join(blocking))
            return False
        return True

    def _defer_unjudged(self, inquiry: Inquiry, stage: str,
                        seen_ids: set[str] | None = None) -> None:
        """Put an inquiry back rather than recording it as rejected.

        A check that could not run says nothing about the mail. Leaving the row
        as NG検出 would be a verdict we never reached, and worse, a recorded
        Message-ID is skipped on every later cycle — so the inquiry would stay
        stuck after the cause was fixed. Removing the row returns it to the
        state of not yet processed, and the next cycle picks it up from the
        mailbox once judgement is possible again.
        """
        logger.warning("Inquiry %s could not be judged (%s) — deferring to a "
                       "later cycle", inquiry.id, stage)
        try:
            self._sheets.delete_inquiry_row(inquiry.id)
        except Exception:
            # Left in place: still visible to staff, just not auto-retried.
            logger.exception("Could not defer inquiry %s", inquiry.id)
            return
        # Let this cycle's dedup forget it too, or the same mail appearing again
        # in this batch would be skipped as already recorded.
        if seen_ids is not None:
            seen_ids.discard((inquiry.message_id or "").strip())

    def _record_cycle_outcome(self, reason: str | None) -> None:
        """Count skipped cycles, and tell someone once they keep adding up.

        One skip is routine and self-healing: no mail is marked read, so the
        next cycle re-reads it minutes later. What needs a person is the same
        fault stopping cycle after cycle, because the IMAP fetch only looks
        back seven days — past that a reflection stops being recoverable.
        """
        if reason == self._TEMPLATE_HALT:
            # Reported by its own route; neither counted nor treated as healthy.
            return

        if reason is None:
            if self._stall_notified:
                self._send_notice(
                    "【反響メール自動化】処理が復旧しました",
                    "反響の取り込みおよびメール送信が正常に再開しました。\n\n"
                    "見送っていた反響は、受信から7日以内のものであれば"
                    "自動的に取り込まれます。")
                self._stall_notified = False
            self._consecutive_skips = 0
            self._last_skip_reason = None
            return

        self._consecutive_skips += 1
        self._last_skip_reason = reason
        logger.warning("Cycle skipped (%s) — %d consecutive, notifying at %d",
                       reason, self._consecutive_skips, self._stall_cycles)
        if self._stall_notified or self._consecutive_skips < self._stall_cycles:
            # Already reported, or not yet a pattern worth mailing about. Sent
            # on the transition only, so a day-long outage mails once.
            return

        elapsed = ""
        if self._notify_interval > 0:
            minutes = self._consecutive_skips * self._notify_interval // 60
            elapsed = f"（約{minutes}分）"
        self._send_notice(
            "【反響メール自動化】処理が継続して見送られています",
            "エラーが続いているため、反響の取り込みおよびメール送信を"
            "見送っています。\n\n"
            f"原因：{reason}\n"
            f"連続回数：{self._consecutive_skips}回{elapsed}\n\n"
            "反響メールはメールボックスに残っており、受信から7日以内であれば"
            "復旧後に自動的に取り込まれます。7日を超えて継続した場合は"
            "取り込めない反響が生じる可能性がありますので、ご確認ください。")
        self._stall_notified = True

    def _notify_address(self) -> str:
        """Where faults are mailed — including when Sheets itself is the fault.

        The address lives in the 設定 sheet, which is unreachable in precisely
        the outage most worth reporting. So every address read successfully is
        remembered, with the copy in settings.yaml behind that. A blank cell is
        not a failure: it is the operator switching notices off, and it still
        does exactly that.
        """
        try:
            to = str(self._sheets.read_config_value("通知先メールアドレス") or "").strip()
        except Exception:
            logger.warning("通知先メールアドレス could not be read — using the last "
                           "known address so a Sheets outage still reports itself")
            return self._notify_to_cache or self._notify_fallback
        if to:
            self._notify_to_cache = to
        return to

    def _send_notice(self, subject: str, body: str) -> None:
        """Send one system notice. Never raises — the cycle matters more."""
        to = self._notify_address()
        if not to:
            return
        body += ("\n\n管理画面： http://49.212.137.14/\n\n"
                 "※このメールはシステムが自動送信しています。")
        try:
            self._gmail.send(to, subject, EmailAssembler.wrap_html(body), "")
            logger.info("Notified %s: %s", to, subject)
        except Exception:
            # Never let a failed notice break the cycle that raised it.
            logger.exception("Could not send the admin notification")

    def _notify_admin(self, subject_tag: str, status: str) -> None:
        """Mail the operator when a system-level status changes.

        The panel banner only helps someone who happens to open the panel. An
        exhausted API key halts every reply, so it has to reach a person who is
        not looking. Sent on transitions only, so a lasting fault does not mail
        every five minutes.
        """
        recovered = status == self._TEMPLATE_OK
        subject = (f"【反響メール自動化】{subject_tag}が復旧しました" if recovered
                   else f"【反響メール自動化】{subject_tag}に問題が発生しています")
        self._send_notice(
            subject,
            f"{subject_tag}の状態が変化しましたのでお知らせします。\n\n"
            f"現在の状態：{status}")

    def _refresh_listings(self) -> None:
        """Re-read WordPress when the cached listings have aged out.

        The scorer is rebuilt in step: it keeps its own DataFrame, so refreshing
        only the client would leave alternative suggestions drawn from the
        startup snapshot.
        """
        try:
            if self._wp.refresh_if_stale(self._wp_refresh_minutes):
                self._scorer.reload(self._wp.properties)
        except Exception as e:
            # Never abort a cycle over this — the previous snapshot is still
            # serviceable, and mail waiting to be read matters more.
            logger.exception("Listing refresh failed: %s", e)

    def _sweep_interrupted(self) -> None:
        """Flag rows left mid-processing by a crash or restart as 処理中断.

        処理中 is written for a second or two between drafting and the send gate,
        and rows are processed one at a time in this process — so nothing is
        legitimately 処理中 when a new cycle begins. Anything still there was
        interrupted, and would otherwise sit unnoticed and unsent forever.
        """
        try:
            rows = self._sheets.read_inquiries()
        except Exception as e:
            logger.error("Could not scan for interrupted rows: %s", e)
            return
        for rec in rows:
            if str(rec.get("ステータス", "")).strip() != "処理中":
                continue
            iid = str(rec.get("ID", "")).strip()
            if not iid:
                continue
            logger.warning("Inquiry %s was left mid-processing → 処理中断", iid)
            self._sheets.update_status(iid, "処理中断")
            self._sheets.write_review_log(
                iid, "前回の処理が中断されました（要手動確認）", "")

    def _is_suppressed(self, email: str) -> bool:
        return bool(email) and email.strip().lower() in self._suppressed

    def _already_marked_replied(self, inquiry_id: str) -> bool:
        """Has this inquiry already been recorded as replied-to?"""
        try:
            rec = self._sheets.get_inquiry(inquiry_id) or {}
        except Exception as e:
            # Unknown: treat as not yet marked. Re-recording a reply is harmless;
            # missing one would keep chasing a customer who already answered.
            logger.warning("Could not read inquiry %s: %s", inquiry_id, e)
            return False
        return (str(rec.get("ステータス", "")).strip() == "返信あり"
                and str(rec.get("追客ステータス", "")).strip() == "追客停止")

    def _process_one(self, raw: dict, auto_conditions: dict,
                     seen_ids: set[str] | None = None) -> None:
        # ── Step 1: reply detection ──────────────────────────────────────────
        in_reply_to = raw.get("in_reply_to", "").strip()
        if in_reply_to:
            orig_id = self._sheets.find_inquiry_by_message_id(in_reply_to)
            if orig_id:
                # Always stop here — this mail is a reply, never a new inquiry.
                # Acting is guarded separately: the mailbox is now re-scanned in
                # full every cycle, so the same reply is seen over and over and
                # would otherwise rewrite the row and re-log every few minutes.
                # An opt-out must outlive this inquiry. Stopping the follow-up
                # alone would let the same person start a fresh sequence by
                # enquiring about another property, after asking us to stop.
                if _is_opt_out(raw.get("body", "")):
                    sender = (raw.get("from_addr") or "").strip()
                    if sender:
                        self._sheets.add_suppressed(sender, "お客様からの配信停止希望")
                        self._suppressed.add(sender.lower())

                if not self._already_marked_replied(orig_id):
                    self._sheets.update_status(orig_id, "返信あり")
                    self._sheets.stop_followup(orig_id)
                    logger.info("Customer replied to inquiry %s → followup stopped",
                                orig_id)
                return

        # ── Step 2: is this a reflection at all? ─────────────────────────────
        # Positive identification. Anything that is not a recognised reflection
        # format (vendor mail, portal notices, the 解約 form) is ignored outright
        # rather than drafted a reply and surfaced as 自動送信可.
        reflection = identify(raw)
        if reflection is None:
            logger.info("Not a reflection — skipped: from=%s subject=%s",
                        raw.get("from_addr"), (raw.get("subject") or "")[:60])
            return

        # Already recorded? Re-reading the same mail must not create a second
        # row — sending both would mail the customer the identical reply twice.
        message_id = (raw.get("message_id") or "").strip()
        if message_id and seen_ids and message_id in seen_ids:
            logger.info("Already recorded, skipping: %s (%s)",
                        message_id, (raw.get("subject") or "")[:40])
            return

        inquiry = self._build_inquiry(raw, reflection)
        logger.info("Processing inquiry %s from %s", inquiry.id, inquiry.customer_email)
        if message_id and seen_ids is not None:
            seen_ids.add(message_id)

        # ── Step 3: write initial row ────────────────────────────────────────
        self._sheets.write_inquiry(inquiry)

        # Asked us to stop. Record the enquiry so staff can see it arrived, but
        # write no draft: a draft on screen invites someone to press send.
        if self._is_suppressed(inquiry.customer_email):
            logger.info("Inquiry %s is from a suppressed address → 配信停止",
                        inquiry.id)
            self._sheets.update_status(inquiry.id, "配信停止")
            self._sheets.write_review_log(
                inquiry.id, "配信停止をご希望のお客様のため送信しません", "")
            return

        # No reply address means nothing downstream can succeed — bail out before
        # spending any Claude calls on a draft that could never be sent.
        if not inquiry.customer_email:
            logger.warning("Inquiry %s has no sender address → 要確認", inquiry.id)
            self._sheets.update_status(inquiry.id, "要確認")
            self._sheets.write_review_log(inquiry.id, "送信先メールアドレスなし", "")
            return

        # ── Step 4: check incoming email body ────────────────────────────────
        body_check = self._checker.check(inquiry.raw_body)
        if body_check.check_failed:
            self._defer_unjudged(inquiry, "受信メール", seen_ids)
            return
        if not body_check.is_clean:
            inquiry.ng_hits = body_check.ng_hits
            inquiry.discriminatory_flag = body_check.discriminatory
            inquiry.discriminatory_reason = body_check.discriminatory_reason
            inquiry.ng_category = body_check.ng_hits[0].category if body_check.ng_hits else ""
            self._sheets.update_status(inquiry.id, "NG検出")
            ng_str = ", ".join(h.word for h in body_check.ng_hits)
            reason = " / ".join(r for r in (body_check.discriminatory_reason,
                                            body_check.complaint_reason) if r)
            self._sheets.update_ng_result(inquiry.id, ng_str,
                                          inquiry.ng_category, reason)
            self._sheets.write_review_log(inquiry.id,
                                          f"受信メールNG: {reason}", ng_str)
            logger.info("Inquiry %s → NG検出 (incoming body)", inquiry.id)
            return

        # ── Step 5: property lookup ──────────────────────────────────────────
        matched, is_vacant = self._lookup_property(inquiry, reflection)
        inquiry.matched_property = matched
        inquiry.is_vacant = is_vacant
        # Initial row was written before lookup — update 空室有無 once we know it
        self._sheets.update_vacancy(
            inquiry.id,
            "あり" if is_vacant else ("なし" if is_vacant is False else "不明"))

        # ── Step 6: AI draft generation → full assembled email body ──────────
        try:
            subject, body_plain, body_html, ai_segments = self._build_email(
                inquiry, reflection)
        except Exception as e:
            # Catch everything, not just the generator's RuntimeError: a scoring
            # or property-data failure here would otherwise fall through to the
            # caller's catch-all and leave the row silently stuck at 未対応.
            logger.exception("Draft build failed for %s: %s", inquiry.id, e)
            self._sheets.update_status(inquiry.id, "要確認")
            self._sheets.write_review_log(
                inquiry.id, f"文案生成エラー（{type(e).__name__}）", "")
            return

        inquiry.ai_draft = body_plain
        self._sheets.update_draft(inquiry.id, body_plain)

        # ── Step 7: check the AI-written text ────────────────────────────────
        # Only the generated segments — not the whole assembled mail. The fixed
        # template the client supplied itself contains 初期費用 and 仲介手数料,
        # so scanning the full body against their word list would flag every
        # draft forever and nothing could ever be sent. Spec 17-2 asks for the
        # AI-generated reply text to be screened, which is exactly this.
        draft_check = self._checker.check_generated(ai_segments)
        if draft_check.check_failed:
            self._defer_unjudged(inquiry, "AI生成文", seen_ids)
            return
        if not draft_check.is_clean:
            inquiry.discriminatory_flag = draft_check.discriminatory
            self._sheets.update_status(inquiry.id, "NG検出")
            ng_str = ", ".join(h.word for h in draft_check.ng_hits)
            category = draft_check.ng_hits[0].category if draft_check.ng_hits else ""
            reason = " / ".join(r for r in (draft_check.discriminatory_reason,
                                            draft_check.complaint_reason) if r)
            self._sheets.update_ng_result(
                inquiry.id, ng_str, category, f"AI生成文: {reason}" if reason else "")
            self._sheets.write_review_log(inquiry.id,
                                          f"AI生成文NG: {draft_check.discriminatory_reason}",
                                          ng_str)
            logger.info("Inquiry %s → NG検出 (AI draft)", inquiry.id)
            return

        # Transient: the send gate below replaces this within the same cycle. A
        # row still carrying it when the next cycle starts means processing was
        # interrupted, which _sweep_interrupted() turns into 処理中断.
        self._sheets.update_status(inquiry.id, "処理中")

        # ── Step 8: send gate ────────────────────────────────────────────────
        gate_result = self._gate.evaluate(inquiry, body_check, draft_check,
                                          auto_conditions, halted=self._halted)

        if gate_result == GATE_BLOCKED:
            self._sheets.update_status(inquiry.id, "要確認")
            logger.info("Inquiry %s → 要確認 (send gate blocked)", inquiry.id)

        elif gate_result == GATE_CONFIRM:
            self._sheets.update_status(inquiry.id, STATUS_AWAITING_SEND)
            logger.info("Inquiry %s → %s (awaiting confirmation)",
                        inquiry.id, STATUS_AWAITING_SEND)

        elif gate_result == GATE_AUTO:
            try:
                sent_mid = self._gmail.send(inquiry.customer_email, subject, body_html,
                                            inquiry.message_id)
                inquiry.sent_at = datetime.now()
                inquiry.send_message_id = sent_mid
                self._sheets.mark_sent(inquiry.id, sent_mid)
                self._sheets.write_send_log(inquiry.id, inquiry.customer_email,
                                            subject, sent_mid, "1st", body_plain)
                if self._followup_enabled:
                    next_at = datetime.now() + timedelta(days=self._followup_first_days)
                    self._sheets.schedule_followup(inquiry.id, next_at, count=1)
                logger.info("Auto-sent 1st mail for inquiry %s", inquiry.id)
            except Exception as e:
                logger.error("SMTP send failed for %s: %s", inquiry.id, e)
                self._sheets.update_status(inquiry.id, "要確認")

    # ── helpers ──────────────────────────────────────────────────────────────

    def _build_inquiry(self, raw: dict, reflection: Reflection) -> Inquiry:
        """Build an Inquiry from an identified reflection.

        Name and address come from the message *body*. The envelope sender is
        the web form (contact@rentmagazine.jp) or the portal (jds.suumo.jp) —
        never the customer — so replying to it sent mail back to the company
        instead of to the person who enquired.

        `raw_body` stays the full message so the NG scan sees everything.
        """
        return Inquiry(
            id=str(uuid.uuid4()),
            received_at=_received_at(raw),
            customer_name=reflection.customer_name,
            customer_email=reflection.customer_email,
            inquiry_property_name=reflection.property_name,
            inquiry_property_url=reflection.property_url,
            raw_body=raw.get("body", ""),
            message_id=raw.get("message_id", ""),
            in_reply_to=raw.get("in_reply_to", ""),
        )

    @staticmethod
    def _municipality_for(prop: Property,
                          reflection: Reflection | None) -> str:
        """The 市区町村 to centre suggestions on, by the client's priority order.

        The listing's own address first, then its area term, and only then the
        portal's 所在地 — which is consulted whenever the first two leave us
        without a real municipality rather than merely without an address.
        """
        city = prop.municipality
        if area.is_municipality(city):
            return city
        if reflection is not None:
            from_mail = area.city_from_address(
                reflection.extras.get("所在地", ""))
            if from_mail:
                logger.info("Listing %s records no usable municipality (%r) "
                            "— using 所在地 %s from the reflection",
                            prop.wp_id, city, from_mail)
                return from_mail
        return city

    @staticmethod
    def _reference_property(reflection: Reflection | None) -> Property:
        """A stand-in reference when the enquiry property isn't in our listings.

        A blank reference makes the alternatives ranking near-arbitrary, which is
        how a 岡崎市 enquiry came back with 名古屋市 suggestions. Portal mail
        carries the address in its own body, so at least the area is known and
        the area guard can keep the suggestions local.
        """
        address = ""
        if reflection is not None:
            address = reflection.extras.get("所在地", "")
        return Property(
            wp_id=0, name="", url="", rent=0, management_fee=0,
            layout="", nearest_station="", train_line="",
            city=area.city_from_address(address),
            walk_minutes=0, category=[], equipment=[],
            is_vacant=False, is_commission_free=False,
            area_sqm=0.0, building_type="", address=address,
        )

    def _flag_for_review(self, inquiry: Inquiry, reason: str) -> None:
        """Hold the inquiry for a human and record why.

        Setting the status on the object as well as in the sheet matters: the
        send gate blocks on inquiry.status, so this is what actually stops the
        mail rather than merely annotating it after the fact.
        """
        inquiry.status = "要確認"
        try:
            self._sheets.update_status(inquiry.id, "要確認")
            self._sheets.write_review_log(inquiry.id, reason, "")
        except Exception as e:
            logger.error("Could not record review flag for %s: %s", inquiry.id, e)

    def _lookup_property(self, inquiry: Inquiry,
                         reflection: Reflection | None = None
                         ) -> tuple[Property | None, bool | None]:
        """Find the listing the customer asked about.

        Portal mail carries no link to our site — it identifies a property by
        its formal name (サンステージエクセル203), which lives in the buildname
        taxonomy rather than the post title. When only the building matches,
        the room number is dropped from the display name so the reply
        introduces the building without naming a room we cannot confirm.
        """
        prop = None
        display = ""

        # 貴社物件コード names the listing outright, so it is tried before any
        # name or attribute matching. A code that matches nothing is treated as
        # unregistered and falls through to the usual route rather than failing
        # the inquiry: the listing may not be published, or the code mistyped.
        code = getattr(reflection, "site_post_id", "") if reflection else ""
        if code:
            prop = self._wp.get_property_by_post_id(code)
            if prop is None:
                logger.warning("貴社物件コード %s on inquiry %s matches no listing "
                               "— falling back to name matching", code, inquiry.id)
            else:
                # A code typed against the wrong listing would otherwise be
                # trusted absolutely, and describe a flat the customer never
                # asked about. Check it against what the portal itself states.
                wrong, checked = portal_matcher.contradicts(reflection, prop)
                if wrong:
                    logger.error(
                        "貴社物件コード %s on inquiry %s points at 「%s」, which "
                        "disagrees with the reflection on %s — holding for review",
                        code, inquiry.id, prop.building_name or prop.name, checked)
                    self._flag_for_review(
                        inquiry,
                        f"貴社物件コード{code}の物件と反響内容が一致しません"
                        f"（{checked}が不一致）")
                    return None, None
                logger.info("Inquiry %s matched by 貴社物件コード %s", inquiry.id, code)

        if prop is None and inquiry.inquiry_property_url:
            prop = self._wp.get_property_by_url(inquiry.inquiry_property_url)

        if prop is None and inquiry.inquiry_property_name:
            prop, display = self._wp.resolve_by_formal_name(inquiry.inquiry_property_name)

        # Name matching only works when both sides use the same script. Roughly
        # half the site's building names are romaji or mixed while portals send
        # katakana, so fall back to the attributes the reflection carries.
        if prop is None and reflection is not None:
            found = portal_matcher.match(reflection, self._wp.properties)
            if found is not None:
                prop, display = found.prop, found.display_name
                logger.info("Inquiry %s matched by attributes (%s)",
                            inquiry.id, found.basis)

        if prop is not None:
            if display and display != inquiry.inquiry_property_name:
                logger.info("Display name adjusted: %s → %s",
                            inquiry.inquiry_property_name, display)
                inquiry.inquiry_property_name = display
            self._sheets.update_inquiry_field(
                inquiry.id, _PROPERTY_NAME_COL, inquiry.inquiry_property_name)

        if prop is None and inquiry.inquiry_property_name:
            prop = self._wp.get_property_by_name(inquiry.inquiry_property_name)

        if prop is None:
            # Vacancy is genuinely unknown. Claiming either way would put a false
            # statement in the mail, so it is never asserted.
            #
            # What to do about that is the client's call, held in the 設定 sheet
            # (「物件未特定時の動作」). 要確認 is the default and their stated
            # preference: a reply that cannot name the room the customer asked
            # about is one a person should see first. 中立文面 sends the neutral
            # wording and keeps the sequence running.
            logger.warning("Could not match property for inquiry %s — vacancy unknown",
                           inquiry.id)
            if self._scoring.holds_when_unmatched:
                self._flag_for_review(
                    inquiry,
                    f"お問い合わせ物件「{inquiry.inquiry_property_name}」を"
                    f"WordPressの登録物件と照合できませんでした"
                    f"（空室状況を確認できないため送信を保留しました）")
            return None, None

        # Confirm vacancy against WordPress right now rather than against the
        # snapshot. This is the one listing the mail asserts something about, so
        # a stale answer here is the error the customer actually reads.
        fresh = self._wp.refetch_one(prop.wp_id)
        if fresh is not None:
            if fresh.is_vacant != prop.is_vacant:
                logger.info("Vacancy changed since the snapshot for %s: %s → %s",
                            prop.building_name or prop.name,
                            prop.is_vacant, fresh.is_vacant)
            prop = fresh

        # 表示条件 says vacant, 項目非表示 says hide it. Nothing in the listing
        # settles which the operator meant, and the mail has to assert one or
        # the other, so neither is assumed.
        if prop.vacancy_mismatch:
            logger.error("Listing %s (%s) is marked 空室 and 項目非表示 at once "
                         "— holding inquiry %s rather than guessing its vacancy",
                         prop.wp_id, prop.building_name or prop.name, inquiry.id)
            self._flag_for_review(
                inquiry,
                f"物件ID{prop.wp_id}「{prop.building_name or prop.name}」は"
                f"表示条件「空室のお部屋のみ」と「項目非表示」が同時に設定されており、"
                f"空室状況を判断できません（WordPressの設定をご確認ください）")
            return None, None

        # Record which listing this inquiry was matched to. A follow-up resolves
        # the property again from the row alone, and the row kept only the name
        # the portal sent — so an inquiry matched here by attributes or by
        # 貴社物件コード, neither of which the row preserves, could not be matched
        # again two days later. The 2nd mail then had no listing, and the
        # operator's template filled {物件URL} with nothing while still printing
        # 「※上記URL内に初期費用を記載させていただきました」. 伊藤様の2ndメール went
        # out that way: the 1st mail carried the URL, the 2nd had the line and
        # no link.
        if prop.url:
            inquiry.inquiry_property_url = prop.url
            try:
                self._sheets.update_inquiry_field(
                    inquiry.id, _PROPERTY_URL_COL, prop.url)
            except Exception as e:
                # The mail being built right now already holds the URL; losing
                # this only costs the follow-up its match, so never abort over it.
                logger.error("Could not record the matched URL for %s: %s",
                             inquiry.id, e)

        # The post ID is the durable handle. A URL is built from the post slug,
        # so renaming a listing changes it and the follow-up's lookup silently
        # stops matching; the ID never moves. Recorded together with the area so
        # a 2nd mail can keep its suggestions local even if the listing itself
        # has since been unpublished.
        inquiry.matched_wp_id = prop.wp_id
        # Knowing which listing it is does not always mean knowing where it is:
        # a listing with no 所在地 registered and only 「愛知 その他エリア」 as its
        # area has no municipality the suggestions can be centred on. The portal
        # states the address in its own body, so prefer that over no answer.
        inquiry.inquiry_city = self._municipality_for(prop, reflection)
        try:
            self._sheets.record_match(inquiry.id, prop.wp_id,
                                      inquiry.inquiry_city)
        except Exception as e:
            logger.error("Could not record the matched listing for %s: %s",
                         inquiry.id, e)

        return prop, prop.is_vacant

    def _confirmed_vacant(self, alts: list[Property]) -> list[Property]:
        """Drop any suggestion that is no longer vacant, checked against WordPress.

        These are offered as rooms the customer could take instead, so proposing
        one let since the snapshot is the same error as misreporting the room
        they asked about — only more embarrassing, because we chose it. At most
        three requests, and only when the enquired room is unavailable.
        """
        confirmed: list[Property] = []
        for alt in alts:
            fresh = self._wp.refetch_one(alt.wp_id)
            if fresh is None:
                confirmed.append(alt)      # unreadable: keep the snapshot's view
            elif fresh.is_vacant:
                confirmed.append(fresh)
            else:
                logger.info("Dropping alternative %s — no longer vacant",
                            fresh.building_name or fresh.name)
        return confirmed

    def _build_email(self, inquiry: Inquiry,
                     reflection: Reflection | None = None
                     ) -> tuple[str, str, str, list[str]]:
        """
        Generate AI segments and assemble the full first mail.
        Returns (subject, plain_body, html_body). The plain body is stored as the
        operator-reviewable draft and is what the NG check scans.
        """
        invitation = (self._generator.generate_visit_invitation(inquiry.raw_body)
                      if _INCLUDE_VISIT_INVITATION else "")
        alt_intros: list[tuple[Property, str]] = []

        if inquiry.is_vacant and inquiry.matched_property:
            intro = self._generator.generate_property_intro(inquiry.matched_property)
        else:
            intro = ""
            base = inquiry.matched_property or self._reference_property(reflection)
            # With no listing of our own, the portal's 所在地 is the only area
            # signal there is — keep it so the 2nd and 3rd mails do not fall
            # back to suggesting rooms from across the prefecture.
            if not inquiry.inquiry_city and base.municipality:
                inquiry.inquiry_city = base.municipality
                try:
                    self._sheets.record_match(inquiry.id, 0, base.municipality)
                except Exception as e:
                    logger.error("Could not record the enquiry area for %s: %s",
                                 inquiry.id, e)
            for alt in self._confirmed_vacant(self._scorer.find_alternatives(base)):
                alt_text = self._generator.generate_alt_intro(
                    inquiry.matched_property or alt, alt)
                alt_intros.append((alt, alt_text))
            # Recorded so the follow-ups can exclude them. The client's rule is
            # never to re-offer a room already suggested, and to send fewer
            # suggestions instead.
            if alt_intros:
                inquiry.suggested_wp_ids = [a.wp_id for a, _ in alt_intros]
                try:
                    self._sheets.record_suggested(
                        inquiry.id, inquiry.suggested_wp_ids)
                except Exception as e:
                    logger.error("Could not record the suggestions for %s: %s",
                                 inquiry.id, e)

        assembler = EmailAssembler(self._company, is_business_hours(),
                                   templates=self._templates,
                                   show_deal_type=self._show_deal_type,
                                   out_of_hours_note=self._hours_note)
        subject, body_plain = assembler.build_first_mail_parts(
            inquiry, intro, invitation, alt_intros)
        ai_segments = [s for s in [intro, invitation,
                                   *(t for _, t in alt_intros)] if s and s.strip()]
        return subject, body_plain, assembler.wrap_html(body_plain), ai_segments
