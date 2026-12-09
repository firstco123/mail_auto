"""
The operator's send controls say what they do, and the brake fails safe.

Four things the client asked for on 2026-12-09, after we reported that
「自動送信有効 = FALSE」 had never stopped a 2nd or 3rd mail:

  * the switch is renamed 「ファーストメール自動送信」, because first mails are
    all it ever governed. The old name is still read so a sheet that has not
    been migrated keeps working.
  * one 「全自動送信停止」 covering every mail, outranking the per-mail setting.
  * an unreadable 設定 sheet stops auto-sending rather than permitting it.
  * the 営業時間外 notice reaches the client's own templates too, just above
    their signature, with wording they can edit.

The emergency stop must *defer* a follow-up rather than consume it: 次回追客予定日
is what makes the mail due, so a stop that advanced it would silently drop the
mail instead of postponing it.
"""
import unittest
from datetime import datetime
from unittest.mock import MagicMock

import gspread

from src.core.models import (
    STATUS_AWAITING_SEND, STATUS_AWAITING_SEND_LEGACY, CheckResult, Inquiry,
    Property,
)
from src.email_builder import template_store as ts
from src.email_builder.assembler import EmailAssembler
from src.email_builder.send_gate import (
    FIRST_MAIL_AUTO_KEY, GATE_AUTO, GATE_CONFIRM, LEGACY_AUTO_KEY, SendGate,
)
from src.integrations.sheets_client import (
    HOURS_NOTE_KEY, SEND_HALT_KEY, SheetsClient,
)

CO = {"staff_name": "新家", "tel_reservation": "0566-70-8282",
      "discount_url": "https://x/c", "mypage_url": "https://x/m",
      "line_url": "https://x/l"}

CLIENT_NOTE = ("※現在営業時間外のため、お問い合わせへの個別のご回答につきましては、"
               "翌営業日以降に順次対応させていただきます。何卒ご了承ください。")


def _clean():
    return CheckResult(is_clean=True, ng_hits=[], discriminatory=False,
                       discriminatory_reason="")


def _prop():
    return Property(
        wp_id=1, name="物件", url="https://x/p/", rent=64000, management_fee=0,
        layout="1R", nearest_station="", train_line="名鉄本線", city="知立市",
        walk_minutes=20, category=[], equipment=[], is_vacant=True,
        is_commission_free=False, area_sqm=50.0, building_type="",
        building_name="物件", room_number="107", address="",
        access='名鉄本線「牛田」徒歩20分')


def _inq():
    return Inquiry(id="i", received_at=datetime(2026, 12, 9),
                   customer_name="大寺 啓未", customer_email="a@b.c",
                   inquiry_property_name="物件A", inquiry_property_url="",
                   raw_body="", is_vacant=True, matched_property=_prop())


def _store(rows):
    sheets = MagicMock()
    sheets.read_templates.return_value = [
        {"テンプレート名": k, "内容": v} for k, v in rows.items()]
    s = ts.TemplateStore(sheets)
    s.refresh()
    return s


def _first_mail_store(body):
    return _store({
        ts.SUBJECT_ROW[(ts.FIRST, ts.VACANT)]: "件名{顧客名}",
        ts.BODY_ROW[(ts.FIRST, ts.VACANT)]: body,
    })


class TestTheSwitchNamesWhatItControls(unittest.TestCase):
    def setUp(self):
        self.gate = SendGate(global_require_confirmation=False)

    def _verdict(self, conditions, halted=False):
        return self.gate.evaluate(_inq(), _clean(), _clean(), conditions,
                                  halted=halted)

    def test_the_new_name_enables_auto_send(self):
        self.assertEqual(self._verdict({FIRST_MAIL_AUTO_KEY: True}), GATE_AUTO)

    def test_the_old_name_still_enables_auto_send(self):
        """The rename reaches the sheet and the code at different moments."""
        self.assertEqual(self._verdict({LEGACY_AUTO_KEY: True}), GATE_AUTO)

    def test_neither_name_means_confirmation(self):
        self.assertEqual(self._verdict({}), GATE_CONFIRM)

    def test_the_switch_off_means_confirmation(self):
        self.assertEqual(self._verdict({FIRST_MAIL_AUTO_KEY: False}),
                         GATE_CONFIRM)


class TestTheEmergencyStopOutranksEverything(unittest.TestCase):
    def setUp(self):
        self.gate = SendGate(global_require_confirmation=False)

    def test_a_halt_overrides_the_per_mail_switch(self):
        verdict = self.gate.evaluate(
            _inq(), _clean(), _clean(), {FIRST_MAIL_AUTO_KEY: True},
            halted=True)
        self.assertEqual(verdict, GATE_CONFIRM)

    def test_without_a_halt_the_switch_decides(self):
        verdict = self.gate.evaluate(
            _inq(), _clean(), _clean(), {FIRST_MAIL_AUTO_KEY: True},
            halted=False)
        self.assertEqual(verdict, GATE_AUTO)


class TestAnUnreadableSheetStopsSending(unittest.TestCase):
    """Every other config read fails towards 'carry on'. A brake must not."""

    def _client(self, records):
        c = SheetsClient.__new__(SheetsClient)
        c._ws = MagicMock()
        c._records = MagicMock(side_effect=records)
        return c

    def test_an_unreadable_sheet_reads_as_halted(self):
        c = self._client(gspread.exceptions.APIError)
        self.assertTrue(c.read_send_halted())

    def test_a_readable_sheet_without_the_row_is_not_halted(self):
        c = self._client(lambda *a, **k: [{"設定キー": "他", "値": "true"}])
        self.assertFalse(c.read_send_halted())

    def test_the_row_set_true_is_halted(self):
        c = self._client(
            lambda *a, **k: [{"設定キー": SEND_HALT_KEY, "値": "TRUE"}])
        self.assertTrue(c.read_send_halted())

    def test_a_japanese_yes_is_also_halted(self):
        """A brake typed 「はい」 must stop the mail, not read as 'not true'."""
        c = self._client(
            lambda *a, **k: [{"設定キー": SEND_HALT_KEY, "値": "はい"}])
        self.assertTrue(c.read_send_halted())

    def test_config_text_tells_absent_from_empty_apart(self):
        absent = self._client(lambda *a, **k: [])
        self.assertIsNone(absent.read_config_text(HOURS_NOTE_KEY))
        emptied = self._client(
            lambda *a, **k: [{"設定キー": HOURS_NOTE_KEY, "値": ""}])
        self.assertEqual(emptied.read_config_text(HOURS_NOTE_KEY), "")


class TestAHaltedFollowupStaysScheduled(unittest.TestCase):
    def _sched(self, halted):
        from src.scheduling.followup_scheduler import FollowupScheduler
        s = FollowupScheduler.__new__(FollowupScheduler)
        s._sheets = MagicMock()
        s._sheets.read_send_halted.return_value = halted
        s._sheets.read_followup_candidates.return_value = [
            {"ID": "i1", "追客回数": 1, "メールアドレス": "a@b.c"}]
        s._gmail, s._wp = MagicMock(), MagicMock()
        s._scorer, s._generator, s._checker = (MagicMock(), MagicMock(),
                                               MagicMock())
        s._templates, s._company = None, {}
        s._steps, s._max = [2, 3], 2
        return s

    def test_a_halted_scan_sends_nothing(self):
        s = self._sched(halted=True)
        s.scan_and_send()
        s._gmail.send.assert_not_called()

    def test_a_halted_scan_leaves_the_schedule_alone(self):
        """次回追客予定日 is what makes it due — advancing it would drop the mail."""
        s = self._sched(halted=True)
        s.scan_and_send()
        s._sheets.advance_followup.assert_not_called()
        s._sheets.write_followup_log.assert_not_called()

    def test_a_halt_pulled_mid_scan_stops_the_rest(self):
        """A scan with many due mails runs for minutes; the stop must bite."""
        s = self._sched(halted=True)
        s._send_followup({"ID": "i1", "追客回数": 1, "メールアドレス": "a@b.c"})
        s._gmail.send.assert_not_called()
        s._sheets.advance_followup.assert_not_called()


class TestTheWaitingStatusReadsAsAnInstruction(unittest.TestCase):
    def test_the_new_wording_is_what_gets_written(self):
        self.assertEqual(STATUS_AWAITING_SEND, "送信確認待ち")

    def test_the_panel_still_places_rows_written_before_the_rename(self):
        from admin.app import STATUS_ORDER
        self.assertIn(STATUS_AWAITING_SEND, STATUS_ORDER)
        self.assertIn(STATUS_AWAITING_SEND_LEGACY, STATUS_ORDER)


class TestTheNoticeReachesTheOperatorsOwnTemplate(unittest.TestCase):
    """The note used to exist only in the built-in bodies, so a client who had
    edited their templates — all nine of theirs are edited — never saw it."""

    def _body(self, in_hours, note, template="本文{顧客名}\n\n{署名}"):
        a = EmailAssembler(CO, in_hours, templates=_first_mail_store(template),
                           out_of_hours_note=note)
        return a.build_first_mail_parts(_inq(), "紹介文", "", [])[1]

    def test_in_hours_no_notice_is_added(self):
        body = self._body(True, CLIENT_NOTE)
        self.assertNotIn(CLIENT_NOTE, body)

    def test_out_of_hours_the_operators_wording_is_used(self):
        self.assertIn(CLIENT_NOTE, self._body(False, CLIENT_NOTE))

    def test_an_absent_setting_falls_back_to_the_built_in_wording(self):
        body = self._body(False, None)
        self.assertIn("営業時間外", body)

    def test_an_emptied_setting_adds_nothing(self):
        """A row the client cleared means 'no notice', not 'use the default'."""
        body = self._body(False, "")
        self.assertNotIn("営業時間外", body)

    def test_the_notice_sits_above_the_signature(self):
        sig = "レントマガジン株式会社"
        a = EmailAssembler({**CO, "name": sig}, False,
                           templates=_first_mail_store("本文\n\n{署名}"),
                           out_of_hours_note=CLIENT_NOTE)
        body = a.build_first_mail_parts(_inq(), "紹介文", "", [])[1]
        self.assertIn(CLIENT_NOTE, body)
        self.assertLess(body.index(CLIENT_NOTE), body.index(sig),
                        "the notice belongs above the signature, not below it")

    def test_an_explicit_token_decides_the_position(self):
        body = self._body(False, CLIENT_NOTE,
                          template="冒頭\n\n{営業時間外案内}\n\n本文\n\n{署名}")
        self.assertLess(body.index(CLIENT_NOTE), body.index("本文"))

    def test_an_explicit_token_disappears_in_hours(self):
        body = self._body(True, CLIENT_NOTE,
                          template="冒頭\n\n{営業時間外案内}\n\n本文")
        self.assertNotIn("営業時間外案内", body)
        self.assertNotIn(CLIENT_NOTE, body)

    def test_a_template_without_a_signature_still_gets_the_notice(self):
        body = self._body(False, CLIENT_NOTE, template="本文のみ")
        self.assertIn(CLIENT_NOTE, body)

    def test_the_subject_never_takes_the_notice(self):
        a = EmailAssembler(CO, False, out_of_hours_note=CLIENT_NOTE,
                           templates=_first_mail_store("本文\n\n{署名}"))
        subject, _ = a.build_first_mail_parts(_inq(), "紹介文", "", [])
        self.assertNotIn(CLIENT_NOTE, subject)

    def test_the_token_is_accepted_by_validation(self):
        """Typing it must not make the template unusable and halt the mail."""
        self.assertEqual(
            ts.validate("件名", "本文{営業時間外案内}\n{署名}", "1st"), [])


class TestTheBuiltInBodiesStillHonourTheSetting(unittest.TestCase):
    def _body(self, in_hours, note):
        a = EmailAssembler(CO, in_hours, out_of_hours_note=note)
        return a.build_first_mail_parts(_inq(), "紹介文", "ご案内", [])[1]

    def test_the_operators_wording_replaces_the_built_in_one(self):
        body = self._body(False, CLIENT_NOTE)
        self.assertIn(CLIENT_NOTE, body)
        self.assertNotIn("10:00〜18:00", body)

    def test_nothing_is_added_in_hours(self):
        self.assertNotIn(CLIENT_NOTE, self._body(True, CLIENT_NOTE))


if __name__ == "__main__":
    unittest.main()
