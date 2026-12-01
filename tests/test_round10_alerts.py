# -*- coding: utf-8 -*-
"""A fault that keeps stopping the cycle has to reach a person.

The 2026-11-26 Sheets 500 was fixed by skipping the cycle instead of writing
duplicate rows (test_round9_fixes). That trade is only safe while someone finds
out: the service survives every fault by design — it logs and polls again — so
a lasting outage looks exactly like a quiet week. The IMAP fetch only looks
back seven days, so past that a reflection stops being recoverable.

The client raised the chicken-and-egg problem in the same breath (2026-12-01):
the notification address lives in the 設定 sheet, which is unreachable in
precisely the outage worth reporting. Hence the cache and the settings.yaml
fallback — and the rule that a *blank* cell still switches notices off, because
that is the operator's own choice and not a failure.
"""
import unittest
from unittest.mock import MagicMock

from src.core.inquiry_processor import InquiryProcessor


def _processor(to="staff@example.com", fallback="", cycles=3, interval=0):
    p = InquiryProcessor.__new__(InquiryProcessor)
    p._sheets = MagicMock()
    p._sheets.read_config_value.return_value = to
    p._gmail = MagicMock()
    p._checker = MagicMock()
    p._notify_fallback = fallback
    p._notify_to_cache = ""
    p._stall_cycles = cycles
    p._notify_interval = interval
    p._consecutive_skips = 0
    p._last_skip_reason = None
    p._stall_notified = False
    return p


def _sheets_down(p):
    """Make the first thing the cycle does fail, as a Sheets outage would."""
    p._sheets.read_ng_words.side_effect = RuntimeError("APIError: [500]")


def _subjects(p):
    return [c[0][1] for c in p._gmail.send.call_args_list]


class TestItTakesAPatternToMail(unittest.TestCase):
    def test_one_skip_is_silent(self):
        """A single skip self-heals minutes later; mailing it would be noise."""
        p = _processor()
        _sheets_down(p)
        p.run_cycle()
        p._gmail.send.assert_not_called()
        self.assertEqual(p._consecutive_skips, 1)

    def test_two_skips_are_still_silent(self):
        p = _processor()
        _sheets_down(p)
        p.run_cycle()
        p.run_cycle()
        p._gmail.send.assert_not_called()

    def test_the_third_consecutive_skip_mails(self):
        p = _processor()
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        p._gmail.send.assert_called_once()
        self.assertIn("処理が継続して見送られています", _subjects(p)[0])

    def test_a_lasting_outage_mails_exactly_once(self):
        """Otherwise a weekend outage sends a mail every five minutes."""
        p = _processor()
        _sheets_down(p)
        for _ in range(40):
            p.run_cycle()
        self.assertEqual(p._gmail.send.call_count, 1)

    def test_a_healthy_cycle_in_between_resets_the_count(self):
        p = _processor()
        _sheets_down(p)
        p.run_cycle()
        p.run_cycle()
        p._record_cycle_outcome(None)          # a cycle that completed
        self.assertEqual(p._consecutive_skips, 0)
        p.run_cycle()
        p.run_cycle()
        p._gmail.send.assert_not_called()

    def test_the_threshold_is_configurable(self):
        p = _processor(cycles=1)
        _sheets_down(p)
        p.run_cycle()
        p._gmail.send.assert_called_once()


class TestWhatTheNoticeSays(unittest.TestCase):
    def test_it_names_the_cause(self):
        p = _processor()
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        body = p._gmail.send.call_args[0][2]
        self.assertIn("スプレッドシート", body)
        self.assertIn("連続回数：3回", body)

    def test_it_warns_about_the_seven_day_window(self):
        """The reason the notice exists at all, so it has to be in the mail."""
        p = _processor()
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        self.assertIn("7日", p._gmail.send.call_args[0][2])

    def test_it_reports_how_long_when_the_interval_is_known(self):
        p = _processor(interval=300)
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        self.assertIn("約15分", p._gmail.send.call_args[0][2])

    def test_a_gmail_outage_is_named_as_such(self):
        p = _processor()
        p._sheets.read_ng_words.return_value = []
        p._templates = None
        p._sheets.read_suppressed.return_value = set()
        p._gmail.fetch_recent.side_effect = RuntimeError("imap down")
        p._wp = MagicMock()
        p._scorer = MagicMock()
        p._sheets.read_config_value.return_value = "staff@example.com"
        p._wp_refresh_minutes = 0
        p._scoring = MagicMock()
        for _ in range(3):
            p.run_cycle()
        self.assertIn("Gmail", p._gmail.send.call_args[0][2])


class TestRecovery(unittest.TestCase):
    def test_recovery_is_announced(self):
        p = _processor()
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        p._record_cycle_outcome(None)
        self.assertEqual(p._gmail.send.call_count, 2)
        self.assertIn("復旧", _subjects(p)[1])

    def test_nothing_is_announced_when_nothing_was_reported(self):
        """Two skips then recovery: the client was never told, so stay quiet."""
        p = _processor()
        _sheets_down(p)
        p.run_cycle()
        p.run_cycle()
        p._record_cycle_outcome(None)
        p._gmail.send.assert_not_called()

    def test_a_second_outage_after_recovery_mails_again(self):
        p = _processor()
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        p._record_cycle_outcome(None)
        for _ in range(3):
            p.run_cycle()
        self.assertEqual(p._gmail.send.call_count, 3)


class TestTheAddressSurvivesTheOutageItReports(unittest.TestCase):
    """The client's question: the address lives in the sheet that is down."""

    def test_the_last_known_address_is_used_when_the_sheet_is_unreadable(self):
        p = _processor(to="staff@example.com")
        self.assertEqual(p._notify_address(), "staff@example.com")   # caches it
        p._sheets.read_config_value.side_effect = RuntimeError("sheets down")
        self.assertEqual(p._notify_address(), "staff@example.com")

    def test_settings_yaml_covers_an_outage_from_the_first_cycle(self):
        """Nothing was ever cached, so only the server-side copy is left."""
        p = _processor(fallback="fallback@example.com")
        p._sheets.read_config_value.side_effect = RuntimeError("sheets down")
        self.assertEqual(p._notify_address(), "fallback@example.com")

    def test_a_sheets_outage_still_gets_mailed(self):
        p = _processor(fallback="fallback@example.com")
        _sheets_down(p)
        p._sheets.read_config_value.side_effect = RuntimeError("sheets down")
        for _ in range(3):
            p.run_cycle()
        p._gmail.send.assert_called_once()
        self.assertEqual(p._gmail.send.call_args[0][0], "fallback@example.com")

    def test_the_sheet_still_wins_while_it_is_readable(self):
        """The fallback is a last resort, not an override of the client's edit."""
        p = _processor(to="changed@example.com", fallback="fallback@example.com")
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        self.assertEqual(p._gmail.send.call_args[0][0], "changed@example.com")

    def test_a_blank_cell_still_switches_notices_off(self):
        """Deliberately empty is a choice, and the fallback must not undo it."""
        p = _processor(to="", fallback="fallback@example.com")
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        p._gmail.send.assert_not_called()

    def test_whitespace_is_treated_as_unset(self):
        p = _processor(to="   ", fallback="fallback@example.com")
        _sheets_down(p)
        for _ in range(3):
            p.run_cycle()
        p._gmail.send.assert_not_called()


class TestTheNoticeNeverBreaksTheCycle(unittest.TestCase):
    def test_a_failed_notice_is_swallowed(self):
        p = _processor()
        _sheets_down(p)
        p._gmail.send.side_effect = RuntimeError("smtp down")
        for _ in range(3):
            p.run_cycle()                      # must not raise
        self.assertTrue(p._stall_notified)

    def test_an_unexpected_exception_counts_as_a_skip(self):
        """A cycle that raises is as dead as one that returns early.

        The template refresh is deliberately not wrapped, so a fault there is
        the real unguarded path — main.py used to swallow it and poll on.
        """
        p = _processor()
        p._sheets.read_ng_words.return_value = []
        p._templates = MagicMock()
        p._templates.refresh.side_effect = RuntimeError("boom")
        for _ in range(3):
            p.run_cycle()
        p._gmail.send.assert_called_once()
        self.assertIn("予期しないエラー（RuntimeError）",
                      p._gmail.send.call_args[0][2])


class TestTheTemplateHaltIsNotDoubleReported(unittest.TestCase):
    def test_a_template_halt_raises_no_second_notice(self):
        """_templates_ready already mails it and the panel shows a red banner."""
        p = _processor()
        p._sheets.read_ng_words.return_value = []
        p._templates = MagicMock()
        p._templates.all_errors.return_value = {"1st": ["壊れています"]}
        p._templates.blocking_errors.return_value = ["壊れています"]
        p._templates.check_unavailable.return_value = False
        p._last_template_status = "正常"
        p._last_ai_status = "正常"
        for _ in range(5):
            p.run_cycle()
        self.assertNotIn("処理が継続して見送られています", "".join(_subjects(p)))

    def test_it_does_not_count_towards_the_stall_threshold(self):
        p = _processor()
        p._sheets.read_ng_words.return_value = []
        p._templates = MagicMock()
        p._templates.all_errors.return_value = {}
        p._templates.blocking_errors.return_value = ["壊れています"]
        p._templates.check_unavailable.return_value = False
        p._last_template_status = "正常"
        p._last_ai_status = "正常"
        for _ in range(5):
            p.run_cycle()
        self.assertEqual(p._consecutive_skips, 0)


if __name__ == "__main__":
    unittest.main()
