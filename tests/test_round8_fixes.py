"""
The four corrections asked for on 2026-11-30.

Two were the client's observations, two came out of checking their questions
against the live sheet:

* Designer enquiries had no size requirement at all, so a 3LDK at 107,000 yen
  drew a 1R at 99,000. The layout stays unconstrained deliberately — a
  renovated flat uses its space in ways the label describes badly — and the
  floor area does the work instead.
* Identifying the listing is not the same as knowing where it is. A listing
  with no 所在地 registered and only 「愛知 その他エリア」 for an area gives the
  suggestions nothing to centre on, and the portal states the address itself.
* 「74883,36856,7558」 written to Sheets came back as 74883368567558. Three post
  IDs fused into one number, so the follow-up excluded nothing.
* The blank line between the property name and its URL.
"""
import unittest
from datetime import datetime
from unittest.mock import MagicMock

from src.core.models import Inquiry, Property
from src.core.inquiry_processor import InquiryProcessor
from src.core.reflection import Reflection
from src.email_builder.assembler import EmailAssembler
from src.matching import area, scoring_config
from src.matching.property_scorer import PropertyScorer, _property_type
from src.matching.scoring_config import ScoringConfig
from src.integrations.sheets_client import SheetsClient, _SUGGESTED_COL


# ── ② designer floor area ───────────────────────────────────────────────────

def _d(wp_id, *, layout="2LDK", area_sqm=55.0, rent=70000, city="岡崎市"):
    """A designer listing: distinctive category, so _property_type says so."""
    return Property(
        wp_id=wp_id, name=f"物件{wp_id}", url=f"https://x/{wp_id}/", rent=rent,
        management_fee=5000, layout=layout, nearest_station="岡崎",
        train_line="名鉄名古屋本線", city=city, walk_minutes=8,
        category=["デザイナーズ"], equipment=[], is_vacant=True,
        is_commission_free=False, area_sqm=area_sqm, building_type="マンション",
        stations=["岡崎"], train_lines=["名鉄名古屋本線"])


class TestDesignerFloorArea(unittest.TestCase):
    def setUp(self):
        self.inquiry = _d(99, layout="3LDK", area_sqm=70.0, rent=107000)
        self.assertEqual(_property_type(self.inquiry), "designer")

    def test_a_much_smaller_room_is_no_longer_offered(self):
        """The live example: a 3LDK enquiry drew a 1R at a similar rent."""
        tiny = _d(1, layout="1R", area_sqm=25.0, rent=99000)
        self.assertEqual(
            PropertyScorer([tiny]).find_alternatives(self.inquiry), [])

    def test_a_comparable_room_still_is(self):
        ok = _d(1, layout="1LDK", area_sqm=50.0, rent=99000)   # 71% of 70
        self.assertEqual(
            [p.wp_id for p in PropertyScorer([ok]).find_alternatives(self.inquiry)],
            [1])

    def test_the_layout_is_still_not_constrained(self):
        """Deliberate: a renovated flat's layout label describes it poorly."""
        wide_open = _d(1, layout="1R", area_sqm=65.0, rent=99000)
        self.assertEqual(
            [p.wp_id for p in PropertyScorer([wide_open])
             .find_alternatives(self.inquiry)],
            [1])

    def test_the_bound_is_seventy_percent(self):
        self.assertEqual(ScoringConfig().area_floor_for("designer"), 0.7)
        just_over = _d(1, layout="2LDK", area_sqm=49.1, rent=99000)
        just_under = _d(2, layout="2LDK", area_sqm=48.9, rent=99000)
        got = PropertyScorer([just_over, just_under]).find_alternatives(self.inquiry)
        self.assertEqual([p.wp_id for p in got], [1])

    def test_it_is_adjustable_from_the_settings_sheet(self):
        cfg = scoring_config.from_sheet(
            {"専有面積下限_デザイナーズ型_パーセント": "50"}.get)
        self.assertEqual(cfg.area_floor_for("designer"), 0.5)
        smaller = _d(1, layout="1LDK", area_sqm=36.0, rent=99000)  # 51% of 70
        scorer = PropertyScorer([smaller])
        self.assertEqual(scorer.find_alternatives(self.inquiry), [])
        scorer.set_config(cfg)
        self.assertEqual(len(scorer.find_alternatives(self.inquiry)), 1)

    def test_the_other_types_keep_their_own_bounds(self):
        cfg = ScoringConfig()
        self.assertEqual(cfg.area_floor_for("single"), 0.7)
        self.assertEqual(cfg.area_floor_for("family"), 0.8)


# ── ③ the portal's address when the listing records no municipality ─────────

class TestIsMunicipality(unittest.TestCase):
    def test_a_real_city_is_one(self):
        for value in ("岡崎市", "知立市", "幸田町", "名古屋市中村区"):
            self.assertTrue(area.is_municipality(value), value)

    def test_a_nagoya_district_counts_as_its_city(self):
        self.assertTrue(area.is_municipality("名古屋市 東エリア"))

    def test_the_catch_all_is_not_one(self):
        self.assertFalse(area.is_municipality(area.UNKNOWN))

    def test_a_blank_is_not_one(self):
        self.assertFalse(area.is_municipality(""))
        self.assertFalse(area.is_municipality("   "))


def _reflection(address=""):
    r = Reflection.__new__(Reflection)
    r.extras = {"所在地": address} if address else {}
    return r


def _listing(wp_id=500, city="愛知 その他エリア", address=""):
    return Property(
        wp_id=wp_id, name="物件", url=f"https://x/{wp_id}/", rent=70000,
        management_fee=0, layout="2LDK", nearest_station="", train_line="",
        city=city, walk_minutes=8, category=[], equipment=[], is_vacant=True,
        is_commission_free=False, area_sqm=55.0, building_type="",
        building_name="テスト棟", address=address)


class TestTheAreaOfAMatchedListing(unittest.TestCase):
    def _proc(self):
        return InquiryProcessor(
            gmail=MagicMock(), sheets=MagicMock(), wp=MagicMock(),
            checker=MagicMock(), generator=MagicMock(), scorer=MagicMock(),
            gate=MagicMock(), company={}, followup_cfg={})

    def test_the_listings_own_address_wins(self):
        prop = _listing(city="愛知 その他エリア", address="愛知県知立市八ツ田町3-1")
        got = self._proc()._municipality_for(
            prop, _reflection("愛知県岡崎市明大寺町1-1"))
        self.assertEqual(got, "知立市")

    def test_a_usable_area_term_is_kept(self):
        prop = _listing(city="岡崎市", address="")
        got = self._proc()._municipality_for(
            prop, _reflection("愛知県知立市八ツ田町3-1"))
        self.assertEqual(got, "岡崎市")

    def test_the_portals_address_rescues_a_listing_with_neither(self):
        """Identified, but nowhere in particular — the enquiry mail knows."""
        prop = _listing(city="愛知 その他エリア", address="")
        got = self._proc()._municipality_for(
            prop, _reflection("愛知県知立市八ツ田町3-1"))
        self.assertEqual(got, "知立市")

    def test_a_blank_area_term_is_rescued_too(self):
        prop = _listing(city="", address="")
        got = self._proc()._municipality_for(
            prop, _reflection("愛知県豊田市西町1-1"))
        self.assertEqual(got, "豊田市")

    def test_without_a_portal_address_the_catch_all_stands(self):
        """Nothing is invented: the bucket is returned and scores as unknown."""
        prop = _listing(city="愛知 その他エリア", address="")
        self.assertEqual(self._proc()._municipality_for(prop, None),
                         "愛知 その他エリア")
        self.assertEqual(self._proc()._municipality_for(prop, _reflection("")),
                         "愛知 その他エリア")

    def test_a_web_form_enquiry_has_no_address_to_offer(self):
        prop = _listing(city="愛知 その他エリア", address="")
        self.assertEqual(self._proc()._municipality_for(prop, _reflection()),
                         "愛知 その他エリア")


# ── ④ the suggestion list must survive Sheets ───────────────────────────────

class TestTheSuggestionListIsStored(unittest.TestCase):
    def _client(self):
        c = SheetsClient.__new__(SheetsClient)
        c._retry = lambda fn, *a, **k: fn()
        c.find_inquiry_row = lambda _id: 7
        self.ws = MagicMock()
        c._ws = lambda _key: self.ws
        return c

    def test_it_is_written_raw_so_sheets_cannot_read_it_as_a_number(self):
        """USER_ENTERED turned 「74883,36856,7558」 into 74883368567558."""
        self._client().record_suggested("i1", [74883, 36856, 7558])
        self.ws.update_cell.assert_not_called()
        args, kwargs = self.ws.update.call_args
        self.assertEqual(args[0], [["74883,36856,7558"]])
        self.assertEqual(kwargs["value_input_option"], "RAW")

    def test_it_writes_to_the_suggestions_column(self):
        self._client().record_suggested("i1", [1])
        self.assertEqual(self.ws.update.call_args[0][1],
                         "%s7" % chr(ord("A") + _SUGGESTED_COL - 1))

    def test_a_repeated_id_is_recorded_once(self):
        self._client().record_suggested("i1", [101, 102, 101, 103])
        self.assertEqual(self.ws.update.call_args[0][0],
                         [["101,102,103"]])

    def test_an_empty_list_clears_the_cell(self):
        self._client().record_suggested("i1", [])
        self.assertEqual(self.ws.update.call_args[0][0], [[""]])

    def test_other_fields_still_go_through_the_normal_path(self):
        """Dates must stay real dates in the sheet, not text."""
        c = self._client()
        c.update_inquiry_field("i1", 16, "2026-11-30 10:00:00")
        self.ws.update_cell.assert_called_once()
        self.ws.update.assert_not_called()

    def test_the_round_trip_survives(self):
        ids = [74883, 36856, 7558]
        self._client().record_suggested("i1", ids)
        stored = self.ws.update.call_args[0][0][0][0]
        back = Inquiry.from_sheets_record({"ID": "i", "紹介済み物件ID": stored})
        self.assertEqual(back.suggested_wp_ids, ids)


# ── ⑧ no blank line between the property name and its URL ───────────────────

_CO = {"staff_name": "新家", "tel_reservation": "0566-70-8282",
       "discount_url": "https://x/c/", "mypage_url": "https://x/m/",
       "line_url": "https://x/l/"}


def _mail_prop(vacant=True):
    return Property(
        wp_id=1, name="海外テイストなビッグワンルーム",
        url="https://rentmagazine.jp/estate/1", rent=65000, management_fee=3210,
        layout="1R", nearest_station="", train_line="名鉄本線", city="知立市",
        walk_minutes=20, category=[], equipment=[], is_vacant=vacant,
        is_commission_free=False, area_sqm=50.0, building_type="マンション",
        building_name="bonitorosa Ⅰ・Ⅱ", room_number="205", address="")


def _mail_inquiry(vacant=True, prop=None):
    return Inquiry(
        id="i", received_at=datetime(2026, 11, 30, 10, 0),
        customer_name="大寺 啓未", customer_email="a@b.c",
        inquiry_property_name="ボニートロッサⅠ205", inquiry_property_url="",
        raw_body="", is_vacant=vacant,
        matched_property=prop if prop is not None else _mail_prop(vacant))


def _url_follows_name(body: str, url: str) -> bool:
    """Is the URL on the very next line after every name line?"""
    lines = body.split("\n")
    seen = False
    for i, line in enumerate(lines):
        if "物件名／タイトル：" in line:
            seen = True
            if i + 1 >= len(lines) or lines[i + 1].strip() == "":
                return False
    return seen


class TestTheUrlSitsDirectlyUnderTheName(unittest.TestCase):
    def test_in_the_first_mail(self):
        a = EmailAssembler(_CO, True)
        _, body = a.build_first_mail_parts(_mail_inquiry(), "AI紹介文", "", [])
        self.assertTrue(_url_follows_name(body, "https://rentmagazine.jp/estate/1"),
                        body)

    def test_in_the_second_mail(self):
        a = EmailAssembler(_CO, True)
        _, body = a.build_second_mail_parts(_mail_inquiry(), "AI紹介文", "", [])
        self.assertTrue(_url_follows_name(body, ""), body)

    def test_in_the_third_mail(self):
        a = EmailAssembler(_CO, True)
        _, body = a.build_third_mail_parts(_mail_inquiry(), "AI紹介文", "", [])
        self.assertTrue(_url_follows_name(body, ""), body)

    def test_in_the_recommended_properties_of_a_first_mail(self):
        alt = _mail_prop()
        a = EmailAssembler(_CO, True)
        _, body = a.build_first_mail_parts(
            _mail_inquiry(vacant=False), "", "", [(alt, "おすすめ紹介文")])
        self.assertIn("◆おすすめ物件", body)
        self.assertTrue(_url_follows_name(body, ""), body)

    def test_in_the_recommended_properties_of_a_follow_up(self):
        alt = _mail_prop()
        a = EmailAssembler(_CO, True)
        _, body = a.build_second_mail_parts(
            _mail_inquiry(vacant=False), "", "", [(alt, "おすすめ紹介文")])
        self.assertIn("◆おすすめ物件", body)
        self.assertTrue(_url_follows_name(body, ""), body)

    def test_the_initial_cost_note_is_still_there(self):
        """Tightening the block must not drop the line below it."""
        a = EmailAssembler(_CO, True)
        _, body = a.build_second_mail_parts(_mail_inquiry(), "AI紹介文", "", [])
        self.assertIn("※上記URL内に初期費用を記載させていただきました", body)
        self.assertIn("https://rentmagazine.jp/estate/1", body)


if __name__ == "__main__":
    unittest.main()
