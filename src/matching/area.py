"""
Geographic proximity between the area values used in the property data.

The client's rule (spec §9-1) is that candidates are drawn from around the
inquiry property's municipality first. Scoring alone could not enforce that — a
distant listing could out-score a nearby one on rent and layout, which is how an
岡崎市 inquiry came back with 名古屋市 recommendations roughly 35 km away.

Values here are the `area` taxonomy strings exactly as WordPress returns them.
"""
from __future__ import annotations

import re

# Nagoya is split into sub-areas in the taxonomy; they are one city in practice.
NAGOYA = {
    "名古屋市 中心エリア", "名古屋市 東エリア", "名古屋市 西エリア",
    "名古屋市 南エリア", "名古屋市 北エリア",
}

# Catch-all bucket — location unknown, so it can be neither preferred nor ruled out.
UNKNOWN = "愛知 その他エリア"

# 生活圏 groupings: areas a customer would realistically consider together.
_REGIONS: dict[str, set[str]] = {
    "名古屋": NAGOYA | {"尾張旭市", "岩倉市", "日進市", "長久手市", "春日井市",
                        "清須市", "北名古屋市"},
    "西三河": {"岡崎市", "安城市", "刈谷市", "知立市", "豊田市", "西尾市",
               "碧南市", "高浜市", "みよし市", "幸田町", "豊明市"},
    "知多": {"半田市", "大府市", "東海市", "知多市", "東浦町", "武豊町"},
}

# Directly bordering municipalities.
_ADJACENT: dict[str, set[str]] = {
    "岡崎市": {"安城市", "豊田市", "西尾市", "幸田町"},
    "安城市": {"岡崎市", "刈谷市", "知立市", "西尾市", "碧南市", "高浜市", "豊田市"},
    "刈谷市": {"安城市", "知立市", "高浜市", "豊明市", "大府市", "東浦町"},
    "知立市": {"刈谷市", "安城市", "豊田市", "豊明市"},
    "豊田市": {"岡崎市", "安城市", "知立市", "みよし市", "日進市"},
    "西尾市": {"岡崎市", "安城市", "碧南市", "幸田町"},
    "碧南市": {"安城市", "西尾市", "高浜市"},
    "高浜市": {"刈谷市", "安城市", "碧南市"},
    "豊明市": {"刈谷市", "知立市", "大府市"} | NAGOYA,
    "尾張旭市": NAGOYA | {"春日井市"},
    "岩倉市": NAGOYA,
    "半田市": {"東浦町", "武豊町"},
}

SAME, ADJACENT, SAME_REGION, FAR = 0, 1, 2, 3

_CITY_RE = re.compile(r"([^\s　0-9]+?[市区町村])")


def city_from_address(address: str) -> str:
    """`愛知県安城市東新町` -> `安城市`. Used for portal mail with no WP match."""
    if not address:
        return ""
    trimmed = re.sub(r"^\s*[^\s]*?[都道府県]", "", address)
    m = _CITY_RE.search(trimmed)
    return m.group(1) if m else ""


def _region_of(area: str) -> str:
    for name, members in _REGIONS.items():
        if area in members:
            return name
    return ""


def normalise(area: str) -> str:
    """Map a bare city name onto the taxonomy value where they differ."""
    area = (area or "").strip()
    if not area:
        return ""
    if area in NAGOYA or area == UNKNOWN:
        return area
    if area.startswith("名古屋市"):
        return "名古屋市 中心エリア"     # sub-area unknown; any Nagoya value works
    return area


def is_municipality(value: str) -> bool:
    """Is this an actual 市区町村, rather than a bucket or a blank?

    「愛知 その他エリア」 names three cities at once and 「名古屋市 東エリア」 is a
    district of one, so neither can be compared with an address-derived city.
    Used to decide whether the portal's own 所在地 should be consulted.
    """
    value = (value or "").strip()
    if not value or value == UNKNOWN:
        return False
    if value in NAGOYA:
        return True            # a real city, written as one of its districts
    return bool(_CITY_RE.fullmatch(value))


def resolve_city(address: str, area_term: str) -> str:
    """The municipality of a listing, by the client's order of preference.

    The `area` taxonomy is not a list of municipalities: 「愛知 その他エリア」 is
    a catch-all holding 知立市, 豊田市 and 豊明市 at once — 20 km apart — so
    reading it as a city made those listings each other's neighbours. The
    address decides where it exists, and for vacant listings it nearly always
    does: 217 of the 228 vacant now, and across the 184 listings that record
    both it has never disagreed with the taxonomy.

    The catch-all is returned unchanged when nothing better is available. It
    still places the listing in a 生活圏, and `distance_tier` refuses to call it
    the same municipality as anything, including another catch-all listing.
    """
    from_address = city_from_address(address)
    if from_address:
        return from_address
    return (area_term or "").strip()


def distance_tier(reference: str, candidate: str) -> int:
    """How far `candidate` is from `reference` — SAME < ADJACENT < SAME_REGION < FAR."""
    a, b = normalise(reference), normalise(candidate)
    if not a or not b:
        return SAME_REGION           # unknown: neither preferred nor excluded
    # Tested before equality. Two listings known only as 「愛知 その他エリア」 are
    # not in the same municipality — they are both of unknown municipality.
    # Equality first made every catch-all pair SAME, so a 知立市 inquiry counted
    # 豊田市 as same-city and could rank it above a true same-city match.
    if UNKNOWN in (a, b):
        return SAME_REGION
    if a == b:
        return SAME
    if a in NAGOYA and b in NAGOYA:
        return ADJACENT              # different districts of the same city
    if b in _ADJACENT.get(a, set()) or a in _ADJACENT.get(b, set()):
        return ADJACENT
    region_a, region_b = _region_of(a), _region_of(b)
    if region_a and region_a == region_b:
        return SAME_REGION
    return FAR
