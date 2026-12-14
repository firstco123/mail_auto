"""
One stray cell must not disable the settings.

On 2026-12-11 the client switched ファーストメール自動送信 to true, sent a test
inquiry, and nothing was sent. The switch was set correctly. A single 「false」
had been typed into L2 of the 設定 sheet, which widened the used range to twelve
columns and left nine blank header cells. gspread refuses a header row with
duplicates, so *every* 設定 read raised: the switch read as absent, and the
emergency stop — which fails closed by design — read as "halted".

The headed columns were readable the whole time. So the read now falls back to
them instead of refusing the sheet, and a settings read that does fail is
published to the sheet rather than being visible only in the log.
"""
import unittest
from unittest.mock import MagicMock

import gspread

from src.core.inquiry_processor import InquiryProcessor
from src.integrations.sheets_client import (
    SEND_HALT_KEY, SheetsClient,
)

# Row 1 is the real header; the blanks are what a value typed in L2 leaves
# behind. This is the exact shape that took the settings offline.
BROKEN = [
    ["設定キー", "値", "説明", "", "", "", "", "", "", "", "", ""],
    ["ファーストメール自動送信", "true", "説明文", "", "", "", "", "", "", "",
     "", "false"],
    [SEND_HALT_KEY, "false", "緊急停止", "", "", "", "", "", "", "", "", ""],
    ["最大紹介件数", "3", "件数", "", "", "", "", "", "", "", "", ""],
]

DUPLICATE_HEADER_ERROR = gspread.exceptions.GSpreadException(
    "the header row in the worksheet contains duplicates: ['']")


def _client(values, title="設定"):
    """A client whose get_all_records refuses the sheet, as gspread really does."""
    c = SheetsClient.__new__(SheetsClient)
    c.sheet_shape_warning = None
    c.halt_from_error = False
    ws = MagicMock()
    ws.title = title
    ws.get_all_records.side_effect = DUPLICATE_HEADER_ERROR
    ws.get_all_values.return_value = values
    c._ws = lambda name: ws
    c._retry = lambda fn, *a, **k: fn()
    return c, ws


class TestABrokenHeaderNoLongerHidesTheSettings(unittest.TestCase):
    def test_the_switch_is_still_read(self):
        c, _ = _client(BROKEN)
        self.assertTrue(
            c.read_auto_send_conditions().get("ファーストメール自動送信"))

    def test_the_emergency_stop_is_still_read_as_off(self):
        """The whole incident: this returned True and held every mail."""
        c, _ = _client(BROKEN)
        self.assertFalse(c.read_send_halted())
        self.assertFalse(c.halt_from_error)

    def test_a_named_value_is_still_read(self):
        c, _ = _client(BROKEN)
        self.assertEqual(c.read_config_value("最大紹介件数"), "3")

    def test_the_unheaded_column_is_ignored_not_guessed_at(self):
        """L2 held 'false'; reading it as the switch would invert the setting."""
        c, _ = _client(BROKEN)
        rec = c._records(c._ws("config"))[0]
        self.assertEqual(rec["値"], "true")
        self.assertNotIn("", rec)

    def test_the_shape_problem_is_recorded_for_the_operator(self):
        c, _ = _client(BROKEN)
        c.read_send_halted()
        self.assertEqual(c.sheet_shape_warning, "設定")

    def test_types_match_a_normal_read(self):
        """A recovery that turned every number into a string would be its own bug."""
        c, _ = _client(BROKEN)
        recs = c._records(c._ws("config"))
        self.assertEqual(recs[2]["値"], 3)
        self.assertIsInstance(recs[2]["値"], int)

    def test_keep_text_columns_are_still_handed_back_verbatim(self):
        """The Round 16 fix must survive the fallback path."""
        values = [["ID", "紹介済み物件ID", ""],
                  ["i1", "66913,3685,70363", ""]]
        c, _ = _client(values, title="問い合わせ一覧")
        rec = c._records(c._ws("x"), keep_text=(2,))[0]
        self.assertEqual(rec["紹介済み物件ID"], "66913,3685,70363")

    def test_an_empty_sheet_is_not_an_error(self):
        c, _ = _client([])
        self.assertEqual(c._records(c._ws("config")), [])

    def test_a_short_row_does_not_raise(self):
        c, _ = _client([["設定キー", "値", "説明", ""], ["キー"]])
        self.assertEqual(c._records(c._ws("config"))[0]["値"], "")


class TestAQuotaErrorStillStopsSending(unittest.TestCase):
    """The fallback is for a mis-shaped sheet, not for an unreachable one."""

    def test_an_api_error_is_not_swallowed(self):
        c = SheetsClient.__new__(SheetsClient)
        ws = MagicMock(); ws.title = "設定"
        ws.get_all_records.side_effect = gspread.exceptions.APIError(
            MagicMock(status_code=429, text="quota"))
        c._ws = lambda name: ws
        c._retry = lambda fn, *a, **k: fn()
        self.assertTrue(c.read_send_halted())
        self.assertTrue(c.halt_from_error)


class TestTheReasonForHoldingMailIsPublished(unittest.TestCase):
    def _processor(self, halt_from_error=False, shape_warning=None):
        p = InquiryProcessor.__new__(InquiryProcessor)
        p._sheets = MagicMock()
        p._sheets.halt_from_error = halt_from_error
        p._sheets.sheet_shape_warning = shape_warning
        p._notify_admin = MagicMock()
        p._last_config_status = None
        return p

    def test_an_unreadable_sheet_is_written_to_the_sheet(self):
        p = self._processor(halt_from_error=True)
        p._publish_config_health()
        key, status = p._sheets.set_config.call_args[0][:2]
        self.assertEqual(key, InquiryProcessor.CONFIG_STATUS_KEY)
        self.assertIn("自動送信を停止", status)

    def test_a_stray_value_is_named_so_it_can_be_removed(self):
        p = self._processor(shape_warning="設定")
        p._publish_config_health()
        status = p._sheets.set_config.call_args[0][1]
        self.assertIn("設定", status)
        self.assertIn("見出し", status)

    def test_a_healthy_read_publishes_normal(self):
        p = self._processor()
        p._publish_config_health()
        self.assertEqual(p._sheets.set_config.call_args[0][1], "正常")

    def test_the_first_cycle_after_a_restart_does_not_mail(self):
        """Otherwise every deploy mails during an ongoing outage."""
        p = self._processor(halt_from_error=True)
        p._publish_config_health()
        p._notify_admin.assert_not_called()

    def test_a_change_after_that_does_mail(self):
        p = self._processor(halt_from_error=True)
        p._publish_config_health()          # first cycle: records only
        p._sheets.halt_from_error = False
        p._publish_config_health()          # recovered: worth saying
        p._notify_admin.assert_called_once()

    def test_an_unchanged_status_is_not_rewritten_every_cycle(self):
        p = self._processor(halt_from_error=True)
        p._publish_config_health()
        p._sheets.set_config.reset_mock()
        p._publish_config_health()
        p._sheets.set_config.assert_not_called()

    def test_publishing_failure_does_not_abort_the_cycle(self):
        """The sheet we would write to is the one that may be unreachable."""
        p = self._processor(halt_from_error=True)
        p._sheets.set_config.side_effect = RuntimeError("sheets down")
        p._publish_config_health()          # must not raise


if __name__ == "__main__":
    unittest.main()
