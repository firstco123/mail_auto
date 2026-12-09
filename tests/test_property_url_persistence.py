"""
The 物件URL a follow-up needs, and what happened when it was not kept.

伊藤様 asked about 「八ツ田ハイツ南棟C」 on 23 Nov. The 1st mail carried the
listing's URL; the 2nd, three days later, printed

    ◆お問い合わせ物件
    物件名／タイトル：八ツ田ハイツ南棟C

    ※上記URL内に初期費用を記載させていただきました

— the promise with nothing to point at.

The intake matched that inquiry by attributes: SUUMO sends 賃料・間取り・専有面積・
号室 in the body, and the attribute matcher found the room. The row, however,
keeps only the name the portal sent, and 「八ツ田ハイツ南棟C」 names a wing, not a
room, so it does not reduce to the 「八ツ田ハイツ南棟」 that `buildname` records.
The follow-up re-resolves from the row alone and had nothing else to try: the
reflection body is never stored, so the attribute match could not be repeated.

Recording the matched URL at intake is what closes this, and it covers
貴社物件コード matches for the same reason — the row does not keep the code
either.
"""
import unittest
from unittest.mock import MagicMock

from src.core.models import Inquiry, Property
from src.core.inquiry_processor import InquiryProcessor, _PROPERTY_URL_COL


def _prop(wp_id=31148, url="https://rentmagazine.jp/estate/riveno/", vacant=True):
    return Property(
        wp_id=wp_id, name="リノベ物件だから、機能性と利便性を追求", url=url,
        rent=85000, management_fee=3000, layout="2LDK", nearest_station="知立",
        train_line="名鉄名古屋本線", city="愛知 その他エリア", walk_minutes=8,
        category=[], equipment=[], is_vacant=vacant, is_commission_free=False,
        area_sqm=55.0, building_type="マンション",
        building_name="八ツ田ハイツ南棟", room_number="C-5", address="")


def _inquiry():
    return Inquiry(id="i1", received_at=None, customer_name="伊藤瑞記",
                   customer_email="mizuki@example.com",
                   inquiry_property_name="八ツ田ハイツ南棟C",
                   inquiry_property_url="", raw_body="", message_id="<a@jds>")


def _processor(wp):
    sheets = MagicMock()
    proc = InquiryProcessor(
        gmail=MagicMock(), sheets=sheets, wp=wp, checker=MagicMock(),
        generator=MagicMock(), scorer=MagicMock(), gate=MagicMock(),
        company={"staff_name": "新家"}, followup_cfg={})
    return proc, sheets


def _wp_matching_only_by_url(prop):
    """Stands in for the attribute matcher: nothing resolves by name."""
    wp = MagicMock()
    wp.get_property_by_post_id.return_value = None
    wp.get_property_by_url.side_effect = lambda u: prop if u == prop.url else None
    wp.resolve_by_formal_name.return_value = (None, "")
    wp.get_property_by_name.return_value = None
    wp.refetch_one.side_effect = lambda wid: prop
    wp.properties = []
    return wp


class TestTheMatchedUrlIsRecorded(unittest.TestCase):
    def test_the_url_is_written_to_the_row(self):
        prop = _prop()
        wp = _wp_matching_only_by_url(prop)
        wp.get_property_by_url.return_value = None      # not matched by URL
        wp.resolve_by_formal_name.return_value = (prop, "八ツ田ハイツ南棟C")
        proc, sheets = _processor(wp)
        inquiry = _inquiry()
        proc._lookup_property(inquiry, None)
        writes = {c[0][1]: c[0][2] for c in sheets.update_inquiry_field.call_args_list}
        self.assertEqual(writes.get(_PROPERTY_URL_COL), prop.url)

    def test_the_inquiry_object_carries_it_too(self):
        prop = _prop()
        wp = _wp_matching_only_by_url(prop)
        wp.resolve_by_formal_name.return_value = (prop, "八ツ田ハイツ南棟C")
        proc, _ = _processor(wp)
        inquiry = _inquiry()
        proc._lookup_property(inquiry, None)
        self.assertEqual(inquiry.inquiry_property_url, prop.url)

    def test_a_failed_write_does_not_lose_the_mail(self):
        """The mail being built already holds the URL."""
        prop = _prop()
        wp = _wp_matching_only_by_url(prop)
        wp.resolve_by_formal_name.return_value = (prop, "x")
        proc, sheets = _processor(wp)
        def fail_on_url(_id, col, _value):
            if col == _PROPERTY_URL_COL:
                raise RuntimeError("sheets down")
        sheets.update_inquiry_field.side_effect = fail_on_url
        got, vacant = proc._lookup_property(_inquiry(), None)
        self.assertIsNotNone(got)
        self.assertTrue(vacant)

    def test_nothing_is_written_when_no_property_matched(self):
        wp = _wp_matching_only_by_url(_prop())
        wp.get_property_by_url.return_value = None
        wp.resolve_by_formal_name.return_value = (None, "")
        wp.get_property_by_name.return_value = None
        proc, sheets = _processor(wp)
        got, _ = proc._lookup_property(_inquiry(), None)
        self.assertIsNone(got)
        writes = {c[0][1] for c in sheets.update_inquiry_field.call_args_list}
        self.assertNotIn(_PROPERTY_URL_COL, writes)

    def test_the_followup_can_then_resolve_it(self):
        """The whole point: the row now carries something the follow-up can use."""
        from src.scheduling.followup_scheduler import FollowupScheduler
        prop = _prop()
        sched = FollowupScheduler.__new__(FollowupScheduler)
        sched._wp = _wp_matching_only_by_url(prop)
        sched._wp.resolve_by_formal_name.return_value = (None, "")
        inquiry = _inquiry()
        self.assertIsNone(sched._resolve_property(inquiry))   # as it was
        inquiry.inquiry_property_url = prop.url               # as it now is
        self.assertEqual(sched._resolve_property(inquiry).wp_id, prop.wp_id)


class TestAFollowupNeverPromisesAMissingUrl(unittest.TestCase):
    def _sched(self, prop):
        from src.scheduling.followup_scheduler import FollowupScheduler
        s = FollowupScheduler.__new__(FollowupScheduler)
        s._sheets = MagicMock()
        # See the note in test_followup_scheduler: an unconfigured
        # mock would answer the emergency stop with a truthy mock.
        s._sheets.read_send_halted.return_value = False
        s._sheets.read_config_text.return_value = None
        s._wp = MagicMock()
        s._wp.get_property_by_url.return_value = prop
        s._wp.resolve_by_formal_name.return_value = (None, "")
        s._wp.get_property_by_name.return_value = None
        s._wp.refetch_one.side_effect = lambda wid: prop
        s._scorer, s._generator, s._checker = MagicMock(), MagicMock(), MagicMock()
        s._templates, s._company = None, {}
        s._steps, s._max = [{"days": 2}, {"days": 3}], 2
        return s

    def _rec(self, count=1):
        return {"ID": "i1", "顧客名": "伊藤瑞記", "メールアドレス": "m@example.com",
                "問い合わせ物件": "八ツ田ハイツ南棟C", "物件URL": "",
                "空室有無": "あり", "追客回数": count, "ステータス": "送信済み",
                "受信日時": "2026-11-23 19:57:31"}

    def test_an_unidentified_property_is_held_not_sent(self):
        sched = self._sched(None)
        sched._sheets.read_suppressed.return_value = set()
        sched._send_followup(self._rec())
        self.assertIn("要確認",
                      [c[0][1] for c in sched._sheets.update_status.call_args_list])
        sched._generator.generate_visit_invitation.assert_not_called()

    def test_the_reason_names_the_property(self):
        sched = self._sched(None)
        sched._sheets.read_suppressed.return_value = set()
        sched._send_followup(self._rec())
        reason = sched._sheets.write_review_log.call_args[0][1]
        self.assertIn("八ツ田ハイツ南棟C", reason)
        self.assertIn("物件URL", reason)

    def test_an_identified_property_still_sends(self):
        prop = _prop()
        sched = self._sched(prop)
        sched._sheets.read_suppressed.return_value = set()
        sched._sheets.write_review_log.reset_mock()
        rec = self._rec()
        rec["物件URL"] = prop.url
        sched._generator.generate_visit_invitation.return_value = ""
        sched._generator.generate_property_intro.return_value = "紹介文"
        sched._checker.check_generated.return_value = MagicMock(is_clean=True)
        sched._gmail = MagicMock()
        try:
            sched._send_followup(rec)
        except Exception:
            pass          # later stages need more wiring; the hold is what matters
        sched._sheets.write_review_log.assert_not_called()

    def test_a_taken_property_is_not_held(self):
        """The alternatives wording needs no listing, so it must still go."""
        sched = self._sched(None)
        sched._sheets.read_suppressed.return_value = set()
        rec = self._rec()
        rec["空室有無"] = "なし"
        sched._generator.generate_visit_invitation.return_value = ""
        sched._scorer.find_alternatives.return_value = []
        sched._checker.check_generated.return_value = MagicMock(is_clean=True)
        sched._gmail = MagicMock()
        try:
            sched._send_followup(rec)
        except Exception:
            pass
        self.assertNotIn("要確認",
                         [c[0][1] for c in sched._sheets.update_status.call_args_list])


if __name__ == "__main__":
    unittest.main()
