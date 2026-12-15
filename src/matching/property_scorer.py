"""
Pick the alternative rooms to offer when the enquired one is unavailable.

Scoring follows the client's specification (agreed 2026-11-27). Two things in it
matter more than the individual weights:

* The category and equipment tiers are *capped*. Uncapped, a listing carries
  29.6 categories on average at 15 points each, so the median candidate scored
  475 and nothing else could move the ranking — a same-station room and one
  35 km away came out within a few points of each other. Capped at 20 and 20,
  the station's 100 points decides the order, which is what a customer cares
  about. Verified against live data: scores now spread 60-300, median near 165.
* Candidates must pass hard conditions before scoring, and the search widens by
  area only as far as the same 生活圏 — never to all areas, as it used to.
  Scoring alone let a distant listing win on rent and layout, which is how an
  岡崎市 enquiry came back with 名古屋市 suggestions.
"""
from __future__ import annotations
import logging

import pandas as pd

from src.core.models import Property
from src.matching import area
from src.matching.scoring_config import ScoringConfig

logger = logging.getLogger(__name__)

# Property-type category keywords
_SINGLE_KEYWORDS = {"単身", "1K", "1R", "1DK", "ワンルーム"}
_FAMILY_KEYWORDS = {"ファミリー", "2LDK", "3LDK", "4LDK", "戸建て"}
_DESIGNER_KEYWORDS = {"デザイナーズ", "リノベーション", "ガレージ", "秘密基地"}

# Layouts a single person would consider, and the ordering used to require that
# a family candidate be no smaller than a 2DK.
_SINGLE_LAYOUTS = {"1R", "1K", "1DK", "1LDK", "2DK", "2LDK"}
_LAYOUT_RANK = {"1R": 1, "1K": 2, "1DK": 3, "1LDK": 4, "2K": 5, "2DK": 6,
                "2LDK": 7, "3DK": 8, "3LDK": 9, "4DK": 10, "4LDK": 11,
                # 「それ以上」 is the site's value for anything above a 4LDK, so it
                # ranks above one. Left unranked it scored 0 and a family
                # enquiry rejected it for being too small — exactly backwards.
                # None is vacant today; 13 listings carry it.
                "それ以上": 12}
_FAMILY_MIN_RANK = _LAYOUT_RANK["2DK"]

# pandas infers columns from the rows, so an empty property list would produce a
# frame with no columns at all and every lookup below would raise KeyError.
_DF_COLUMNS = [
    "idx", "wp_id", "name", "url", "rent", "management_fee", "layout",
    "nearest_station", "train_line", "stations", "train_lines",
    "city", "municipality", "walk_minutes", "category_str", "category_set",
    "equipment_set", "designer_traits", "is_vacant", "is_commission_free",
    "area_sqm", "building_type", "ptype",
]


def _property_type(p: Property) -> str:
    cats = " ".join(p.category) + " " + p.layout
    if any(k in cats for k in _DESIGNER_KEYWORDS):
        return "designer"
    if any(k in cats for k in _FAMILY_KEYWORDS):
        return "family"
    return "single"


def _designer_traits(p: Property) -> frozenset:
    """Which of the distinctive categories this listing actually carries.

    Used for the designer bonus and its tiebreak, so it counts the keywords
    themselves rather than every category string that happens to contain one.
    """
    joined = " ".join(p.category)
    return frozenset(k for k in _DESIGNER_KEYWORDS if k in joined)


# Client-specified order for equal scores. True = ascending.
_SORT_KEYS: dict[str, list[tuple[str, bool]]] = {
    "single": [("score", False), ("rent_diff", True), ("layout_match", False),
               ("walk_minutes", True), ("area_diff", True), ("wp_id", True)],
    "family": [("score", False), ("rent_diff", True), ("layout_match", False),
               ("area_diff", True), ("walk_minutes", True), ("wp_id", True)],
    "designer": [("score", False), ("designer_hits", False), ("rent_diff", True),
                 ("layout_match", False), ("area_diff", True), ("wp_id", True)],
}


class PropertyScorer:
    """Scores vacant alternatives against an enquiry property."""

    def __init__(self, properties: list[Property],
                 config: ScoringConfig | None = None):
        self._all = properties
        self._df = self._build_df(properties)
        self._config = config or ScoringConfig()

    def reload(self, properties: list[Property]) -> None:
        """Swap in a fresh listing set after WordPress is re-read.

        The scorer holds its own DataFrame built at construction, so refreshing
        the client's listings alone would leave alternative suggestions drawn
        from the startup snapshot — offering rooms let weeks ago.
        """
        self._all = properties
        self._df = self._build_df(properties)

    def set_config(self, config: ScoringConfig) -> None:
        """Adopt thresholds just read from the 設定 sheet."""
        self._config = config

    @property
    def config(self) -> ScoringConfig:
        return self._config

    def _build_df(self, properties: list[Property]) -> pd.DataFrame:
        rows = [{
            "idx": i,
            "wp_id": p.wp_id,
            "name": p.name,
            "url": p.url,
            "rent": p.rent,
            "management_fee": p.management_fee,
            "layout": p.layout,
            "nearest_station": p.nearest_station,
            "train_line": p.train_line,
            # A listing sits on every line and station it is tagged with, so
            # the single-valued fields above would miss a genuine match on the
            # second of them. Both come from the 「交通」 text where the listing
            # has one, and from the taxonomy only where it has none: the
            # taxonomy omits a station the text names on 186 listings and adds
            # one the text does not on 69 (client, 2026-12-15).
            "stations": p.match_stations,
            "train_lines": p.match_lines,
            "city": p.city,
            # Proximity uses this, not `city`: the taxonomy's 「愛知 その他エリア」
            # is a catch-all spanning 知立市, 豊田市 and 豊明市.
            "municipality": p.municipality,
            # The 「交通」 text's own figure, not the taxonomy's 5/10/15/20
            # banding, which matched it on only 331 of 2,064 listings.
            "walk_minutes": p.match_walk,
            "category_str": " ".join(p.category),
            # Held as sets so each cap limits *distinct* matches; the substring
            # scan this replaces could score one category more than once.
            "category_set": frozenset(p.category),
            "equipment_set": frozenset(p.equipment),
            "designer_traits": _designer_traits(p),
            "is_vacant": p.is_vacant,
            "is_commission_free": p.is_commission_free,
            "area_sqm": p.area_sqm,
            "building_type": p.building_type,
            "ptype": _property_type(p),
        } for i, p in enumerate(properties)]
        if not rows:
            return pd.DataFrame(columns=_DF_COLUMNS)
        return pd.DataFrame(rows)

    # ── selection ───────────────────────────────────────────────────────────

    def find_alternatives(self, inquiry_property: Property,
                          top_n: int | None = None,
                          exclude_ids: set | None = None) -> list[Property]:
        """Rooms to offer instead, best first.

        `exclude_ids` carries the listings already sent to this customer earlier
        in the sequence. The client's instruction is to drop them and offer
        fewer suggestions rather than repeat one.
        """
        cfg = self._config
        limit = cfg.max_suggestions if top_n is None else top_n
        if limit <= 0:
            return []
        if self._df.empty:
            logger.warning("No property data loaded — cannot suggest alternatives")
            return []

        df = self._eligible(inquiry_property, exclude_ids or set())
        if df.empty:
            logger.info("No candidate passed the required conditions for %s",
                        inquiry_property.building_name
                        or inquiry_property.name or "(no name)")
            return []

        ptype = _property_type(inquiry_property)
        df = self._score(df, inquiry_property, ptype)

        floor = cfg.floor_for(ptype)
        reference = inquiry_property.municipality
        pool = self._narrow_by_area(df, reference, floor, limit, ptype)
        if pool.empty:
            return []

        keys = _SORT_KEYS[ptype]
        ordered = pool.sort_values(by=[c for c, _ in keys],
                                   ascending=[asc for _, asc in keys],
                                   kind="mergesort")
        top = ordered.head(min(limit, len(ordered)))
        logger.info("%s enquiry near %s: %d candidate(s) at or above %d points "
                    "→ offering %d (scores %s)",
                    ptype, reference or "an unknown area", len(pool), floor,
                    len(top), [int(v) for v in top["score"]])
        return [self._all[int(row["idx"])] for _, row in top.iterrows()]

    def _eligible(self, inq: Property, exclude_ids: set) -> pd.DataFrame:
        """The client's 必須条件 — applied before scoring, not as a penalty."""
        cfg = self._config
        df = self._df
        keep = (df["is_vacant"] == True) & (df["rent"] > 0)
        keep &= df["wp_id"] != inq.wp_id
        if exclude_ids:
            keep &= ~df["wp_id"].isin(list(exclude_ids))

        if inq.rent > 0:
            tol = cfg.rent_tolerance_pct / 100.0
            keep &= df["rent"].between(inq.rent * (1 - tol), inq.rent * (1 + tol))

        ptype = _property_type(inq)
        if ptype == "single":
            keep &= df["layout"].isin(_SINGLE_LAYOUTS)
        elif ptype == "family":
            keep &= df["layout"].map(
                lambda v: _LAYOUT_RANK.get(v, 0) >= _FAMILY_MIN_RANK)

        floor_pct = cfg.area_floor_for(ptype)
        if floor_pct and inq.area_sqm:
            keep &= df["area_sqm"] >= inq.area_sqm * floor_pct

        return df[keep].copy()

    def _score(self, df: pd.DataFrame, inq: Property, ptype: str) -> pd.DataFrame:
        # ── 基本スコア ──────────────────────────────────────────────────────
        df["score"] = 0

        # An unknown station must not count as a match. Comparing the scalar
        # fields made "" == "" true for every candidate, which handed out this
        # tier unconditionally and suppressed the 沿線 tier underneath it.
        # Read the same way as the candidates, or the two sides would compare
        # a 「交通」-text station against a taxonomy one and agree on neither.
        want_stations = inq.match_stations
        want_lines = inq.match_lines
        same_station = df["stations"].apply(lambda s: bool(s & want_stations))
        same_line = df["train_lines"].apply(lambda s: bool(s & want_lines))
        df.loc[same_station, "score"] += 100
        df.loc[same_line & ~same_station, "score"] += 60

        reference = inq.municipality
        tiers = df["municipality"].apply(lambda c: area.distance_tier(reference, c))
        same_city = tiers == area.SAME
        df.loc[same_city, "score"] += 40
        df.loc[tiers == area.ADJACENT, "score"] += 20

        rent_diff = (df["rent"] - inq.rent).abs()
        df.loc[rent_diff <= 10000, "score"] += 30
        df.loc[(rent_diff > 10000) & (rent_diff <= 20000), "score"] += 15

        same_layout = (df["layout"] == inq.layout) & (df["layout"] != "")
        df.loc[same_layout, "score"] += 30

        # Capped at 20 and 20 — see the module docstring.
        want_cats = frozenset(inq.category)
        want_equip = frozenset(inq.equipment)
        df["score"] += df["category_set"].apply(
            lambda s: min(len(s & want_cats) * 5, 20))
        df["score"] += df["equipment_set"].apply(
            lambda s: min(len(s & want_equip) * 2, 20))

        # ── 物件タイプ別の追加スコア ─────────────────────────────────────────
        df["designer_hits"] = 0
        if ptype == "single":
            df.loc[same_station, "score"] += 30
            df.loc[same_line & ~same_station, "score"] += 20
            # 99999 is the "no walk time recorded" sentinel, so this stays a
            # real 10-minute test rather than a free bonus for missing data.
            df.loc[df["walk_minutes"] <= 10, "score"] += 10
        elif ptype == "family":
            df.loc[same_city, "score"] += 20
            if inq.area_sqm:
                df.loc[df["area_sqm"] >= inq.area_sqm * 0.9, "score"] += 10
        elif ptype == "designer":
            want_traits = _designer_traits(inq)
            df["designer_hits"] = df["designer_traits"].apply(
                lambda s: len(s & want_traits))
            df["score"] += (df["designer_hits"] * 20).clip(upper=40)

        # ── tiebreak keys ──────────────────────────────────────────────────
        df["rent_diff"] = rent_diff
        df["layout_match"] = same_layout
        df["area_diff"] = (df["area_sqm"] - (inq.area_sqm or 0)).abs()
        df["_tier"] = tiers
        return df

    def _narrow_by_area(self, df: pd.DataFrame, reference: str, floor: int,
                        limit: int, ptype: str) -> pd.DataFrame:
        """Widen outwards only until enough candidates clear the score floor.

        The client's rule is that the count deciding whether to widen is the
        number passing the required conditions *and* the floor, and that the
        search stops at the same 生活圏 — it is never widened to all areas, as
        it used to be. Offering nothing beats offering a room an hour away.
        """
        qualifying = df[df["score"] >= floor]
        if not reference:
            # Nothing to measure from; the floor still applies.
            logger.info("No municipality known for the enquiry — the area guard "
                        "cannot narrow; %d candidate(s) clear %d points",
                        len(qualifying), floor)
            return qualifying

        for tier, label in ((area.SAME, "the same municipality"),
                            (area.ADJACENT, "adjacent municipalities"),
                            (area.SAME_REGION, "the same 生活圏")):
            pool = qualifying[qualifying["_tier"] <= tier]
            if len(pool) >= limit:
                logger.info("Area guard: %d candidate(s) within %s of %s",
                            len(pool), label, reference)
                return pool

        widest = qualifying[qualifying["_tier"] <= area.SAME_REGION]
        logger.info("Area guard: only %d candidate(s) within the same 生活圏 of "
                    "%s clear the %s floor of %d — offering those and no more",
                    len(widest), reference, ptype, floor)
        return widest
