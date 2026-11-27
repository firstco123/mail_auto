"""
The alternative-property selection the client specified on 2026-11-27.

Three things here are worth more than the individual numbers:

* The category and equipment tiers are capped. Before the cap, a listing's 29.6
  categories at 15 points each gave a median score of 475 and swamped every
  other signal — the station that a customer actually cares about moved the
  ranking by 100 points out of 500.
* Candidates must pass hard conditions before they are scored at all, and the
  area search stops at the same 生活圏. It used to widen to every area, which
  answered a 半田市 enquiry with 名古屋市 rooms 45 km away.
* Equal scores are common in the new range — a live sample had three candidates
  at exactly 249 — so the client's tiebreak order decides what the customer
  actually reads.
"""
import unittest

from src.core.models import Property
from src.matching import area
from src.matching.property_scorer import PropertyScorer, _property_type
from src.matching import scoring_config
from src.matching.scoring_config import ScoringConfig


def _prop(wp_id, *, rent=70000, layout="2LDK", city="岡崎市", station="岡崎",
          line="名鉄名古屋本線", walk=8, cats=(), equip=(), area_sqm=55.0,
          vacant=True, address=""):
    return Property(
        wp_id=wp_id, name=f"物件{wp_id}",
        url=f"https://rentmagazine.jp/estate/{wp_id}/",
        rent=rent, management_fee=5000, layout=layout,
        nearest_station=station, train_line=line, city=city, walk_minutes=walk,
        category=list(cats), equipment=list(equip), is_vacant=vacant,
        is_commission_free=False, area_sqm=area_sqm, building_type="マンション",
        stations=[station] if station else [], train_lines=[line] if line else [],
        address=address)


def _scores(scorer, inquiry):
    """{wp_id: score} for everything that passes the required conditions."""
    df = scorer._eligible(inquiry, set())
    if df.empty:
        return {}
    df = scorer._score(df, inquiry, _property_type(inquiry))
    return {int(r["wp_id"]): int(r["score"]) for _, r in df.iterrows()}


class TestBaseWeights(unittest.TestCase):
    def test_station_beats_line_which_beats_city(self):
        # A 2LDK enquiry is a family enquiry, so every candidate here also
        # collects the family bonus: 20 for the same city and 10 for being
        # within 90% of the enquiry's floor area.
        inquiry = _prop(99, station="岡崎", line="名鉄名古屋本線", city="岡崎市")
        pool = [
            # 100 station + 40 city + 30 rent + 30 layout + 30 family = 230
            _prop(1, station="岡崎", line="名鉄名古屋本線", city="岡崎市"),
            # 60 for the line in place of the 100: 190
            _prop(2, station="美合", line="名鉄名古屋本線", city="岡崎市"),
            # Neither station nor line: 130
            _prop(3, station="刈谷", line="JR東海道本線", city="岡崎市"),
        ]
        got = _scores(PropertyScorer(pool), inquiry)
        self.assertEqual(got, {1: 230, 2: 190, 3: 130})

    def test_the_line_bonus_does_not_stack_on_the_station_bonus(self):
        """100 for the station, not 160 for the station and its line."""
        inquiry = _prop(99, station="岡崎", line="名鉄名古屋本線", city="知立市")
        pool = [_prop(1, station="岡崎", line="名鉄名古屋本線", city="知立市")]
        # 100 station + 40 city + 30 rent + 30 layout + 30 family = 230.
        # Stacking both access tiers would make it 290.
        self.assertEqual(_scores(PropertyScorer(pool), inquiry), {1: 230})

    def test_rent_difference_is_tiered(self):
        inquiry = _prop(99, rent=70000, station="", line="", city="")
        pool = [
            _prop(1, rent=75000, station="", line="", city=""),   # +30
            _prop(2, rent=82000, station="", line="", city=""),   # +15
            # 20% tolerance rules anything further out, so the 0-point band
            # cannot be reached from inside the required conditions.
        ]
        got = _scores(PropertyScorer(pool), inquiry)
        self.assertEqual(got[1] - got[2], 15)

    def test_layout_match_is_worth_thirty(self):
        inquiry = _prop(99, layout="2LDK", station="", line="", city="")
        pool = [_prop(1, layout="2LDK", station="", line="", city=""),
                _prop(2, layout="3LDK", station="", line="", city="")]
        got = _scores(PropertyScorer(pool), inquiry)
        self.assertEqual(got[1] - got[2], 30)

    def test_a_blank_layout_is_not_a_match(self):
        """Two listings with no layout recorded are not "the same layout".

        Shown on a designer enquiry because that is the one type with no
        layout requirement — single and family reject an unrecorded layout
        outright, so the question never reaches the scoring.
        """
        blank = _prop(99, layout="", cats=["デザイナーズ"],
                      station="", line="", city="")
        pool = [_prop(1, layout="", cats=["デザイナーズ"],
                      station="", line="", city="")]
        # 30 rent + 5 category + 20 designer, and no layout points.
        self.assertEqual(_scores(PropertyScorer(pool), blank), {1: 55})

        named = _prop(99, layout="2LDK", cats=["デザイナーズ"],
                      station="", line="", city="")
        pool = [_prop(1, layout="2LDK", cats=["デザイナーズ"],
                      station="", line="", city="")]
        self.assertEqual(_scores(PropertyScorer(pool), named), {1: 85})


class TestTheCapsThatMakeScoringWork(unittest.TestCase):
    def test_category_matches_are_capped_at_twenty(self):
        shared = [f"カテゴリ{i}" for i in range(10)]     # 10 x 5 = 50 uncapped
        inquiry = _prop(99, cats=shared, station="", line="", city="")
        pool = [_prop(1, cats=shared, station="", line="", city="")]
        # 30 rent + 30 layout + 20 capped categories + 10 family floor area
        self.assertEqual(_scores(PropertyScorer(pool), inquiry), {1: 90})

    def test_equipment_matches_are_capped_at_twenty(self):
        shared = [f"設備{i}" for i in range(15)]         # 15 x 2 = 30 uncapped
        inquiry = _prop(99, equip=shared, station="", line="", city="")
        pool = [_prop(1, equip=shared, station="", line="", city="")]
        self.assertEqual(_scores(PropertyScorer(pool), inquiry), {1: 90})

    def test_a_duplicated_category_is_counted_once(self):
        """The substring scan this replaced could score one category twice."""
        inquiry = _prop(99, cats=["ペット相談"], station="", line="", city="")
        pool = [_prop(1, cats=["ペット相談", "ペット相談"],
                      station="", line="", city="")]
        # 5 for the one category, not 10 for it counted twice.
        self.assertEqual(_scores(PropertyScorer(pool), inquiry), {1: 75})

    def test_a_station_outweighs_a_full_set_of_categories(self):
        """The point of the caps: proximity decides, not tag count.

        Uncapped, the 29.6 categories a real listing carries were worth 444
        points and a same-station room could not catch a distant one.
        """
        cats = [f"カテゴリ{i}" for i in range(30)]
        inquiry = _prop(99, station="岡崎", city="岡崎市", cats=cats)
        pool = [
            _prop(1, station="岡崎", city="岡崎市", cats=[]),        # near, untagged
            _prop(2, station="美合", city="岡崎市", cats=cats),      # tagged, further
        ]
        got = _scores(PropertyScorer(pool), inquiry)
        self.assertGreater(got[1], got[2])


class TestRequiredConditions(unittest.TestCase):
    def test_the_enquiry_itself_is_never_offered(self):
        inquiry = _prop(7)
        self.assertEqual(
            PropertyScorer([_prop(7)]).find_alternatives(inquiry), [])

    def test_a_room_that_has_gone_is_not_offered(self):
        inquiry = _prop(99)
        self.assertEqual(
            PropertyScorer([_prop(1, vacant=False)]).find_alternatives(inquiry), [])

    def test_a_room_with_no_rent_registered_is_not_offered(self):
        inquiry = _prop(99)
        self.assertEqual(
            PropertyScorer([_prop(1, rent=0)]).find_alternatives(inquiry), [])

    def test_rent_must_be_within_twenty_percent(self):
        inquiry = _prop(99, rent=100000)
        pool = [_prop(1, rent=120000), _prop(2, rent=80000),
                _prop(3, rent=121000), _prop(4, rent=79000)]
        got = _scores(PropertyScorer(pool), inquiry)
        self.assertEqual(set(got), {1, 2})

    def test_the_rent_tolerance_is_configurable(self):
        inquiry = _prop(99, rent=100000)
        scorer = PropertyScorer([_prop(1, rent=130000)])
        self.assertEqual(_scores(scorer, inquiry), {})
        scorer.set_config(ScoringConfig(rent_tolerance_pct=40))
        self.assertIn(1, _scores(scorer, inquiry))

    def test_a_single_enquiry_is_not_offered_a_family_layout(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0)
        self.assertEqual(_property_type(inquiry), "single")
        pool = [_prop(1, layout="1K", area_sqm=25.0),
                _prop(2, layout="3LDK", area_sqm=70.0)]
        self.assertEqual(set(_scores(PropertyScorer(pool), inquiry)), {1})

    def test_a_family_enquiry_is_not_offered_anything_under_a_2dk(self):
        inquiry = _prop(99, layout="3LDK", area_sqm=70.0)
        self.assertEqual(_property_type(inquiry), "family")
        pool = [_prop(1, layout="2DK", area_sqm=60.0),
                _prop(2, layout="1LDK", area_sqm=60.0)]
        self.assertEqual(set(_scores(PropertyScorer(pool), inquiry)), {1})

    def test_floor_area_has_a_lower_bound_per_type(self):
        # single: 70% of 30 m2 = 21
        inquiry = _prop(99, layout="1K", area_sqm=30.0)
        pool = [_prop(1, layout="1K", area_sqm=22.0),
                _prop(2, layout="1K", area_sqm=20.0)]
        self.assertEqual(set(_scores(PropertyScorer(pool), inquiry)), {1})

    def test_the_largest_layout_the_site_offers_is_not_treated_as_the_smallest(self):
        """「それ以上」 is the site's value for anything above a 4LDK.

        Unranked it scored 0, below a 1R, so a family enquiry rejected the
        largest rooms on the site for being too small.
        """
        inquiry = _prop(99, layout="4LDK", area_sqm=90.0)
        pool = [_prop(1, layout="それ以上", area_sqm=95.0)]
        self.assertEqual(set(_scores(PropertyScorer(pool), inquiry)), {1})

    def test_an_enquiry_with_no_floor_area_keeps_every_size(self):
        """Nothing to compare against must not silently reject everything."""
        inquiry = _prop(99, layout="1K", area_sqm=0.0)
        pool = [_prop(1, layout="1K", area_sqm=22.0)]
        self.assertEqual(set(_scores(PropertyScorer(pool), inquiry)), {1})


class TestScoreFloors(unittest.TestCase):
    def test_a_candidate_below_the_floor_is_not_offered(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, city="岡崎市",
                        station="", line="")
        # 40 city + 30 rent + 30 layout + 10 single walk-time = 110
        candidate = _prop(1, layout="1K", area_sqm=25.0, city="岡崎市",
                          station="", line="")
        scorer = PropertyScorer([candidate])
        self.assertEqual(_scores(scorer, inquiry), {1: 110})
        self.assertEqual(len(scorer.find_alternatives(inquiry)), 1)

        scorer.set_config(ScoringConfig(floors={"single": 111}))
        self.assertEqual(scorer.find_alternatives(inquiry), [])

    def test_the_designer_floor_is_higher_than_the_others(self):
        cfg = ScoringConfig()
        self.assertEqual(cfg.floor_for("single"), 100)
        self.assertEqual(cfg.floor_for("family"), 100)
        self.assertEqual(cfg.floor_for("designer"), 120)

    def test_each_type_is_judged_against_its_own_floor(self):
        inquiry = _prop(99, cats=["デザイナーズ"], city="岡崎市",
                        station="", line="")
        self.assertEqual(_property_type(inquiry), "designer")
        # 40 city + 30 rent + 30 layout + 5 category + 20 designer = 125
        candidate = _prop(1, cats=["デザイナーズ"], city="岡崎市",
                          station="", line="")
        scorer = PropertyScorer([candidate])
        self.assertEqual(_scores(scorer, inquiry), {1: 125})
        self.assertEqual(len(scorer.find_alternatives(inquiry)), 1)
        # Raising only the family floor must not touch a designer enquiry.
        scorer.set_config(ScoringConfig(floors={"family": 999, "designer": 120}))
        self.assertEqual(len(scorer.find_alternatives(inquiry)), 1)


class TestTypeBonuses(unittest.TestCase):
    def test_a_single_enquiry_weights_the_station_more_heavily(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, station="岡崎",
                        city="岡崎市")
        pool = [_prop(1, layout="1K", area_sqm=25.0, station="岡崎",
                      city="岡崎市", walk=20),
                _prop(2, layout="1K", area_sqm=25.0, station="美合",
                      city="岡崎市", walk=20)]
        got = _scores(PropertyScorer(pool), inquiry)
        # 100 + 30 single bonus against 60 + 20 single bonus
        self.assertEqual(got[1] - got[2], 50)

    def test_a_short_walk_only_counts_when_it_is_recorded(self):
        """99999 is the "no walk time" sentinel and must not earn the bonus."""
        inquiry = _prop(99, layout="1K", area_sqm=25.0, station="", line="")
        pool = [_prop(1, layout="1K", area_sqm=25.0, walk=10,
                      station="", line=""),
                _prop(2, layout="1K", area_sqm=25.0, walk=99999,
                      station="", line="")]
        got = _scores(PropertyScorer(pool), inquiry)
        self.assertEqual(got[1] - got[2], 10)

    def test_a_family_enquiry_rewards_the_same_city_and_a_similar_size(self):
        inquiry = _prop(99, layout="3LDK", area_sqm=70.0, city="岡崎市",
                        station="", line="")
        pool = [_prop(1, layout="3LDK", area_sqm=70.0, city="岡崎市",
                      station="", line=""),
                _prop(2, layout="3LDK", area_sqm=60.0, city="岡崎市",
                      station="", line="")]
        got = _scores(PropertyScorer(pool), inquiry)
        # 63 m2 is the 90% line, so only the first earns the size bonus.
        self.assertEqual(got[1] - got[2], 10)

    def test_the_designer_bonus_is_capped_at_forty(self):
        traits = ["デザイナーズ", "リノベーション", "ガレージ", "秘密基地"]
        inquiry = _prop(99, cats=traits, city="岡崎市", station="", line="")
        pool = [_prop(1, cats=traits, city="岡崎市", station="", line=""),
                _prop(2, cats=traits[:2], city="岡崎市", station="", line="")]
        got = _scores(PropertyScorer(pool), inquiry)
        # Four traits and two traits both reach the 40-point cap; only the
        # capped category tier (20 vs 10) still separates them.
        self.assertEqual(got[1] - got[2], 10)


class TestTiebreaks(unittest.TestCase):
    """The order the client set for candidates on equal scores."""

    def test_a_single_enquiry_prefers_the_closest_rent(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, rent=70000,
                        station="岡崎", city="岡崎市")
        pool = [_prop(1, layout="1K", area_sqm=25.0, rent=79000,
                      station="岡崎", city="岡崎市"),
                _prop(2, layout="1K", area_sqm=25.0, rent=71000,
                      station="岡崎", city="岡崎市")]
        scorer = PropertyScorer(pool)
        got = _scores(scorer, inquiry)
        self.assertEqual(got[1], got[2], "fixture must produce a genuine tie")
        self.assertEqual([p.wp_id for p in scorer.find_alternatives(inquiry)],
                         [2, 1])

    def test_a_single_enquiry_then_prefers_the_shorter_walk(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, rent=70000,
                        station="岡崎", city="岡崎市", walk=5)
        pool = [_prop(1, layout="1K", area_sqm=25.0, rent=71000,
                      station="岡崎", city="岡崎市", walk=9),
                _prop(2, layout="1K", area_sqm=25.0, rent=71000,
                      station="岡崎", city="岡崎市", walk=4)]
        scorer = PropertyScorer(pool)
        got = _scores(scorer, inquiry)
        self.assertEqual(got[1], got[2])
        self.assertEqual([p.wp_id for p in scorer.find_alternatives(inquiry)],
                         [2, 1])

    def test_a_family_enquiry_prefers_the_closer_size_over_the_shorter_walk(self):
        """Where single puts the walk third, family puts the floor area third."""
        inquiry = _prop(99, layout="3LDK", area_sqm=70.0, rent=70000,
                        station="岡崎", city="岡崎市")
        pool = [
            # Nearer in size, longer walk.
            _prop(1, layout="3LDK", area_sqm=69.0, rent=71000,
                  station="岡崎", city="岡崎市", walk=9),
            # Further in size, shorter walk.
            _prop(2, layout="3LDK", area_sqm=66.0, rent=71000,
                  station="岡崎", city="岡崎市", walk=4),
        ]
        scorer = PropertyScorer(pool)
        got = _scores(scorer, inquiry)
        self.assertEqual(got[1], got[2])
        self.assertEqual([p.wp_id for p in scorer.find_alternatives(inquiry)],
                         [1, 2])

    def test_a_designer_enquiry_prefers_more_matching_traits(self):
        """Above rent, unlike the other two types — and the cap makes it bite.

        Three traits and two both reach the 40-point cap, so without this
        tiebreak the closer rent would win and the more distinctive room lose.
        """
        traits = ["デザイナーズ", "リノベーション", "ガレージ"]
        inquiry = _prop(99, cats=traits + ["ペット相談"], rent=70000,
                        city="岡崎市", station="岡崎")
        pool = [
            # Two traits plus a plain category, so three categories match
            # either way and the capped category tier cannot separate them.
            # Closer rent.
            _prop(1, cats=traits[:2] + ["ペット相談"], rent=70000,
                  city="岡崎市", station="岡崎"),
            # Three traits, rent a little further off. Both reach the 40-point
            # designer cap, so only the tiebreak tells them apart.
            _prop(2, cats=traits, rent=71000, city="岡崎市", station="岡崎"),
        ]
        scorer = PropertyScorer(pool)
        got = _scores(scorer, inquiry)
        self.assertEqual(got[1], got[2], "fixture must produce a genuine tie")
        self.assertEqual([p.wp_id for p in scorer.find_alternatives(inquiry)],
                         [2, 1])

    def test_identical_candidates_fall_back_to_the_post_id(self):
        """Fully equal rooms get a stable order rather than an arbitrary one."""
        inquiry = _prop(99, layout="1K", area_sqm=25.0, station="岡崎",
                        city="岡崎市")
        pool = [_prop(55, layout="1K", area_sqm=25.0, station="岡崎",
                      city="岡崎市"),
                _prop(12, layout="1K", area_sqm=25.0, station="岡崎",
                      city="岡崎市"),
                _prop(33, layout="1K", area_sqm=25.0, station="岡崎",
                      city="岡崎市")]
        scorer = PropertyScorer(pool)
        self.assertEqual([p.wp_id for p in scorer.find_alternatives(inquiry)],
                         [12, 33, 55])


class TestAlreadySuggested(unittest.TestCase):
    def setUp(self):
        self.inquiry = _prop(99, layout="1K", area_sqm=25.0, station="岡崎",
                             city="岡崎市")
        self.pool = [_prop(i, layout="1K", area_sqm=25.0, station="岡崎",
                           city="岡崎市") for i in (1, 2, 3, 4)]
        self.scorer = PropertyScorer(self.pool)

    def test_a_room_already_offered_is_not_offered_again(self):
        first = [p.wp_id for p in self.scorer.find_alternatives(self.inquiry)]
        self.assertEqual(first, [1, 2, 3])
        second = self.scorer.find_alternatives(
            self.inquiry, exclude_ids=set(first))
        self.assertEqual([p.wp_id for p in second], [4])

    def test_fewer_suggestions_rather_than_a_repeat(self):
        """The client's rule: do not top the list back up to three."""
        remaining = self.scorer.find_alternatives(
            self.inquiry, exclude_ids={1, 2, 3})
        self.assertEqual(len(remaining), 1)

    def test_nothing_left_means_nothing_offered(self):
        self.assertEqual(
            self.scorer.find_alternatives(self.inquiry,
                                          exclude_ids={1, 2, 3, 4}), [])


class TestSuggestionCount(unittest.TestCase):
    def test_at_most_three_by_default(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, station="岡崎",
                        city="岡崎市")
        pool = [_prop(i, layout="1K", area_sqm=25.0, station="岡崎",
                      city="岡崎市") for i in range(1, 9)]
        self.assertEqual(len(PropertyScorer(pool).find_alternatives(inquiry)), 3)

    def test_the_maximum_is_configurable(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, station="岡崎",
                        city="岡崎市")
        pool = [_prop(i, layout="1K", area_sqm=25.0, station="岡崎",
                      city="岡崎市") for i in range(1, 9)]
        scorer = PropertyScorer(pool, ScoringConfig(max_suggestions=2))
        self.assertEqual(len(scorer.find_alternatives(inquiry)), 2)

    def test_setting_it_to_zero_switches_suggestions_off(self):
        inquiry = _prop(99, layout="1K", area_sqm=25.0, station="岡崎",
                        city="岡崎市")
        scorer = PropertyScorer(
            [_prop(1, layout="1K", area_sqm=25.0, station="岡崎", city="岡崎市")],
            ScoringConfig(max_suggestions=0))
        self.assertEqual(scorer.find_alternatives(inquiry), [])


class TestMunicipalityResolution(unittest.TestCase):
    """The 「愛知 その他エリア」 catch-all, and why it had to stop being a city."""

    def test_the_address_decides_when_it_is_recorded(self):
        p = _prop(1, city="愛知 その他エリア", address="愛知県知立市八ツ田町3-1")
        self.assertEqual(p.municipality, "知立市")

    def test_the_area_term_is_used_when_there_is_no_address(self):
        self.assertEqual(_prop(1, city="岡崎市", address="").municipality, "岡崎市")

    def test_the_catch_all_survives_when_nothing_better_exists(self):
        p = _prop(1, city="愛知 その他エリア", address="")
        self.assertEqual(p.municipality, "愛知 その他エリア")

    def test_two_catch_all_listings_are_not_in_the_same_municipality(self):
        """The defect: 知立市 and 豊田市 share this term and are 20 km apart.

        Equality was tested before the catch-all, so every pair of listings
        whose area was merely unknown counted as same-city and collected the
        40-point bonus — and a 知立市 enquiry could rank a 豊田市 room above a
        genuine same-city match.
        """
        self.assertNotEqual(
            area.distance_tier(area.UNKNOWN, area.UNKNOWN), area.SAME)

    def test_an_address_rescues_a_catch_all_listing(self):
        inquiry = _prop(99, city="愛知 その他エリア",
                        address="愛知県知立市八ツ田町3-1",
                        station="", line="")
        pool = [
            _prop(1, city="愛知 その他エリア", address="愛知県知立市新池2-1",
                  station="", line=""),
            _prop(2, city="愛知 その他エリア", address="愛知県豊田市西町1-1",
                  station="", line=""),
        ]
        self.assertEqual(area.distance_tier("知立市", "知立市"), area.SAME)
        self.assertEqual(area.distance_tier("知立市", "豊田市"), area.ADJACENT)
        got = _scores(PropertyScorer(pool), inquiry)
        # 知立市 is the same municipality: 40 points, plus the family bonus of
        # 20. 豊田市 is merely adjacent: 20, and no family bonus. Before the
        # address was consulted both read as 「愛知 その他エリア」 and the two
        # scored identically.
        self.assertEqual(got[1] - got[2], 40)

    def test_resolve_city_prefers_the_address(self):
        self.assertEqual(
            area.resolve_city("愛知県豊田市西町1-1", "愛知 その他エリア"), "豊田市")
        self.assertEqual(area.resolve_city("", "岡崎市"), "岡崎市")
        self.assertEqual(area.resolve_city("", ""), "")


class TestConfigFromSheet(unittest.TestCase):
    def test_an_empty_sheet_gives_the_agreed_defaults(self):
        cfg = scoring_config.from_sheet(lambda key: "")
        self.assertEqual(cfg.floors,
                         {"single": 100, "family": 100, "designer": 120})
        self.assertEqual(cfg.rent_tolerance_pct, 20)
        self.assertEqual(cfg.max_suggestions, 3)
        self.assertTrue(cfg.holds_when_unmatched)

    def test_values_are_read_from_the_sheet(self):
        sheet = {"スコア下限_単身型": "140",
                 "スコア下限_デザイナーズ型": "150",
                 "賃料許容範囲_パーセント": "25",
                 "最大紹介件数": "2",
                 "専有面積下限_ファミリー型_パーセント": "85"}
        cfg = scoring_config.from_sheet(sheet.get)
        self.assertEqual(cfg.floor_for("single"), 140)
        self.assertEqual(cfg.floor_for("designer"), 150)
        self.assertEqual(cfg.floor_for("family"), 100)       # untouched
        self.assertEqual(cfg.rent_tolerance_pct, 25)
        self.assertEqual(cfg.max_suggestions, 2)
        self.assertEqual(cfg.area_floor_for("family"), 0.85)

    def test_sheets_numeric_formatting_is_tolerated(self):
        """A 設定 cell typed as a number comes back as "3.0"."""
        cfg = scoring_config.from_sheet({"最大紹介件数": "3.0"}.get)
        self.assertEqual(cfg.max_suggestions, 3)

    def test_an_unreadable_value_keeps_the_default(self):
        cfg = scoring_config.from_sheet({"賃料許容範囲_パーセント": "２０％"}.get)
        self.assertEqual(cfg.rent_tolerance_pct, 20)

    def test_an_out_of_range_value_keeps_the_default(self):
        """A typo must not quietly switch the rent filter off."""
        cfg = scoring_config.from_sheet({"賃料許容範囲_パーセント": "2000"}.get)
        self.assertEqual(cfg.rent_tolerance_pct, 20)
        cfg = scoring_config.from_sheet({"最大紹介件数": "-1"}.get)
        self.assertEqual(cfg.max_suggestions, 3)

    def test_an_unreadable_sheet_keeps_every_default(self):
        def boom(key):
            raise RuntimeError("Sheets is down")
        cfg = scoring_config.from_sheet(boom)
        self.assertEqual(cfg, ScoringConfig())

    def test_the_unmatched_action_defaults_to_holding(self):
        self.assertTrue(scoring_config.from_sheet(lambda k: "").holds_when_unmatched)

    def test_the_unmatched_action_can_be_switched_to_neutral_wording(self):
        cfg = scoring_config.from_sheet({"物件未特定時の動作": "中立文面"}.get)
        self.assertFalse(cfg.holds_when_unmatched)

    def test_an_unrecognised_action_holds_rather_than_sending(self):
        cfg = scoring_config.from_sheet({"物件未特定時の動作": "てきとう"}.get)
        self.assertTrue(cfg.holds_when_unmatched)


if __name__ == "__main__":
    unittest.main()
