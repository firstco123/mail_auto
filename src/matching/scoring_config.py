"""Tunables for alternative-property selection, read from the 設定 sheet.

The client asked to be able to adjust these without a deploy, so every value
here has a default that matches the agreed specification and is overridden only
by a well-formed cell. A typo must not silently widen the search: an
unparseable or out-of-range value is logged and the default stands.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# 設定 sheet keys. Japanese because the operator reads and edits this sheet.
KEY_FLOOR = {
    "single": "スコア下限_単身型",
    "family": "スコア下限_ファミリー型",
    "designer": "スコア下限_デザイナーズ型",
}
KEY_AREA_FLOOR = {
    "single": "専有面積下限_単身型_パーセント",
    "family": "専有面積下限_ファミリー型_パーセント",
}
KEY_RENT_TOLERANCE = "賃料許容範囲_パーセント"
KEY_MAX_SUGGESTIONS = "最大紹介件数"
KEY_UNMATCHED_ACTION = "物件未特定時の動作"

# 要確認 as the default is the client's instruction and also the safer failure:
# sending neutral wording to someone whose room we could not identify is a
# judgement a person should make.
HOLD = "要確認"
NEUTRAL = "中立文面"


@dataclass(frozen=True)
class ScoringConfig:
    floors: dict[str, int] = field(
        default_factory=lambda: {"single": 100, "family": 100, "designer": 120})
    area_floor_pct: dict[str, int] = field(
        default_factory=lambda: {"single": 70, "family": 80})
    rent_tolerance_pct: int = 20
    max_suggestions: int = 3
    unmatched_action: str = HOLD

    def floor_for(self, ptype: str) -> int:
        return self.floors.get(ptype, 100)

    def area_floor_for(self, ptype: str) -> float:
        """As a multiplier; 0 means this type has no size requirement."""
        return self.area_floor_pct.get(ptype, 0) / 100.0

    @property
    def holds_when_unmatched(self) -> bool:
        return self.unmatched_action != NEUTRAL


def _as_int(raw: str, default: int, *, low: int, high: int, key: str) -> int:
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        value = int(float(text))
    except ValueError:
        logger.warning("設定「%s」の値「%s」を数値として読めません — 既定値 %s を使います",
                       key, text, default)
        return default
    if not low <= value <= high:
        logger.warning("設定「%s」の値 %s は許容範囲 %s〜%s の外です — 既定値 %s を使います",
                       key, value, low, high, default)
        return default
    return value


def from_sheet(read_value) -> ScoringConfig:
    """Build a config from a `read_config_value(key) -> str` callable.

    An unreadable 設定 sheet leaves `read_value` raising; the caller decides
    whether that is fatal, and the defaults here keep selection working.
    """
    def get(key: str) -> str:
        try:
            return read_value(key)
        except Exception:
            logger.exception("設定「%s」を読み取れませんでした", key)
            return ""

    base = ScoringConfig()
    floors = {t: _as_int(get(k), base.floors[t], low=0, high=1000, key=k)
              for t, k in KEY_FLOOR.items()}
    area_floor = {t: _as_int(get(k), base.area_floor_pct[t], low=0, high=100, key=k)
                  for t, k in KEY_AREA_FLOOR.items()}
    action = str(get(KEY_UNMATCHED_ACTION) or "").strip() or HOLD
    if action not in (HOLD, NEUTRAL):
        logger.warning("設定「%s」の値「%s」は「%s」「%s」のいずれかである必要があります "
                       "— 既定値「%s」を使います",
                       KEY_UNMATCHED_ACTION, action, HOLD, NEUTRAL, HOLD)
        action = HOLD
    return ScoringConfig(
        floors=floors,
        area_floor_pct=area_floor,
        # Below 1% nothing would ever qualify; above 100% the rent filter is off.
        rent_tolerance_pct=_as_int(get(KEY_RENT_TOLERANCE), base.rent_tolerance_pct,
                                   low=1, high=100, key=KEY_RENT_TOLERANCE),
        max_suggestions=_as_int(get(KEY_MAX_SUGGESTIONS), base.max_suggestions,
                                low=0, high=10, key=KEY_MAX_SUGGESTIONS),
        unmatched_action=action,
    )
