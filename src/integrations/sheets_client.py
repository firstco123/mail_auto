from __future__ import annotations
import logging
import time
from datetime import datetime
from typing import Any

import gspread
import requests
from google.auth import exceptions as google_auth_exceptions
from google.oauth2.service_account import Credentials

from src.core.models import Inquiry, NGHit

logger = logging.getLogger(__name__)

_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

# Worth retrying: Sheets quota/5xx (APIError), network blips, and OAuth token
# refresh hiccups. Note APIError is a *subclass* of GSpreadException, so catching
# GSpreadException here would also swallow permanent faults like a missing tab or
# a duplicated header — those need a human, and retrying only delays the log.
_TRANSIENT_ERRORS = (
    gspread.exceptions.APIError,
    requests.exceptions.RequestException,
    google_auth_exceptions.TransportError,
    google_auth_exceptions.RefreshError,
)

# The operator's emergency stop. One switch covering every mail, because the
# per-mail settings are the wrong tool in the moment someone notices a mail they
# did not expect: they would have to find and change three of them while mail
# keeps going out (client, 2026-12-09).
SEND_HALT_KEY = "全自動送信停止"
# The 営業時間外 notice. Operator-editable text rather than a fixed string because
# it is the one sentence in an out-of-hours mail that makes a promise about when
# a human will answer, and only the client knows what that promise should be.
HOURS_NOTE_KEY = "営業時間外案内文"
# What an operator may plausibly type into a stop switch. Deliberately wider
# than the "true" this file accepts elsewhere: 「はい」 in the brake must stop
# the mail, not be read as "not true, therefore send".
_TRUTHY = ("true", "yes", "on", "1", "はい", "有効", "停止")

# ── row positions (1-indexed, row 1 = header) ──────────────────────────────
_VACANCY_COL = 7        # "空室有無"
_STATUS_COL = 8         # "ステータス"
_DRAFT_COL = 9          # "AI返信文案"
_MAX_CELL_CHARS = 49000  # Sheets hard limit is 50,000 per cell
_NG_WORDS_COL = 11      # "NGワード"
_NG_CATEGORY_COL = 12   # "NGカテゴリ"
_DISC_REASON_COL = 13   # "差別表現判定理由"
_FOLLOWUP_COL = 14      # "追客ステータス"
_NEXT_FOLLOWUP_COL = 15 # "次回追客予定日"
_SENT_COL = 16          # "送信日時"
_FOLLOWUP_COUNT_COL = 17  # "追客回数"
_MEMO_COL = 18          # "担当者メモ"
_MESSAGE_ID_COL = 19    # "受信メッセージID" — dedup key for reprocessed mail
_WP_ID_COL = 20         # "物件ID" — the matched listing's WordPress post ID
_SUGGESTED_COL = 21     # "紹介済み物件ID" — comma-separated, across the sequence
_INQUIRY_CITY_COL = 22  # "問い合わせエリア" — 市区町村, carried to 2nd/3rd


class SheetsClient:
    # Why the last read was less than clean, for the poller to publish. Declared
    # on the class because the tests build clients with __new__ and never run
    # __init__, and an attribute missing there would turn a diagnostic into an
    # AttributeError in the middle of a send decision.
    sheet_shape_warning: str | None = None
    halt_from_error: bool = False

    def __init__(self, service_account_json: str, spreadsheet_id: str, sheet_names: dict):
        creds = Credentials.from_service_account_file(service_account_json, scopes=_SCOPES)
        gc = gspread.authorize(creds)
        self._names = sheet_names
        # Retried like every other Sheets call. This is the first network call
        # the service makes at boot, and Google returns a transient 503 here
        # often enough to matter — observed on the very first deploy attempt.
        # Unretried, a blip becomes a failed start, and systemd gives up after 5.
        self._ss = self._retry(lambda: gc.open_by_key(spreadsheet_id))
        self._ensure_headers()

    # ── internal helpers ────────────────────────────────────────────────────

    def _ws(self, key: str) -> gspread.Worksheet:
        title = self._names[key]
        try:
            return self._ss.worksheet(title)
        except gspread.exceptions.WorksheetNotFound as e:
            raise RuntimeError(
                f"スプレッドシートにシート「{title}」がありません。"
                f"タブ名を確認するか setup_sheets.py を実行してください。"
            ) from e

    def _ensure_headers(self) -> None:
        ws = self._ws("inquiries")
        # Only seed headers into a genuinely empty sheet. The previous check
        # ("A1 is not 'ID'") inserted a row on top of existing data — and with
        # the poller plus both gunicorn workers booting together, three times.
        rows = self._retry(lambda: ws.get_all_values())
        if not rows:
            self._retry(lambda: ws.append_row(Inquiry.sheets_headers(),
                                              value_input_option="RAW"))
            logger.info("Created header row on %s", ws.title)
            return
        self._add_missing_headers(ws, rows[0])

    def _add_missing_headers(self, ws, header_row: list[str]) -> None:
        """Name columns added since the sheet was created.

        Only ever appends to the right of what is already there, and only when
        the existing headers are a prefix of the expected ones — every column
        is addressed by a fixed index, so re-ordering or inserting would write
        the next status into whatever now sits in that position. A sheet whose
        headers have been rearranged by hand is left untouched and reported.
        """
        want = Inquiry.sheets_headers()
        have = [str(h).strip() for h in header_row]
        if have == want[:len(have)] and len(have) < len(want):
            missing = want[len(have):]
            self._retry(lambda: ws.update(
                [missing],
                "%s1:%s1" % (gspread.utils.rowcol_to_a1(1, len(have) + 1)[:-1],
                             gspread.utils.rowcol_to_a1(1, len(want))[:-1]),
                value_input_option="RAW"))
            logger.info("Added column(s) %s to %s", "、".join(missing), ws.title)
        elif have != want[:len(have)]:
            logger.warning(
                "Sheet %s has unexpected headers — leaving them alone. "
                "Expected %s, found %s", ws.title, want[:len(have)], have)

    def _retry(self, fn, retries: int = 3, delay: float = 2.0):
        for attempt in range(retries):
            try:
                return fn()
            except _TRANSIENT_ERRORS as e:
                if attempt == retries - 1:
                    raise
                logger.warning("Sheets call failed (attempt %d/%d): %s",
                               attempt + 1, retries, e)
                time.sleep(delay * (attempt + 1))

    def _records(self, ws: gspread.Worksheet,
                 keep_text: tuple[int, ...] = ()) -> list[dict]:
        """`get_all_records` with a readable message for the usual sheet-edit slip.

        gspread raises when the header row contains duplicates — two blank-header
        columns count — which is easy to cause by hand-editing and otherwise
        surfaces as an opaque traceback.

        `keep_text` names 1-indexed columns gspread must hand back verbatim.
        Writing 「66913,3685,70363」 raw does keep the commas in the cell, but
        `get_all_records` numericises every value on the way back, and
        gspread's numericiser treats those commas as thousands separators and
        strips them: the cell returns as 66913368570363. Three post IDs arrive
        fused into one, the follow-up excludes nothing, and the 2nd mail
        re-offers the same rooms. Fixing the write alone was not enough — the
        list was being destroyed on the read.
        """
        try:
            return self._retry(
                lambda: ws.get_all_records(numericise_ignore=list(keep_text)))
        except gspread.exceptions.APIError:
            raise
        except gspread.exceptions.GSpreadException:
            # Recovered rather than raised. One value typed to the right of the
            # headed columns widens the used range, and every blank header after
            # it becomes a duplicate ''. gspread refuses the entire sheet for
            # that, which is how a single stray 「false」 in L2 took every 設定
            # read offline for a day — the auto-send switch included, so the
            # client turned it on and nothing sent (client, 2026-12-11). The
            # headed columns are still perfectly readable, so read those.
            logger.warning(
                "Sheet %s has blank or duplicated headers — reading only the "
                "columns that have one. Check for values typed outside the "
                "headed columns.", ws.title)
            self.sheet_shape_warning = ws.title
            return self._records_from_values(ws, keep_text)

    def _records_from_values(self, ws: gspread.Worksheet,
                             keep_text: tuple[int, ...] = ()) -> list[dict]:
        """Rebuild `get_all_records` output, skipping unheaded columns.

        Values are numericised exactly as gspread would, so a sheet read through
        this path hands back the same types as one read normally — a recovery
        that silently turned every number into a string would be its own bug.
        """
        rows = self._retry(lambda: ws.get_all_values()) or []
        if not rows:
            return []
        headed = [(i, str(h).strip()) for i, h in enumerate(rows[0])
                  if str(h).strip()]
        records = []
        for row in rows[1:]:
            rec = {}
            for i, name in headed:
                raw = row[i] if i < len(row) else ""
                rec[name] = (raw if (i + 1) in keep_text
                             else gspread.utils.numericise(
                                 raw, empty2zero=False, default_blank=""))
            records.append(rec)
        return records

    # ── inquiry write / update ──────────────────────────────────────────────

    def write_inquiry(self, inquiry: Inquiry) -> None:
        ws = self._ws("inquiries")
        self._retry(lambda: ws.append_row(inquiry.to_sheets_row(), value_input_option="RAW"))
        logger.info("Wrote inquiry %s to Sheets", inquiry.id)

    def delete_inquiry_row(self, inquiry_id: str) -> bool:
        """Remove a row so its mail is treated as never processed.

        Used only when a check could not run at all. The row is written before
        screening, so a transient failure would otherwise leave an inquiry
        recorded-and-rejected — and a recorded Message-ID is skipped forever,
        so it would never be retried once the cause was fixed.
        """
        row = self.find_inquiry_row(inquiry_id)
        if row is None:
            return False
        ws = self._ws("inquiries")
        self._retry(lambda: ws.delete_rows(row))
        logger.info("Removed inquiry row %s so the mail is retried", inquiry_id)
        return True

    def find_inquiry_row(self, inquiry_id: str) -> int | None:
        """Return 1-based row index for the given inquiry ID, or None."""
        ws = self._ws("inquiries")
        ids = self._retry(lambda: ws.col_values(1))
        try:
            return ids.index(inquiry_id) + 1
        except ValueError:
            return None

    def update_inquiry_field(self, inquiry_id: str, col: int, value: Any,
                             raw: bool = False) -> None:
        """Write one cell.

        `raw` stops Sheets interpreting the text. `update_cell` sends
        USER_ENTERED, which reads 「74883,36856,7558」 as a number carrying
        thousands separators and stores 74883368567558 — three post IDs
        silently fused into one, so the follow-up excluded nothing. Dates still
        go through USER_ENTERED so they stay real dates in the sheet.
        """
        row = self.find_inquiry_row(inquiry_id)
        if row is None:
            logger.error("Inquiry %s not found in Sheets", inquiry_id)
            return
        ws = self._ws("inquiries")
        if raw:
            cell = gspread.utils.rowcol_to_a1(row, col)
            self._retry(lambda: ws.update([[value]], cell,
                                          value_input_option="RAW"))
            return
        self._retry(lambda: ws.update_cell(row, col, value))

    def update_status(self, inquiry_id: str, status: str) -> None:
        self.update_inquiry_field(inquiry_id, _STATUS_COL, status)
        logger.info("Status → %s for %s", status, inquiry_id)

    def update_vacancy(self, inquiry_id: str, label: str) -> None:
        """Reflect looked-up vacancy (initial row is written before lookup)."""
        self.update_inquiry_field(inquiry_id, _VACANCY_COL, label)

    def update_draft(self, inquiry_id: str, draft: str) -> None:
        self.update_inquiry_field(inquiry_id, _DRAFT_COL, draft)

    def update_ng_result(self, inquiry_id: str, words: str,
                         category: str, reason: str) -> None:
        """Record why a mail was held, on the inquiry row itself.

        These columns are filled when the row is first written, before any check
        has run, so they were always blank for exactly the rows that needed them.
        The operator could see 「NG検出」 on screen but had to open 要確認履歴 to
        learn which word or judgement caused it.
        """
        self.update_inquiry_field(inquiry_id, _NG_WORDS_COL, words)
        self.update_inquiry_field(inquiry_id, _NG_CATEGORY_COL, category)
        self.update_inquiry_field(inquiry_id, _DISC_REASON_COL, reason)

    def mark_sent(self, inquiry_id: str, message_id: str) -> None:
        self.update_inquiry_field(inquiry_id, _SENT_COL,
                                  datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.update_status(inquiry_id, "送信済み")

    def record_match(self, inquiry_id: str, wp_id: int, city: str) -> None:
        """Pin the matched listing and its area onto the row.

        The follow-up has nothing but this row days later, so what is not
        recorded here has to be guessed again — and guessing from the name is
        what left a 2nd mail with no 物件URL.
        """
        if wp_id:
            self.update_inquiry_field(inquiry_id, _WP_ID_COL, wp_id)
        if city:
            self.update_inquiry_field(inquiry_id, _INQUIRY_CITY_COL, city)

    def record_suggested(self, inquiry_id: str, wp_ids: list[int]) -> None:
        """Replace the list of listings already offered to this customer.

        Written raw: a comma-separated list of numbers is exactly what Sheets
        mistakes for one large number.
        """
        # Keep first-seen order, drop repeats, so re-recording stays stable.
        unique = list(dict.fromkeys(int(i) for i in wp_ids if i))
        self.update_inquiry_field(
            inquiry_id, _SUGGESTED_COL, ",".join(str(i) for i in unique),
            raw=True)

    def stop_followup(self, inquiry_id: str) -> None:
        self.update_inquiry_field(inquiry_id, _FOLLOWUP_COL, "追客停止")

    # ── NG word management ──────────────────────────────────────────────────

    # ── 配信停止 (opt-out) ───────────────────────────────────────────────────

    def read_suppressed(self) -> set[str]:
        """Addresses that must never be mailed again, lower-cased.

        Stopping the current follow-up is not enough: the same person enquiring
        about another property would otherwise start a fresh sequence, having
        already asked us to stop.
        """
        ws = self._ws("suppression")
        values = self._retry(lambda: ws.col_values(1))
        return {v.strip().lower() for v in values[1:] if v and v.strip()}

    def add_suppressed(self, email: str, reason: str) -> None:
        """Record an address as opted out. Safe to call for one already listed."""
        email = (email or "").strip()
        if not email:
            return
        if email.lower() in self.read_suppressed():
            return
        ws = self._ws("suppression")
        row = [email, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), reason]
        self._retry(lambda: ws.append_row(row, value_input_option="RAW"))
        logger.info("Added %s to the suppression list (%s)", email, reason)

    def read_templates(self) -> list[dict]:
        """Operator-edited mail templates: {"テンプレート名": ..., "内容": ...}."""
        return [r for r in self._records(self._ws("templates"))
                if str(r.get("テンプレート名", "")).strip()]

    def read_ng_words(self) -> list[dict]:
        """Return list of {"word": str, "category": str}."""
        return [r for r in self._records(self._ws("ng_words")) if r.get("ワード")]

    # ── send log ────────────────────────────────────────────────────────────

    def write_send_log(self, inquiry_id: str, recipient: str,
                       subject: str, message_id: str, mail_type: str,
                       body: str = "") -> None:
        """Record one sent mail, body included.

        The body is kept so staff can see what was actually said to a customer
        before 2nd and 3rd overwrite the single draft cell on the inquiry row.
        Once follow-ups run automatically, nobody can answer a phone call about
        an inquiry without it.
        """
        ws = self._ws("send_log")
        row = [
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            inquiry_id, recipient, subject, message_id, mail_type,
            # Sheets caps a cell at 50,000 characters; a mail is ~2,000, but a
            # runaway draft must not fail the write and lose the send record.
            (body or "")[:_MAX_CELL_CHARS],
        ]
        self._retry(lambda: ws.append_row(row, value_input_option="RAW"))

    def read_send_log_for(self, inquiry_id: str) -> list[dict]:
        """Every mail sent for one inquiry, oldest first."""
        rows = self._records(self._ws("send_log"))
        return [r for r in rows
                if str(r.get("問い合わせID", "")).strip() == inquiry_id]

    def write_review_log(self, inquiry_id: str, reason: str, ng_words: str) -> None:
        ws = self._ws("review_log")
        row = [
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            inquiry_id, reason, ng_words,
        ]
        self._retry(lambda: ws.append_row(row, value_input_option="RAW"))

    # ── send-mode config ────────────────────────────────────────────────────

    def read_auto_send_conditions(self) -> dict:
        """Return dict of condition_key → bool from 設定 sheet."""
        try:
            rows = self._records(self._ws("config"))
        except Exception:
            # Failing closed is right, but the old bare `except: return {}` did it
            # silently — an unreadable 設定 sheet looked identical to one that
            # simply had auto-send switched off.
            logger.exception("Could not read the 設定 sheet — treating every "
                             "auto-send condition as off")
            return {}

        conditions: dict[str, bool] = {}
        for r in rows:
            key = str(r.get("設定キー", "")).strip()
            if key:
                # gspread returns a real bool for a TRUE cell, so coerce to str
                # before comparing — `.strip()` on a bool used to raise here.
                conditions[key] = str(r.get("値", "")).strip().lower() == "true"
        return conditions

    def read_config_value(self, key: str) -> str:
        """One raw 設定 value, or "" when absent or unreadable."""
        try:
            for r in self._records(self._ws("config")):
                if str(r.get("設定キー", "")).strip() == key:
                    return str(r.get("値", "")).strip()
        except Exception:
            logger.exception("Could not read 設定 key %s", key)
        return ""

    def read_config_text(self, key: str) -> str | None:
        """One raw 設定 value, or None when the row is absent or unreadable.

        `read_config_value` cannot express the difference, and for operator text
        it matters: a row the client deliberately emptied means "do not use this
        text", while a missing row means "the client has not been asked yet" and
        should fall back to the built-in wording.
        """
        try:
            for r in self._records(self._ws("config")):
                if str(r.get("設定キー", "")).strip() == key:
                    return str(r.get("値", ""))
        except Exception:
            logger.exception("Could not read 設定 key %s", key)
        return None

    def read_send_halted(self) -> bool:
        """The operator's emergency stop — True also when it cannot be read.

        Every other config read fails towards "carry on", which is right for a
        preference and wrong for a brake: if the sheet holding the stop switch is
        unreachable, we cannot know whether the client has pulled it, and the
        safe reading of "unknown" is "stopped" (client, 2026-12-09).
        """
        self.halt_from_error = False
        try:
            for r in self._records(self._ws("config")):
                if str(r.get("設定キー", "")).strip() == SEND_HALT_KEY:
                    return str(r.get("値", "")).strip().lower() in _TRUTHY
            return False
        except Exception:
            logger.exception("Could not read 設定 key %s — treating every mail "
                             "as halted until the sheet is readable again",
                             SEND_HALT_KEY)
            # Separated from a deliberate stop so the poller can say which it
            # was: holding every mail is the same outcome either way, but only
            # one of them is something the client chose.
            self.halt_from_error = True
            return True

    def set_config(self, key: str, value: str, note: str = "") -> None:
        """Upsert one 設定 row.

        Used by the poller to publish template health, so the admin panel can
        show it without re-running the checks itself — the panel has no Claude
        client, and would otherwise miss NG-word problems entirely.
        """
        ws = self._ws("config")
        try:
            keys = self._retry(lambda: ws.col_values(1))
        except Exception:
            logger.exception("Could not read 設定 keys to write %s", key)
            return
        value = str(value)[:_MAX_CELL_CHARS]
        if key in keys:
            row = keys.index(key) + 1
            self._retry(lambda: ws.update_cell(row, 2, value))
        else:
            self._retry(lambda: ws.append_row([key, value, note],
                                              value_input_option="RAW"))

    # ── lookup helpers for reply detection ─────────────────────────────────

    def find_inquiry_by_message_id(self, message_id: str) -> str | None:
        """Return inquiry_id whose send_message_id matches, or None."""
        ws = self._ws("send_log")
        mids = self._retry(lambda: ws.col_values(5))  # message_id column
        try:
            row_idx = mids.index(message_id)
        except ValueError:
            return None
        ids = self._retry(lambda: ws.col_values(2))
        return ids[row_idx] if row_idx < len(ids) else None

    # ── inquiry reads (admin panel + scheduler) ──────────────────────────────

    def read_seen_message_ids(self) -> set[str]:
        """Message-IDs already recorded, so a re-read mail is not written twice.

        Mail is normally consumed once (fetch marks it seen), but anything that
        returns it to unread — an operator re-testing, a flag that fails to
        stick — would otherwise create a second row, and sending both would mail
        the customer the same reply twice.
        """
        ws = self._ws("inquiries")
        values = self._retry(lambda: ws.col_values(_MESSAGE_ID_COL))
        return {v.strip() for v in values[1:] if v and v.strip()}

    def read_inquiries(self) -> list[dict]:
        """Return all inquiry rows as dicts (keys = headers)."""
        return self._records(self._ws("inquiries"),
                             keep_text=(_SUGGESTED_COL,))

    def get_inquiry(self, inquiry_id: str) -> dict | None:
        for rec in self.read_inquiries():
            if str(rec.get("ID", "")).strip() == inquiry_id:
                return rec
        return None

    def set_draft(self, inquiry_id: str, draft: str) -> None:
        self.update_inquiry_field(inquiry_id, _DRAFT_COL, draft)

    def set_memo(self, inquiry_id: str, memo: str) -> None:
        self.update_inquiry_field(inquiry_id, _MEMO_COL, memo)

    # ── follow-up scheduling ─────────────────────────────────────────────────

    def schedule_followup(self, inquiry_id: str, next_at: datetime, count: int) -> None:
        """Record the next follow-up due time and current follow-up count."""
        self.update_inquiry_field(inquiry_id, _NEXT_FOLLOWUP_COL,
                                  next_at.strftime("%Y-%m-%d %H:%M:%S"))
        self.update_inquiry_field(inquiry_id, _FOLLOWUP_COUNT_COL, count)
        self.update_inquiry_field(inquiry_id, _FOLLOWUP_COL, "追客中")

    def advance_followup(self, inquiry_id: str, count: int,
                         next_at: datetime | None, status: str) -> None:
        """After a follow-up mail is sent: bump count, set next due (or clear), set status."""
        self.update_inquiry_field(inquiry_id, _FOLLOWUP_COUNT_COL, count)
        self.update_inquiry_field(
            inquiry_id, _NEXT_FOLLOWUP_COL,
            next_at.strftime("%Y-%m-%d %H:%M:%S") if next_at else "")
        self.update_inquiry_field(inquiry_id, _FOLLOWUP_COL, status)

    def read_followup_candidates(self, now: datetime) -> list[dict]:
        """Return inquiry rows whose follow-up is due (追客中 and 次回追客予定日 <= now)."""
        due: list[dict] = []
        for rec in self.read_inquiries():
            if str(rec.get("追客ステータス", "")).strip() != "追客中":
                continue
            nxt = str(rec.get("次回追客予定日", "")).strip()
            if not nxt:
                continue
            parsed = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    parsed = datetime.strptime(nxt, fmt)
                    break
                except ValueError:
                    continue
            if parsed and parsed <= now:
                due.append(rec)
        return due

    def write_followup_log(self, inquiry_id: str, mail_type: str, result: str) -> None:
        ws = self._ws("followup_log")
        row = [datetime.now().strftime("%Y-%m-%d %H:%M:%S"), inquiry_id, mail_type, result]
        self._retry(lambda: ws.append_row(row, value_input_option="RAW"))
