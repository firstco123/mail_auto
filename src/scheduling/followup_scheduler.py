from __future__ import annotations
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from src.core.models import Inquiry, Property
from src.email_builder import followup_blocks
from src.email_builder.assembler import EmailAssembler
from src.core.inquiry_processor import _INCLUDE_VISIT_INVITATION
from src.email_builder.send_gate import is_business_hours
from src.integrations.sheets_client import HOURS_NOTE_KEY
from src.matching import scoring_config

logger = logging.getLogger(__name__)

_JOB_ID = "followup_scan"


def decide_followup(sent_count: int, steps_days: list[int], max_followups: int):
    """Pure decision: given how many mails were already sent, return what to do next.

    Returns (mail_type, new_count, next_days, status) or None if nothing to do.
    - sent_count == 1 → send the 2nd mail
    - sent_count == 2 → send the 3rd mail
    next_days is the interval until the *following* mail (None when finished).
    """
    if sent_count < 1 or sent_count > max_followups:
        return None
    mail_type = "2nd" if sent_count == 1 else f"{sent_count + 1}th"
    if sent_count == 2:
        mail_type = "3rd"
    new_count = sent_count + 1
    if new_count <= max_followups:
        # schedule the next follow-up; interval is the new_count-th step (1-indexed)
        next_days = steps_days[new_count - 1] if new_count - 1 < len(steps_days) else None
        status = "追客中"
    else:
        next_days = None
        status = "追客完了"
    return mail_type, new_count, next_days, status


class FollowupScheduler:
    """
    Sends scheduled follow-up mails (2nd / 3rd) to customers who haven't replied.

    A single recurring APScheduler job scans the spreadsheet every
    `scan_interval_minutes`; the spreadsheet is the source of truth for follow-up
    state (追客ステータス / 次回追客予定日 / 追客回数), so the scan is stateless and
    safely resumes after a restart (no local job DB needed).
    """

    def __init__(self, *, sheets, gmail, wp, generator, scorer, company: dict,
                 cfg: dict, checker=None, templates=None):
        self._sheets = sheets
        self._gmail = gmail
        self._wp = wp
        self._generator = generator
        self._scorer = scorer
        self._company = company
        # ContentChecker. Optional so tests can build a bare scheduler, but
        # production must pass one — see start().
        self._checker = checker
        # TemplateStore, refreshed by the poller. None keeps the built-in text.
        self._templates = templates
        self._steps = [int(s["days"]) for s in cfg.get("steps", [])]
        self._max = int(cfg.get("max_followups", 2))
        self._interval = int(cfg.get("scan_interval_minutes", 30))
        self._scheduler: BackgroundScheduler | None = None

    def _show_deal_type(self) -> bool:
        """The 設定 switch, read at send time so it needs no restart."""
        try:
            v = self._sheets.read_config_value("取引態様をメールに表示")
        except Exception:
            return True          # the duty applies until told otherwise
        return v.strip().lower() not in ("false", "no", "off", "いいえ")

    def _hours_note(self) -> str | None:
        """The operator's 営業時間外案内文, or None to use the built-in wording.

        A follow-up only ever sends inside business hours today, so this is
        normally unused — it is read anyway so the wording is already right if
        the per-mail send windows are ever enabled.
        """
        try:
            return self._sheets.read_config_text(HOURS_NOTE_KEY)
        except Exception:
            return None

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._checker is None:
            logger.warning("Follow-up scheduler has no content checker — "
                           "follow-up mails will NOT be NG-screened")
        self._scheduler = BackgroundScheduler()
        self._scheduler.add_job(
            self.scan_and_send, "interval",
            minutes=self._interval, id=_JOB_ID, replace_existing=True,
            next_run_time=datetime.now(), coalesce=True, max_instances=1,
        )
        self._scheduler.start()
        logger.info("Follow-up scheduler started (every %d min)", self._interval)

    def shutdown(self) -> None:
        if self._scheduler:
            self._scheduler.shutdown(wait=False)
            logger.info("Follow-up scheduler stopped")

    # ── scan ─────────────────────────────────────────────────────────────────

    def scan_and_send(self) -> None:
        if not is_business_hours():
            logger.debug("Outside business hours — skipping follow-up scan")
            return
        # The emergency stop, checked before the candidates are even read so a
        # halted scan touches nothing. Nothing is lost: 次回追客予定日 is left
        # alone, so every due mail is still due when the stop is released.
        if self._sheets.read_send_halted():
            logger.warning("全自動送信停止 is set — no follow-up is sent this "
                           "scan; every due mail stays scheduled")
            return
        now = datetime.now()
        try:
            candidates = self._sheets.read_followup_candidates(now)
        except Exception as e:
            logger.exception("Follow-up scan failed to read candidates: %s", e)
            return
        if candidates:
            logger.info("Follow-up scan: %d candidate(s) due", len(candidates))
            self._load_scoring_config()
        for rec in candidates:
            try:
                self._send_followup(rec)
            except Exception as e:
                logger.exception("Follow-up send failed for %s: %s",
                                 rec.get("ID"), e)

    def _load_scoring_config(self) -> None:
        """Adopt the 設定 sheet's thresholds before this scan's sends.

        The poller re-reads these every cycle; the scheduler runs on its own
        timer and shares the scorer, so without this a change would apply to
        first mails well before it reached the follow-ups.
        """
        try:
            self._scorer.set_config(
                scoring_config.from_sheet(self._sheets.read_config_value))
        except Exception:
            logger.exception("Could not read the selection thresholds — "
                             "keeping the ones already loaded")

    def _send_followup(self, rec: dict) -> None:
        inquiry = Inquiry.from_sheets_record(rec)

        # Re-checked per mail, not just once per scan: a scan with many due
        # mails runs for minutes (an AI call and a WordPress re-check each), and
        # a stop pulled while it runs has to stop the rest of the batch.
        if self._sheets.read_send_halted():
            logger.warning("全自動送信停止 set mid-scan — %s stays scheduled",
                           inquiry.id)
            return

        decision = decide_followup(inquiry.followup_count, self._steps, self._max)
        if decision is None:
            # Already completed — make sure the sheet reflects that and stop.
            self._sheets.advance_followup(inquiry.id, inquiry.followup_count, None, "追客完了")
            return
        mail_type, new_count, next_days, status = decision

        if not inquiry.customer_email:
            logger.error("Inquiry %s has no address — stopping follow-up", inquiry.id)
            self._sheets.advance_followup(
                inquiry.id, inquiry.followup_count, None, "追客停止")
            return

        # Asked us to stop, possibly via a different inquiry. Checked here as
        # well as at intake because the opt-out may have arrived after this
        # follow-up was scheduled.
        try:
            suppressed = self._sheets.read_suppressed()
        except Exception:
            logger.exception("Could not read the suppression list — not sending")
            return
        if inquiry.customer_email.strip().lower() in suppressed:
            logger.info("Inquiry %s is suppressed — stopping follow-up", inquiry.id)
            self._sheets.update_status(inquiry.id, "配信停止")
            self._sheets.advance_followup(
                inquiry.id, inquiry.followup_count, None, "追客停止")
            return

        prop = self._resolve_property(inquiry)
        if prop is not None:
            # Confirm against WordPress now, not against the snapshot and not
            # against what was true at intake. A 2nd mail goes out two days
            # later and a 3rd five; the room may have gone in between, and the
            # vacancy decides which template is used and what the mail asserts.
            fresh = self._wp.refetch_one(prop.wp_id)
            if fresh is not None:
                if fresh.is_vacant != prop.is_vacant:
                    logger.info("Vacancy changed since intake for %s: %s → %s",
                                inquiry.id, prop.is_vacant, fresh.is_vacant)
                prop = fresh
            if inquiry.is_vacant != prop.is_vacant:
                # Keep the screen honest: 空室有無 was written at intake and never
                # revised, so the panel could show あり for a room let days ago.
                self._sheets.update_vacancy(
                    inquiry.id, "あり" if prop.is_vacant else "なし")
            inquiry.is_vacant = prop.is_vacant
        inquiry.matched_property = prop

        # Without a listing there is no 物件URL, yet the 空室あり template still
        # prints the line promising the costs are written at that URL — which is
        # how a 2nd mail went out naming 「八ツ田ハイツ南棟C」 above an empty link.
        # The alternatives wording needs no property, so only this combination is
        # held. Resolution is tried again on the next scan.
        if prop is None and inquiry.is_vacant:
            logger.error("Follow-up %s for %s could not be matched to a listing "
                         "— holding rather than sending a mail with no 物件URL",
                         mail_type, inquiry.id)
            self._flag_for_review(
                inquiry,
                f"{mail_type}メール：お問い合わせ物件「"
                f"{inquiry.inquiry_property_name}」を特定できず、物件URLが"
                f"記載できないため送信を保留しました")
            return

        intro, invitation, alt_intros = self._build_segments(inquiry, prop)
        ai_segments = [s for s in [intro, invitation,
                                   *(t for _, t in alt_intros)] if s and s.strip()]
        assembler = EmailAssembler(self._company, is_business_hours(),
                                   templates=self._templates,
                                   show_deal_type=self._show_deal_type(),
                                   out_of_hours_note=self._hours_note())
        # A broken 2nd/3rd template must not send the previous wording, and must
        # not consume the scheduled slot either: leave 次回追客予定日 untouched so
        # this retries once the sheet is fixed.
        if self._templates is not None:
            from src.email_builder import template_store as _ts
            # The variant this mail will really use: alt_intros is already
            # known here, so a broken 紹介物件なし row blocks exactly the mails
            # that would have used it, and a broken 空室なし row no longer
            # blocks a mail that was never going to render it.
            blocking = self._templates.blocking_errors(
                mail_type,
                _ts.variant_key(inquiry.is_vacant, bool(alt_intros)))
            if blocking:
                logger.error("%s template unusable — leaving %s scheduled: %s",
                             mail_type, inquiry.id, "; ".join(blocking))
                return

        build = (assembler.build_second_mail_parts if mail_type == "2nd"
                 else assembler.build_third_mail_parts)
        # 電話不在時パターン: only when the operator has recorded a call in 担当者メモ.
        after_call = followup_blocks.called_before_followup(inquiry.staff_memo)
        subject, body_plain = build(inquiry, intro, invitation, alt_intros,
                                    after_call)

        # Follow-up bodies are freshly generated AI text. They used to go out
        # without ever passing the NG / discriminatory-expression screen that
        # every first mail must clear.
        if self._checker is not None and not self._content_is_safe(
                inquiry, mail_type, ai_segments):
            return

        reply_to = inquiry.send_message_id or inquiry.message_id
        sent_mid = self._gmail.send(inquiry.customer_email, subject,
                                    EmailAssembler.wrap_html(body_plain), reply_to)

        # Log to send_log so a reply to this follow-up is also detected upstream.
        self._sheets.write_send_log(inquiry.id, inquiry.customer_email,
                                    subject, sent_mid, mail_type, body_plain)
        # Only now that the mail has actually gone out. Recording these before
        # the send would retire rooms the customer never saw, and the next mail
        # would skip them.
        if alt_intros:
            offered = inquiry.suggested_wp_ids + [a.wp_id for a, _ in alt_intros]
            try:
                self._sheets.record_suggested(inquiry.id, offered)
            except Exception as e:
                logger.error("Could not record the suggestions sent to %s: %s",
                             inquiry.id, e)

        next_at = datetime.now() + timedelta(days=next_days) if next_days else None
        self._sheets.advance_followup(inquiry.id, new_count, next_at, status)
        self._sheets.write_followup_log(inquiry.id, mail_type, "送信")
        logger.info("Sent %s follow-up for inquiry %s (status=%s)",
                    mail_type, inquiry.id, status)

    def _flag_for_review(self, inquiry: Inquiry, reason: str) -> None:
        """Hold this inquiry for a human and stop the sequence.

        The sequence stops rather than retrying on the next scan: the scan runs
        every 30 minutes and nothing about the row changes by itself, so a retry
        would only rewrite the same review entry until someone acted on it. The
        operator can send from the panel once the listing is identified.
        """
        inquiry.status = "要確認"
        try:
            self._sheets.update_status(inquiry.id, "要確認")
            self._sheets.write_review_log(inquiry.id, reason, "")
            self._sheets.advance_followup(
                inquiry.id, inquiry.followup_count, None, "追客停止")
            self._sheets.write_followup_log(inquiry.id, "保留", reason)
        except Exception as e:
            logger.error("Could not record the follow-up hold for %s: %s",
                         inquiry.id, e)

    def _content_is_safe(self, inquiry: Inquiry, mail_type: str,
                         ai_segments: list[str]) -> bool:
        """Screen the AI-written parts. On a hit, record it and stop the sequence.

        Segments only, not the assembled mail: the fixed template contains
        初期費用 / 仲介手数料, which the client's word list also contains.
        """
        check = self._checker.check_generated(ai_segments)
        if check.is_clean:
            return True

        ng_str = ", ".join(h.word for h in check.ng_hits)
        self._sheets.update_status(inquiry.id, "NG検出")
        self._sheets.write_review_log(
            inquiry.id,
            f"{mail_type}追客メールNG: {check.discriminatory_reason}", ng_str)
        self._sheets.advance_followup(
            inquiry.id, inquiry.followup_count, None, "追客停止")
        self._sheets.write_followup_log(inquiry.id, mail_type, "NG検出のため送信中止")
        logger.warning("Follow-up %s for inquiry %s blocked by content check (%s)",
                       mail_type, inquiry.id, ng_str or check.discriminatory_reason)
        return False

    # ── content helpers (mirror InquiryProcessor's draft build) ──────────────

    def _resolve_property(self, inquiry: Inquiry) -> Property | None:
        """Same chain as intake, which this used to skip.

        It went straight from the URL to get_property_by_name, which compares
        against the post *title* — marketing copy such as 「自分のペースでひとり暮らし」
        — and so returned nothing for a formal name like 「グランデュール」. With no
        property the follow-up kept the vacancy recorded days earlier at intake
        and never re-read the listing, which is how a 2nd mail went out using the
        空室あり wording while recommending other properties.
        """
        # The post ID recorded at intake, tried before anything derived from
        # text. It survives a title change, and it is the only handle that
        # works for an enquiry matched by attributes or by 貴社物件コード —
        # neither of which the row preserves, which is why 伊藤様の2ndメール
        # could not find its listing and went out with an empty 物件URL.
        if inquiry.matched_wp_id:
            p = self._wp.refetch_one(inquiry.matched_wp_id)
            if p:
                return p
            logger.warning("Listing %s recorded for %s could not be re-read "
                           "— falling back to the URL and name",
                           inquiry.matched_wp_id, inquiry.id)

        if inquiry.inquiry_property_url:
            p = self._wp.get_property_by_url(inquiry.inquiry_property_url)
            if p:
                return p
        if inquiry.inquiry_property_name:
            p, _ = self._wp.resolve_by_formal_name(inquiry.inquiry_property_name)
            if p:
                return p
            return self._wp.get_property_by_name(inquiry.inquiry_property_name)
        return None

    def _build_segments(self, inquiry: Inquiry, prop: Property | None):
        seed = inquiry.raw_body or inquiry.inquiry_property_name or ""
        invitation = (self._generator.generate_visit_invitation(seed)
                      if _INCLUDE_VISIT_INVITATION else "")

        if inquiry.is_vacant and prop:
            intro = self._generator.generate_property_intro(prop)
            return intro, invitation, []

        # 問い合わせエリア was recorded at intake — from the listing, or from the
        # portal's own 所在地 when there was no listing to match. Without it an
        # unresolved enquiry has no area at all and the guard cannot narrow, so
        # a 2nd mail could suggest rooms from across the prefecture.
        base = prop or Property(
            wp_id=0, name="", url="", rent=0, management_fee=0, layout="",
            nearest_station="", train_line="", city=inquiry.inquiry_city,
            walk_minutes=0,
            category=[], equipment=[], is_vacant=False, is_commission_free=False,
            area_sqm=0.0, building_type="",
        )
        # Confirm each suggestion against WordPress right now. The first mail
        # already does this; a follow-up goes out days later, so its snapshot is
        # the staler of the two and proposing a room that has since gone is the
        # same error — only here we are the ones who chose it.
        #
        # Rooms already offered are excluded rather than repeated: the client
        # would rather a 3rd mail carry two suggestions than one the customer
        # has read twice.
        already = set(inquiry.suggested_wp_ids)
        alts = [a for a in self._scorer.find_alternatives(base, exclude_ids=already)
                if self._still_vacant(a)]
        if already:
            logger.info("Follow-up for %s: excluding %d previously suggested "
                        "listing(s) → %d suggestion(s) this time",
                        inquiry.id, len(already), len(alts))
        alt_intros = [(a, self._generator.generate_alt_intro(prop or a, a)) for a in alts]
        return "", invitation, alt_intros

    def _still_vacant(self, alt: Property) -> bool:
        """An unreadable listing keeps the snapshot's view rather than vanishing."""
        try:
            fresh = self._wp.refetch_one(alt.wp_id)
        except Exception as e:
            logger.warning("Could not re-check vacancy for %s: %s",
                           alt.building_name or alt.name, e)
            return True
        if fresh is None:
            return True
        if not fresh.is_vacant:
            logger.info("Dropping %s from follow-up suggestions — no longer vacant",
                        alt.building_name or alt.name)
        return fresh.is_vacant
