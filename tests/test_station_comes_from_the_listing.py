"""
A customer is only ever told the station the listing page states.

On 2026-12-13 a mail about cell602 — a 1K in 愛知県豊田市小坂本町 — opened
「名鉄名古屋本線「堀田」駅から徒歩約5分」. 堀田 is in Nagoya, about 40km away.

Nothing was hallucinated and nothing was mis-matched. The listing was the right
one, and its 交通 text reads 「愛知環状線「新豊田」徒歩5分」. But its 沿線 taxonomy
also carried a 名鉄名古屋本線 → 堀田 pair that the 交通 text never mentions, and
the taxonomy is what the AI prompt was built from: it took the first 路線 and the
first 駅 of eight terms in no meaningful order, and wrote down what it was given.

The mail said both things at once — the 最寄駅 field already read the 交通 text,
so it printed 愛知環状線「新豊田」 directly above prose naming 堀田. Both now come
from `stated_access`, so they cannot disagree again.

46 of 2,064 listings had a taxonomy station absent from their own 交通 text.
"""
import unittest
from unittest.mock import MagicMock

from src.ai.draft_generator import DraftGenerator
from src.core.models import Property, parse_access
from src.email_builder.assembler import EmailAssembler

# Verbatim from WordPress listing 75775.
CELL602_ACCESS = "愛知環状線「新豊田」徒歩5分\r\n豊田線「豊田市」徒歩7分\r\n三河線「豊田市」徒歩7分"


def _prop(access=CELL602_ACCESS, station="堀田", line="名鉄名古屋本線",
          walk=5):
    """A listing whose taxonomy disagrees with its own 交通 text."""
    return Property(
        wp_id=75775, name="素材の魅力を楽しむ", url="https://x/p/", rent=68000,
        management_fee=6000, layout="1K", nearest_station=station,
        train_line=line, city="豊田市", walk_minutes=walk, category=[],
        equipment=["オートロック"], is_vacant=True, is_commission_free=False,
        area_sqm=38.18, building_type="", building_name="", room_number="602",
        address="愛知県豊田市小坂本町1丁目4-8", access=access)


class TestReadingTheAccessText(unittest.TestCase):
    def test_the_first_route_is_taken(self):
        self.assertEqual(parse_access(CELL602_ACCESS),
                         ("愛知環状線", "新豊田", 5))

    def test_a_station_written_with_its_suffix_loses_it(self):
        """The site writes both 「大門」 and 「大門駅」; 「大門駅」駅 reads badly."""
        self.assertEqual(parse_access("愛知環状線「大門駅」徒歩13分")[1], "大門")

    def test_a_route_without_a_walk_time_still_gives_the_station(self):
        self.assertEqual(parse_access("JR東海道線「刈谷」"), ("JR東海道線", "刈谷", None))

    def test_a_spaced_out_walk_time_is_read(self):
        self.assertEqual(parse_access("名鉄本線「牛田」 徒歩 約 20 分")[2], 20)

    def test_empty_text_yields_nothing_rather_than_guessing(self):
        self.assertEqual(parse_access(""), ("", "", None))
        self.assertEqual(parse_access(None), ("", "", None))

    def test_prose_without_a_station_yields_nothing(self):
        self.assertEqual(parse_access("駅から近いです")[1], "")


class TestTheListingTextWinsOverTheTaxonomy(unittest.TestCase):
    def test_the_stated_station_is_the_one_on_the_page(self):
        self.assertEqual(_prop().stated_access, ("愛知環状線", "新豊田", 5))

    def test_the_taxonomy_station_is_not_used(self):
        """堀田 is the value that reached three customers."""
        self.assertNotIn("堀田", _prop().stated_access)

    def test_the_taxonomy_is_used_when_there_is_no_access_text(self):
        """9 of 2,064 listings have none; they are not left blank."""
        p = _prop(access="")
        self.assertEqual(p.stated_access, ("名鉄名古屋本線", "堀田", 5))

    def test_the_missing_walk_placeholder_is_never_stated(self):
        """_first_int() yields 99999 when no walk time is recorded."""
        p = _prop(access="", walk=99999)
        self.assertIsNone(p.stated_access[2])

    def test_a_zero_walk_time_is_also_treated_as_unknown(self):
        self.assertIsNone(_prop(access="", walk=0).stated_access[2])


class TestWhatTheModelIsTold(unittest.TestCase):
    def _gen(self):
        g = DraftGenerator.__new__(DraftGenerator)
        return g

    def test_the_model_is_given_the_page_station(self):
        text = DraftGenerator._access_text(_prop())
        self.assertIn("新豊田", text)
        self.assertIn("徒歩約5分", text)

    def test_the_model_is_never_given_the_taxonomy_station(self):
        self.assertNotIn("堀田", DraftGenerator._access_text(_prop()))

    def test_an_unknown_walk_time_shortens_the_phrase(self):
        text = DraftGenerator._access_text(_prop(access="JR東海道線「刈谷」"))
        self.assertIn("刈谷", text)
        self.assertNotIn("徒歩", text)
        self.assertNotIn("99999", text)

    def test_no_location_at_all_is_said_plainly(self):
        p = _prop(access="", station="", line="", walk=99999)
        self.assertEqual(DraftGenerator._access_text(p), "情報なし")

    def test_the_prompt_carries_the_station_and_no_other(self):
        g = self._gen()
        g._property_intro_tpl = "交通：{access}/{layout}/{rent}/{management_fee}/" \
                                "{category}/{equipment}/{city}/{property_name}"
        g._call = MagicMock(return_value="ok")
        g.generate_property_intro(_prop())
        prompt = g._call.call_args[0][0]
        self.assertIn("新豊田", prompt)
        self.assertNotIn("堀田", prompt)


class TestTheMailCannotStateTwoStations(unittest.TestCase):
    """The 最寄駅 line and the AI prose are one fact, read once."""

    def test_the_field_and_the_prompt_agree(self):
        p = _prop()
        field = EmailAssembler._station_text(p)
        told = DraftGenerator._access_text(p)
        self.assertIn("新豊田", field)
        self.assertIn("新豊田", told)
        self.assertNotIn("堀田", field)
        self.assertNotIn("堀田", told)

    def test_they_still_agree_when_only_the_taxonomy_is_available(self):
        p = _prop(access="")
        self.assertIn("堀田", EmailAssembler._station_text(p))
        self.assertIn("堀田", DraftGenerator._access_text(p))

    def test_a_listing_with_no_location_shows_no_station_line(self):
        p = _prop(access="", station="", line="")
        self.assertEqual(EmailAssembler._station_text(p), "")


if __name__ == "__main__":
    unittest.main()
