"""A transient Sheets failure must not cost duplicate protection.

read_seen_message_ids is the only thing standing between a re-read mail and a
second inquiry row. The poller used to log the failure and carry on with an
empty set, which treats every reflection still inside the seven-day lookback
window as new: one Sheets 500 on 2026-11-26 wrote thirteen duplicate rows in a
single cycle, each with its own AI draft sitting at 自動送信可.

Skipping the cycle costs nothing. The fetch marks no mail seen and the window
is days wide, so the next cycle a few minutes later sees exactly the same mail
— the same reasoning the suppression-list read already follows.
"""
import unittest
from unittest.mock import MagicMock

from src.core.inquiry_processor import InquiryProcessor

SUUMO_BODY = """\
問合せ物件
物件名:オリーブ201
最寄り駅:名鉄西尾線/南安城
所在地:愛知県安城市東新町
賃料:6.3万円
間取り:1LDK
専有面積:40.32平米
お客様プロフィール
名前(漢字):三宅しのぶ
メールアドレス:shinobu@example.com
お問合せ内容:この部屋を実際に見学したい
"""


def _raw(message_id):
    return {"from_addr": "system@jds.suumo.jp",
            "subject": "[リクルートJDS]反響お知らせメール",
            "body": SUUMO_BODY, "message_id": message_id,
            "in_reply_to": "", "date": None, "uid": "1"}


def _processor(seen_effect):
    """A processor whose read_seen_message_ids behaves as `seen_effect` says."""
    sheets = MagicMock()
    sheets.find_inquiry_by_message_id.return_value = None
    sheets.read_suppressed.return_value = set()
    sheets.read_config_value.return_value = ""
    sheets.read_auto_send_conditions.return_value = {}
    if isinstance(seen_effect, Exception):
        sheets.read_seen_message_ids.side_effect = seen_effect
    else:
        sheets.read_seen_message_ids.return_value = seen_effect

    gmail = MagicMock()
    gmail.fetch_recent.return_value = [_raw("<a@jds>")]

    wp = MagicMock()
    wp.get_property_by_url.return_value = None
    wp.resolve_by_formal_name.return_value = (None, "")
    wp.properties = []

    checker = MagicMock()
    # A real verdict that stops the mail, so the test never reaches sending.
    checker.check.return_value = MagicMock(
        is_clean=False, ng_hits=[], discriminatory=False,
        discriminatory_reason="停止", complaint=False, complaint_reason="",
        check_failed=False)

    proc = InquiryProcessor(
        gmail=gmail, sheets=sheets, wp=wp, checker=checker,
        generator=MagicMock(), scorer=MagicMock(), gate=MagicMock(),
        company={"staff_name": "担当"}, followup_cfg={})
    return proc, sheets


class TestSeenIdFailureSkipsCycle(unittest.TestCase):
    def test_unreadable_seen_ids_writes_nothing(self):
        """The 2026-11-26 duplication: a Sheets 500 must stop the cycle."""
        import gspread
        proc, sheets = _processor(
            gspread.exceptions.APIError(MagicMock(status_code=500)))
        proc.run_cycle()
        sheets.write_inquiry.assert_not_called()

    def test_any_failure_stops_the_cycle(self):
        proc, sheets = _processor(RuntimeError("boom"))
        proc.run_cycle()
        sheets.write_inquiry.assert_not_called()

    def test_a_readable_empty_set_still_ingests(self):
        """An empty sheet is not a failure — the first ever mail must land."""
        proc, sheets = _processor(set())
        proc.run_cycle()
        sheets.write_inquiry.assert_called_once()

    def test_a_recorded_id_is_still_skipped(self):
        proc, sheets = _processor({"<a@jds>"})
        proc.run_cycle()
        sheets.write_inquiry.assert_not_called()

    def test_the_mail_is_not_consumed_when_the_cycle_is_skipped(self):
        """Skipping is only safe because nothing marks the mail read."""
        proc, sheets = _processor(RuntimeError("boom"))
        proc.run_cycle()
        # fetch_recent is the only mailbox call, and it never flags anything.
        proc._gmail.mark_seen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
