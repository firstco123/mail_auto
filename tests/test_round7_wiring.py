"""
What the sheet now remembers about a match, and what the follow-up does with it.

伊藤様の2ndメール went out on 26 Nov naming 「八ツ田ハイツ南棟C」 above an empty
物件URL. The intake had matched that enquiry by attributes — SUUMO sends
賃料・間取り・専有面積・号室 in the body — but the row kept only the name the
portal sent, and that name ends in a wing letter, so nothing the follow-up could
try two days later reduced it to the 「八ツ田ハイツ南棟」 that `buildname` holds.

The URL was recorded first. The post ID recorded here is the durable form of the
same fix: a URL is built from the post slug, so renaming a listing changes it,
whereas the ID does not move. The area is recorded alongside it so a follow-up
can still keep its suggestions local when the listing itself has gone, and the
rooms already offered are recorded so the 2nd and 3rd mails do not repeat them.
"""
import unittest
from datetime import datetime
from unittest.mock import MagicMock

from src.core.models import Inquiry, Property
from src.core.inquiry_processor import InquiryProcessor
from src.matching.scoring_config import ScoringConfig, HOLD, NEUTRAL
from src.scheduling.followup_scheduler import FollowupScheduler


def _prop(wp_id=31148, vacant=True, city="愛知 その他エリア",
          address="愛知県知立市八ツ田町3-1"):
    return Property(
        wp_id=wp_id, name="リノベ物件", url=f"https://rentmagazine.jp/estate/{wp_id}/",
        rent=85000, management_fee=3000, layout="2LDK", nearest_station="知立",
        train_line="名鉄名古屋本線", city=city, walk_minutes=8,
        category=[], equipment=[], is_vacant=vacant, is_commission_free=False,
        area_sqm=55.0, building_type="マンション",
        building_name="八ツ田ハイツ南棟", room_number="C-5", address=address)


def _inquiry(**kw):
    base = dict(id="i1", received_at=datetime(2026, 11, 23),
                customer_name="伊藤瑞記", customer_email="mizuki@example.com",
                inquiry_property_name="八ツ田ハイツ南棟C",
                inquiry_property_url="", raw_body="", message_id="<a@jds>")
    base.update(kw)
    return Inquiry(**base)


def _processor(wp, config=None):
    sheets = MagicMock()
    proc = InquiryProcessor(
        gmail=MagicMock(), sheets=sheets, wp=wp, checker=MagicMock(),
        generator=MagicMock(), scorer=MagicMock(), gate=MagicMock(),
        company={"staff_name": "新家"}, followup_cfg={})
    if config is not None:
        proc._scoring = config
    return proc, sheets


def _wp_resolving_by_name(prop):
    wp = MagicMock()
    wp.get_property_by_post_id.return_value = None
    wp.get_property_by_url.return_value = None
    wp.resolve_by_formal_name.return_value = (prop, "八ツ田ハイツ南棟")
    wp.refetch_one.return_value = prop
    return wp


def _wp_resolving_nothing():
    wp = MagicMock()
    wp.get_property_by_post_id.return_value = None
    wp.get_property_by_url.return_value = None
    wp.resolve_by_formal_name.return_value = (None, "")
    wp.get_property_by_name.return_value = None
    wp.properties = []
    return wp


def _sched(**attrs):
    s = FollowupScheduler.__new__(FollowupScheduler)
    s._wp = MagicMock()
    s._sheets = MagicMock()
    s._scorer = MagicMock()
    s._generator = MagicMock()
    s._generator.generate_alt_intro.return_value = "ご紹介文"
    s._generator.generate_visit_invitation.return_value = ""
    s._generator.generate_property_intro.return_value = "物件紹介"
    for k, v in attrs.items():
        setattr(s, k, v)
    return s


class TestThePostIdIsRecorded(unittest.TestCase):
    def test_a_match_records_the_post_id_and_the_area(self):
        prop = _prop()
        proc, sheets = _processor(_wp_resolving_by_name(prop))
        inquiry = _inquiry()

        got, vacant = proc._lookup_property(inquiry, None)

        self.assertIs(got, prop)
        self.assertTrue(vacant)
        self.assertEqual(inquiry.matched_wp_id, 31148)
        # Resolved from the address, not from the catch-all area term.
        self.assertEqual(inquiry.inquiry_city, "知立市")
        sheets.record_match.assert_called_once_with("i1", 31148, "知立市")

    def test_a_failed_write_does_not_lose_the_mail(self):
        """The mail being built already has what it needs; only the follow-up
        would be poorer, so a Sheets failure here must never abort intake."""
        prop = _prop()
        proc, sheets = _processor(_wp_resolving_by_name(prop))
        sheets.record_match.side_effect = RuntimeError("Sheets is down")

        got, vacant = proc._lookup_property(_inquiry(), None)
        self.assertIs(got, prop)
        self.assertTrue(vacant)

    def test_the_area_falls_back_to_the_term_without_an_address(self):
        prop = _prop(city="岡崎市", address="")
        proc, sheets = _processor(_wp_resolving_by_name(prop))
        proc._lookup_property(_inquiry(), None)
        sheets.record_match.assert_called_once_with("i1", 31148, "岡崎市")


class TestAnUnidentifiedPropertyIsHeld(unittest.TestCase):
    def test_holding_is_the_default(self):
        proc, sheets = _processor(_wp_resolving_nothing())
        inquiry = _inquiry()

        got, vacant = proc._lookup_property(inquiry, None)

        self.assertIsNone(got)
        self.assertIsNone(vacant, "vacancy must stay unknown, not become False")
        self.assertEqual(inquiry.status, "要確認")
        sheets.update_status.assert_called_once_with("i1", "要確認")
        reason = sheets.write_review_log.call_args[0][1]
        self.assertIn("八ツ田ハイツ南棟C", reason)

    def test_the_operator_can_choose_neutral_wording_instead(self):
        proc, sheets = _processor(_wp_resolving_nothing(),
                                  ScoringConfig(unmatched_action=NEUTRAL))
        inquiry = _inquiry()

        got, vacant = proc._lookup_property(inquiry, None)

        self.assertIsNone(got)
        self.assertIsNone(vacant)
        self.assertNotEqual(inquiry.status, "要確認")
        sheets.update_status.assert_not_called()

    def test_the_default_config_holds(self):
        self.assertTrue(ScoringConfig().holds_when_unmatched)
        self.assertEqual(ScoringConfig().unmatched_action, HOLD)


class TestTheFollowupUsesThePostId(unittest.TestCase):
    def test_the_post_id_is_tried_before_the_url_or_the_name(self):
        s = _sched()
        s._wp.refetch_one.return_value = _prop(wp_id=31148)
        inquiry = _inquiry(matched_wp_id=31148,
                           inquiry_property_url="https://stale/url/")

        got = s._resolve_property(inquiry)

        self.assertEqual(got.wp_id, 31148)
        s._wp.refetch_one.assert_called_once_with(31148)
        s._wp.get_property_by_url.assert_not_called()
        s._wp.resolve_by_formal_name.assert_not_called()

    def test_an_unreadable_post_id_falls_back_to_the_old_chain(self):
        """A listing deleted since intake must not stop the resolution."""
        s = _sched()
        s._wp.refetch_one.return_value = None
        s._wp.get_property_by_url.return_value = _prop(wp_id=9)
        inquiry = _inquiry(matched_wp_id=31148,
                           inquiry_property_url="https://rentmagazine.jp/estate/9/")

        self.assertEqual(s._resolve_property(inquiry).wp_id, 9)

    def test_a_row_with_no_post_id_behaves_as_before(self):
        """Rows written before the column existed still resolve by name."""
        s = _sched()
        s._wp.get_property_by_url.return_value = None
        s._wp.resolve_by_formal_name.return_value = (_prop(wp_id=5), "x")
        inquiry = _inquiry()
        self.assertEqual(inquiry.matched_wp_id, 0)
        self.assertEqual(s._resolve_property(inquiry).wp_id, 5)
        s._wp.refetch_one.assert_not_called()


class TestTheFollowupKeepsTheArea(unittest.TestCase):
    def test_an_unresolved_enquiry_still_has_an_area_to_search_around(self):
        s = _sched()
        s._scorer.find_alternatives.return_value = []
        inquiry = _inquiry(inquiry_city="知立市", is_vacant=False)

        s._build_segments(inquiry, None)

        base = s._scorer.find_alternatives.call_args[0][0]
        self.assertEqual(base.municipality, "知立市")

    def test_without_a_recorded_area_there_is_simply_none(self):
        s = _sched()
        s._scorer.find_alternatives.return_value = []
        s._build_segments(_inquiry(is_vacant=False), None)
        base = s._scorer.find_alternatives.call_args[0][0]
        self.assertEqual(base.municipality, "")


class TestTheFollowupDoesNotRepeatASuggestion(unittest.TestCase):
    def test_previously_offered_rooms_are_excluded(self):
        s = _sched()
        s._scorer.find_alternatives.return_value = []
        inquiry = _inquiry(is_vacant=False, suggested_wp_ids=[101, 102, 103])

        s._build_segments(inquiry, None)

        kwargs = s._scorer.find_alternatives.call_args[1]
        self.assertEqual(kwargs["exclude_ids"], {101, 102, 103})

    def test_a_first_follow_up_excludes_nothing(self):
        s = _sched()
        s._scorer.find_alternatives.return_value = []
        s._build_segments(_inquiry(is_vacant=False), None)
        kwargs = s._scorer.find_alternatives.call_args[1]
        self.assertEqual(kwargs["exclude_ids"], set())

    def test_what_is_offered_is_added_to_what_was_offered_before(self):
        """The 3rd mail must exclude the 1st mail's rooms as well as the 2nd's."""
        s = _sched()
        offered = [_prop(wp_id=201), _prop(wp_id=202)]
        s._still_vacant = lambda p: True
        s._scorer.find_alternatives.return_value = offered
        inquiry = _inquiry(is_vacant=False, suggested_wp_ids=[101])

        _, _, alt_intros = s._build_segments(inquiry, None)

        self.assertEqual([p.wp_id for p, _ in alt_intros], [201, 202])
        # What _send_followup then records, once the mail has actually gone.
        combined = inquiry.suggested_wp_ids + [p.wp_id for p, _ in alt_intros]
        self.assertEqual(combined, [101, 201, 202])


class TestTheRowRoundTrips(unittest.TestCase):
    def test_the_new_columns_are_named(self):
        headers = Inquiry.sheets_headers()
        self.assertEqual(headers[-3:], ["物件ID", "紹介済み物件ID", "問い合わせエリア"])

    def test_the_row_is_as_wide_as_the_header(self):
        row = _inquiry(matched_wp_id=31148, suggested_wp_ids=[1, 2],
                       inquiry_city="知立市").to_sheets_row()
        self.assertEqual(len(row), len(Inquiry.sheets_headers()))
        self.assertEqual(row[-3:], [31148, "1,2", "知立市"])

    def test_an_unmatched_row_leaves_the_post_id_blank(self):
        """Not 0 — the sheet should read as "not recorded", not as post zero."""
        self.assertEqual(_inquiry().to_sheets_row()[-3], "")

    def test_the_columns_are_read_back(self):
        got = Inquiry.from_sheets_record({
            "ID": "i1", "物件ID": "31148",
            "紹介済み物件ID": "101,102,103", "問い合わせエリア": "知立市",
        })
        self.assertEqual(got.matched_wp_id, 31148)
        self.assertEqual(got.suggested_wp_ids, [101, 102, 103])
        self.assertEqual(got.inquiry_city, "知立市")

    def test_sheets_numeric_formatting_is_tolerated(self):
        """A numeric cell comes back as "31148.0", which int() alone rejects."""
        got = Inquiry.from_sheets_record({"ID": "i", "物件ID": "31148.0",
                                          "紹介済み物件ID": "101.0, 102.0"})
        self.assertEqual(got.matched_wp_id, 31148)
        self.assertEqual(got.suggested_wp_ids, [101, 102])

    def test_blank_and_broken_values_read_as_nothing_recorded(self):
        for value in ("", "   ", "なし", None):
            got = Inquiry.from_sheets_record({"ID": "i", "物件ID": value,
                                              "紹介済み物件ID": value})
            self.assertEqual(got.matched_wp_id, 0, value)
            self.assertEqual(got.suggested_wp_ids, [], value)

    def test_a_row_from_before_the_columns_existed_still_reads(self):
        got = Inquiry.from_sheets_record({"ID": "i1", "顧客名": "伊藤"})
        self.assertEqual(got.matched_wp_id, 0)
        self.assertEqual(got.suggested_wp_ids, [])
        self.assertEqual(got.inquiry_city, "")


class TestHeaderMigration(unittest.TestCase):
    """Columns are addressed by fixed index, so a reordered sheet is left be."""

    def _client(self):
        from src.integrations.sheets_client import SheetsClient
        c = SheetsClient.__new__(SheetsClient)
        c._retry = lambda fn, *a, **k: fn()
        return c

    def test_missing_columns_are_appended(self):
        ws = MagicMock()
        ws.title = "問い合わせ一覧"
        old = Inquiry.sheets_headers()[:-3]
        self._client()._add_missing_headers(ws, old)
        args = ws.update.call_args[0]
        self.assertEqual(args[0], [["物件ID", "紹介済み物件ID", "問い合わせエリア"]])
        self.assertEqual(args[1], "T1:V1")

    def test_a_complete_header_is_left_alone(self):
        ws = MagicMock()
        ws.title = "問い合わせ一覧"
        self._client()._add_missing_headers(ws, Inquiry.sheets_headers())
        ws.update.assert_not_called()

    def test_a_rearranged_header_is_never_rewritten(self):
        """Writing into a hand-reordered sheet would put a status in the wrong
        column, so the mismatch is reported and nothing is touched."""
        ws = MagicMock()
        ws.title = "問い合わせ一覧"
        shuffled = Inquiry.sheets_headers()[:-3]
        shuffled[2], shuffled[3] = shuffled[3], shuffled[2]
        self._client()._add_missing_headers(ws, shuffled)
        ws.update.assert_not_called()

    def test_trailing_spaces_in_a_header_do_not_block_the_migration(self):
        ws = MagicMock()
        ws.title = "問い合わせ一覧"
        padded = [h + " " for h in Inquiry.sheets_headers()[:-3]]
        self._client()._add_missing_headers(ws, padded)
        ws.update.assert_called_once()


if __name__ == "__main__":
    unittest.main()
