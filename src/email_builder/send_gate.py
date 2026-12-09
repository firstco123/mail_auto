from __future__ import annotations
from datetime import datetime, time

from src.core.models import CheckResult, Inquiry

# Statuses that always block auto-send
_BLOCKED_STATUSES = {"要確認", "NG検出", "追客停止", "返信あり", "手動対応済み"}

# Inquiry types that MAY be auto-sent (when global switch is off and conditions match)
_AUTO_SEND_SAFE_TYPES = {
    "空室確認", "内見希望", "来店希望", "WEB面談希望",
    "資料請求", "初期費用概算", "類似物件紹介", "駅徒歩確認",
    "設備確認", "ペット可否確認", "駐車場確認", "入居可能日確認",
}

GATE_AUTO = "auto_send"
GATE_CONFIRM = "requires_confirmation"
GATE_BLOCKED = "blocked"

# The 設定 switch that governs first mails. Renamed from 自動送信有効 because that
# name claimed more than the switch did: follow-ups never consulted it and send
# on their own schedule, so an operator reading 「自動送信有効 = FALSE」 believed
# nothing was being sent automatically while 2nd and 3rd mails went out
# (client, 2026-12-09). The name now states exactly what it controls.
FIRST_MAIL_AUTO_KEY = "ファーストメール自動送信"
# Still read so a sheet that has not been migrated keeps working: the rename
# lands in the sheet and in code at different moments, and the switch must not
# silently revert to off in between.
LEGACY_AUTO_KEY = "自動送信有効"


def is_business_hours() -> bool:
    now = datetime.now().time()
    return time(10, 0) <= now <= time(18, 0)


class SendGate:
    """
    Evaluates whether a draft may be auto-sent, requires human confirmation,
    or is blocked entirely.

    Default: all_require_confirmation = True (safe mode).
    Per-condition auto-send is enabled only when the global flag is False
    AND a matching condition key is True in Sheets config.
    """

    def __init__(self, global_require_confirmation: bool):
        self._global_confirm = global_require_confirmation

    def evaluate(
        self,
        inquiry: Inquiry,
        body_check: CheckResult,
        draft_check: CheckResult,
        auto_send_conditions: dict,
        halted: bool = False,
    ) -> str:
        """
        Returns one of: GATE_AUTO, GATE_CONFIRM, GATE_BLOCKED.
        Priority: BLOCKED > CONFIRM > AUTO.

        `halted` is the operator's emergency stop. It outranks every per-mail
        setting, and the caller passes True when the 設定 sheet cannot be read
        at all — an unreadable switch must not be read as permission to send.
        """
        # Hard block: safety checks failed
        if not body_check.is_clean or not draft_check.is_clean:
            return GATE_BLOCKED

        # Hard block: inquiry is already in a terminal/stopped state
        if inquiry.status in _BLOCKED_STATUSES:
            return GATE_BLOCKED

        # Hard block: customer has already replied (followup_status)
        if inquiry.followup_status in {"追客停止", "返信あり"}:
            return GATE_BLOCKED

        # The operator's emergency stop, and the same answer when the sheet
        # holding it could not be read.
        if halted:
            return GATE_CONFIRM

        # Global safety switch overrides all per-condition settings
        if self._global_confirm:
            return GATE_CONFIRM

        # Operator-controlled switch, re-read from the 設定 sheet each cycle so
        # the client can turn auto-send on without a deploy. The key must match
        # what setup_sheets.py seeds and what the operator actually sees in the
        # sheet: this read asked for "auto_send_all" while the sheet only ever
        # contained 自動送信有効, so the switch silently did nothing.
        if (auto_send_conditions.get(FIRST_MAIL_AUTO_KEY, False)
                or auto_send_conditions.get(LEGACY_AUTO_KEY, False)):
            return GATE_AUTO

        # Future: map inquiry type to a condition key and check
        # For now, conservatively default to CONFIRM
        return GATE_CONFIRM
