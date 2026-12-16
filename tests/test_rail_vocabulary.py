"""選定も文面も、物件ページの「交通」欄を同じ語彙で読む。

客先指示 2026-12-15:
  ・「交通」テキスト欄を優先して参照
  ・「交通」欄が未入力の場合のみ「沿線」設定を参照
  ・駅名・沿線名の表記揺れにも対応
  ・ただし本来異なる路線が同一路線として判定されることは避ける
  ・複数の駅・沿線が登録されている場合はすべて選定対象とする
  ・徒歩分数による加点や順位も「交通」欄の実際の徒歩分数を参照する
  ・スコアリングの配点やその他の選定条件は従来どおり
"""
import unittest

from src.core import rail
from src.core.models import Property, parse_access
from src.matching.property_scorer import PropertyScorer


def _prop(wp_id, *, access="", stations=None, train_lines=None,
          station="", line="", walk=99999, rent=70000, layout="1K",
          city="豊田市", vacant=True, area_sqm=30.0, name=None):
    return Property(
        wp_id=wp_id, name=name or f"物件{wp_id}",
        url=f"https://rentmagazine.jp/estate/{wp_id}",
        rent=rent, management_fee=5000, layout=layout,
        nearest_station=station, train_line=line, city=city,
        walk_minutes=walk, category=[], equipment=[], is_vacant=vacant,
        is_commission_free=False, area_sqm=area_sqm, building_type="マンション",
        access=access, stations=list(stations or []),
        train_lines=list(train_lines or []))


class TestLineNameSpellings(unittest.TestCase):
    """表記揺れは吸収する。"""

    def test_the_same_line_written_two_ways_is_one_line(self):
        for page, taxonomy in [
            ("東山線", "名古屋市東山線"),
            ("東海道線", "東海道本線"),
            ("名城線", "名古屋市名城線"),
            ("愛知環状線", "愛知環状鉄道"),
            ("桜通線", "名古屋市桜通線"),
            ("三河線", "名鉄三河線"),
            ("鶴舞線", "名古屋市鶴舞線"),
            ("名鉄本線", "名鉄名古屋本線"),
            ("豊田線", "名鉄豊田線"),
            ("ＪＲ武豊線", "武豊線"),
        ]:
            with self.subTest(page=page):
                self.assertEqual(rail.canonical_line(page),
                                 rail.canonical_line(taxonomy))

    def test_a_route_written_after_another_on_one_line_still_resolves(self):
        # 「東山線「池下」徒歩9分東山線「今池」徒歩13分」 — the second route's
        # prefix carries the first route's tail.
        self.assertEqual(rail.canonical_line("徒歩9分東山線"),
                         rail.canonical_line("東山線"))

    def test_the_mail_keeps_the_pages_own_wording(self):
        self.assertEqual(rail.display_line("愛知環状線"), "愛知環状線")
        self.assertEqual(rail.display_line("徒歩9分東山線"), "東山線")


class TestDifferentLinesStayDifferent(unittest.TestCase):
    """異なる路線は区別する。接頭辞と語尾を機械的に削ると潰れてしまう。"""

    def test_meitetsu_and_kintetsu_nagoya_are_not_the_same_line(self):
        # 名鉄名古屋本線 と 近鉄名古屋線。どちらも「名古屋」に潰してはならない。
        self.assertNotEqual(rail.canonical_line("名鉄名古屋本線"),
                            rail.canonical_line("名古屋線"))

    def test_nagoya_line_is_the_kintetsu_one(self):
        self.assertEqual(rail.canonical_line("名古屋線"), "近鉄名古屋線")
        self.assertEqual(rail.canonical_line("名鉄本線"), "名鉄名古屋本線")

    def test_tokaido_main_line_is_not_the_shinkansen(self):
        self.assertNotEqual(rail.canonical_line("東海道線"),
                            rail.canonical_line("東海道新幹線"))

    def test_an_unlisted_name_matches_only_itself(self):
        self.assertEqual(rail.canonical_line("名鉄線"), "名鉄線")
        self.assertNotEqual(rail.canonical_line("名鉄線"),
                            rail.canonical_line("名鉄三河線"))

    def test_prose_is_not_a_line_name(self):
        self.assertEqual(rail.canonical_line("徒歩5分"), "")
        self.assertEqual(rail.canonical_line(""), "")


class TestReadingTheAccessText(unittest.TestCase):
    def test_every_route_is_read_not_just_the_first(self):
        routes = rail.parse_routes(
            "愛知環状線「新豊田」徒歩5分\r\n豊田線「豊田市」徒歩7分\r\n"
            "三河線「豊田市」徒歩7分")
        self.assertEqual([r.station for r in routes],
                         ["新豊田", "豊田市", "豊田市"])
        self.assertEqual([r.walk for r in routes], [5, 7, 7])

    def test_a_walk_time_is_not_borrowed_from_the_next_route(self):
        routes = rail.parse_routes("東山線「池下」東山線「今池」徒歩13分")
        self.assertIsNone(routes[0].walk)
        self.assertEqual(routes[1].walk, 13)

    def test_a_bus_stop_is_not_a_station(self):
        # 「[ バス ]「名鉄バス　和泉中」停徒歩3分」 would otherwise have a mail
        # announce a bus stop as 「名鉄バス　和泉中」駅.
        self.assertEqual(rail.parse_routes("[ バス ]「名鉄バス　和泉中」停徒歩3分"),
                         [])
        self.assertEqual(parse_access("[ バス ]「名鉄バス　和泉中」停徒歩3分"),
                         ("", "", None))

    def test_a_bus_route_does_not_hide_the_rail_route_after_it(self):
        routes = rail.parse_routes(
            "[ バス ]「名鉄バス 福祉体育館」停 徒歩4分\r\n三河線「土橋」徒歩4分")
        self.assertEqual([r.station for r in routes], ["土橋"])

    def test_a_trailing_station_suffix_is_dropped(self):
        self.assertEqual(rail.parse_routes("桜通線「妙音通駅 」徒歩3分")[0].station,
                         "妙音通")
        self.assertEqual(rail.canonical_station("妙音通駅"), "妙音通")



class TestRoutesChainedOnOneLine(unittest.TestCase):
    """一行に経路を連ねた書き方で、二つ目以降が路線名を失わないこと。"""

    def test_the_second_route_keeps_its_own_line_name(self):
        routes = rail.parse_routes("中央線「大曽根」徒歩5分 名城線「大曽根」徒歩9分")
        self.assertEqual([r.canonical for r in routes],
                         ["中央本線", "名古屋市名城線"])
        self.assertEqual([r.walk for r in routes], [5, 9])

    def test_every_route_on_a_three_route_line_keeps_its_line_name(self):
        routes = rail.parse_routes(
            "桜通線「吹上」徒歩1分 桜通線「今池」徒歩13分 東山線「池下」徒歩20分")
        self.assertEqual([r.canonical for r in routes],
                         ["名古屋市桜通線", "名古屋市桜通線", "名古屋市東山線"])
        self.assertEqual([r.walk for r in routes], [1, 13, 20])

    def test_a_chained_route_is_counted_as_its_own_line(self):
        prop = _prop(1, access="名鉄本線「知立」徒歩11分 三河線「知立」徒歩11分")
        self.assertEqual(prop.match_lines,
                         frozenset({"名鉄名古屋本線", "名鉄三河線"}))

    def test_the_previous_route_does_not_pollute_an_unknown_line_name(self):
        # 対応表に無い表記は自分自身を正準名とする。前の経路の「徒歩10分」が
        # 残ったままだと「徒歩10分名鉄線」という綴りの路線が生まれてしまう。
        routes = rail.parse_routes(
            "東海道線「岡崎」徒歩10分 名鉄線「桜井」徒歩56分")
        self.assertEqual(routes[1].canonical, "名鉄線")
        self.assertEqual(routes[1].line, "名鉄線")


class TestBusLegsBetweenStations(unittest.TestCase):
    def test_a_bracket_after_a_bus_leg_is_a_bus_stop(self):
        # 「停」が付いていなくても、直前が「バス17分」なら降り先のバス停である。
        routes = rail.parse_routes("東山線「藤が丘」バス17分 「晴丘」徒歩9分")
        self.assertEqual([r.station for r in routes], ["藤が丘"])

    def test_a_rail_route_after_a_bus_leg_still_counts(self):
        routes = rail.parse_routes(
            "東山線「藤が丘」バス17分\r\n「晴丘」停 徒歩9分 瀬戸線「三郷」徒歩30分")
        self.assertEqual([r.station for r in routes], ["藤が丘", "三郷"])
        self.assertEqual(routes[1].canonical, "名鉄瀬戸線")
        self.assertEqual(routes[1].walk, 30)

    def test_the_station_a_bus_leaves_from_is_still_a_station(self):
        # 「東山線「藤が丘」バス17分」の藤が丘は実在の鉄道駅である。徒歩分数は
        # 書かれていないので加点の対象にはしない。
        routes = rail.parse_routes("東山線「藤が丘」バス17分")
        self.assertEqual(routes[0].station, "藤が丘")
        self.assertIsNone(routes[0].walk)

class TestWhichSourceTheSelectionReads(unittest.TestCase):
    def test_the_access_text_wins_over_the_taxonomy(self):
        p = _prop(1, access="愛知環状線「新豊田」徒歩5分",
                  stations=["堀田", "新豊田"], train_lines=["名鉄名古屋本線"])
        self.assertEqual(p.match_stations, frozenset({"新豊田"}))
        self.assertEqual(p.match_lines, frozenset({"愛知環状鉄道"}))

    def test_all_stations_in_the_text_count_not_only_the_first(self):
        p = _prop(1, access="三河線「豊田市」徒歩4分\r\n愛知環状線「新豊田」徒歩7分")
        self.assertEqual(p.match_stations, frozenset({"豊田市", "新豊田"}))
        self.assertEqual(p.match_lines,
                         frozenset({"名鉄三河線", "愛知環状鉄道"}))

    def test_the_taxonomy_is_read_only_when_there_is_no_access_text(self):
        p = _prop(1, access="", stations=["新豊田"], train_lines=["愛知環状鉄道"])
        self.assertEqual(p.match_stations, frozenset({"新豊田"}))
        self.assertEqual(p.match_lines, frozenset({"愛知環状鉄道"}))

    def test_an_old_snapshot_without_the_lists_still_matches(self):
        p = _prop(1, station="新豊田", line="愛知環状鉄道")
        self.assertEqual(p.match_stations, frozenset({"新豊田"}))
        self.assertEqual(p.match_lines, frozenset({"愛知環状鉄道"}))


class TestWhichWalkTimeIsScored(unittest.TestCase):
    def test_the_walk_time_comes_from_the_access_text(self):
        # walktime held 5/10/15/20 bands that matched the page on only 331 of
        # 2,064 listings; the page here says 18.
        p = _prop(1, access="名鉄本線「新安城」徒歩18分", walk=20)
        self.assertEqual(p.match_walk, 18)

    def test_the_nearest_station_sets_the_walk_time(self):
        p = _prop(1, access="三河線「豊田市」徒歩4分\r\n三河線「上挙母」徒歩22分",
                  walk=5)
        self.assertEqual(p.match_walk, 4)

    def test_no_walk_time_in_the_text_does_not_fall_back_to_the_band(self):
        p = _prop(1, access="名鉄本線「知立」", walk=5)
        self.assertEqual(p.match_walk, rail.NO_WALK)

    def test_without_an_access_text_the_taxonomy_value_is_used(self):
        p = _prop(1, access="", stations=["知立"], walk=9)
        self.assertEqual(p.match_walk, 9)


class TestTheSelectionItself(unittest.TestCase):
    """配点は変えていない。読む先だけが変わった。"""

    def test_a_station_the_taxonomy_omits_now_matches(self):
        # 186 listings name a station in their 交通 text that the taxonomy
        # never recorded, so a genuine same-station match was invisible.
        # The rival matches the rent exactly, so it wins every tiebreak and is
        # what the taxonomy-only reading offered. Only the same-station tier,
        # which that reading could not see, puts the right room first.
        inquiry = _prop(99, access="東海道線「野田新町」徒歩15分", rent=70000)
        same_station = _prop(1, access="東海道線「野田新町」徒歩9分", rent=78000,
                             stations=[], train_lines=["名鉄名古屋本線"])
        rival = _prop(2, access="三河線「重原」徒歩12分", rent=70000)
        picked = PropertyScorer([inquiry, same_station, rival]).find_alternatives(
            inquiry, top_n=1)
        self.assertEqual([p.wp_id for p in picked], [1])

    def test_a_stray_taxonomy_station_no_longer_matches(self):
        inquiry = _prop(99, access="名鉄名古屋本線「堀田」徒歩5分",
                        city="名古屋市")
        # Its 交通 text puts it in 豊田市; only the stray term says 堀田.
        stray = _prop(1, access="愛知環状線「新豊田」徒歩5分",
                      stations=["堀田", "新豊田"], city="名古屋市")
        self.assertNotIn(
            "堀田", stray.match_stations,
            "沿線設定にしかない駅で同一駅と判定されてはならない")
        scorer = PropertyScorer([inquiry, stray])
        self.assertEqual(scorer.find_alternatives(inquiry, top_n=1)[0].wp_id, 1)
        # It is still offered on the area tier — just not as the same station.

    def test_different_nagoya_lines_do_not_score_as_the_same_line(self):
        inquiry = _prop(99, access="名鉄本線「東岡崎」徒歩5分", city="岡崎市")
        kintetsu = _prop(1, access="名古屋線「弥富」徒歩5分", city="岡崎市")
        self.assertFalse(inquiry.match_lines & kintetsu.match_lines)

    def test_the_same_line_written_differently_still_scores(self):
        inquiry = _prop(99, access="東海道線「岡崎」徒歩10分", city="岡崎市")
        page_other_spelling = _prop(1, access="東海道本線「西岡崎」徒歩10分",
                                    city="岡崎市")
        self.assertTrue(
            inquiry.match_lines & page_other_spelling.match_lines,
            "「東海道線」と「東海道本線」で同一沿線の加点が落ちてはならない")


if __name__ == "__main__":
    unittest.main()
