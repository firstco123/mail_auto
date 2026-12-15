from __future__ import annotations
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from . import rail

_JST = ZoneInfo("Asia/Tokyo")

# 「愛知環状線「新豊田」徒歩5分」 — the 交通 text the site itself displays, written
# by hand per listing. The 沿線 taxonomy is a separate field and the two disagree
# on 46 of 2,064 listings: one carried a 名鉄名古屋本線「堀田」 term, a station
# 40km from its own 豊田市 address, which is the station three mails then named
# (client, 2026-12-13). Where they disagree this text is the one the customer can
# check against the listing page, so it wins.
#
# Parsing, the line-name vocabulary and the bus-stop rule live in `rail`.
_NO_WALK = rail.NO_WALK


def parse_access(text: str) -> tuple[str, str, Optional[int]]:
    """(線名, 駅名, 徒歩分) from the first rail route in an 交通 text.

    The walk time is optional — a route written without one is still the right
    station — and a trailing 「駅」 is dropped so the station reads correctly
    wherever 「駅」 is added back around it. Bus stops are not routes: three
    listings open with 「[ バス ]「名鉄バス　和泉中」停徒歩3分」, and reading that
    as a station would have a mail name a bus stop as 「◯◯駅」.
    """
    routes = rail.parse_routes(text)
    if not routes:
        return "", "", None
    first = routes[0]
    return first.line, first.station, first.walk

# A first mail that is drafted and waiting for someone to press send. It used to
# read 自動送信可, which an operator scanning the panel reads as 「送信してよい」 —
# a statement about permission, not a request for action (client, 2026-12-09).
STATUS_AWAITING_SEND = "送信確認待ち"
# What the same state was called until 2026-12-09. Rows written before the rename
# keep it, and the panel must still place and colour them.
STATUS_AWAITING_SEND_LEGACY = "自動送信可"


def fmt_dt(dt: Optional[datetime]) -> str:
    """Format a timestamp for the spreadsheet, always in JST.

    Incoming mail carries the sender's own UTC offset — the WordPress form
    stamps -0400 — and strftime renders an aware datetime in *its* zone, which
    recorded receipts up to 16 hours early. Naive values are already
    server-local (the VPS runs Asia/Tokyo) and are left alone.
    """
    if dt is None:
        return ""
    if dt.tzinfo is not None:
        dt = dt.astimezone(_JST)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class Property:
    wp_id: int
    name: str
    url: str
    rent: int
    management_fee: int
    layout: str
    nearest_station: str
    train_line: str
    city: str
    walk_minutes: int
    category: list[str]
    equipment: list[str]
    is_vacant: bool
    is_commission_free: bool
    area_sqm: float
    building_type: str
    # Formal building/room name from the `buildname` taxonomy, e.g. オリーブ_201.
    # `name` is the site's marketing title (「都市の利便性」); portals such as
    # SUUMO identify a property by this formal name instead.
    building_name: str = ""
    # Attribute matching relies on these because portals and the site write
    # building names in different scripts. Coverage differs sharply:
    # space 99%, layout 100%, access 99%, room 74%, rent 74%, address 29%.
    room_number: str = ""      # acf.floor, e.g. 205（2階部分）-> 205
    address: str = ""          # acf.location (sparse)
    access: str = ""           # acf.access, carries 沿線「駅」徒歩N分
    # 宅建業法第34条の取引態様。安全に断定できない場合は空のままとし、
    # 誤った態様を表示するより記載しないことを選ぶ。
    deal_type: str = ""
    # The `train` taxonomy is three deep — 事業者 → 路線 → 駅 — and a listing
    # carries several terms from it. `nearest_station`/`train_line` keep the
    # first of each only because they are single-valued; a property on two
    # lines really does sit on both, so scoring reads these instead.
    stations: list[str] = field(default_factory=list)
    train_lines: list[str] = field(default_factory=list)
    # 表示条件「空室のお部屋のみ」 ticked while 項目非表示 is also ticked. The two
    # settings contradict each other, so the listing is withheld rather than
    # read either way, and an inquiry that lands on it is held for a human.
    vacancy_mismatch: bool = False

    @property
    def rent_total(self) -> int:
        return self.rent + self.management_fee

    @property
    def stated_access(self) -> tuple[str, str, Optional[int]]:
        """(線名, 駅名, 徒歩分) as the listing page states them.

        Everything a customer is told about the location must come from here,
        never from the taxonomy fields below: those are shaped for scoring, hold
        several lines and stations in no meaningful order, and taking the first
        of each is what named 堀田 for a 豊田市 room. The taxonomy is used only
        when the listing has no 交通 text at all — 9 of 2,064 — and the walk time
        is dropped rather than shown as its 99999 placeholder.
        """
        line, station, walk = parse_access(self.access)
        if station:
            return line, station, walk
        fallback_walk = (self.walk_minutes
                         if 0 < self.walk_minutes < _NO_WALK else None)
        return self.train_line, self.nearest_station, fallback_walk

    # ── 類似物件の選定が読む交通情報 ──────────────────────────────────────
    # 文面と同じく「交通」欄を優先する（客先指示 2026-12-15）。選定は複数の駅・
    # 沿線すべてを対象にするため集合で返し、「交通」欄が未入力のときに限って
    # タクソノミーを補助的に参照する。配点そのものは変えていない。

    @property
    def match_stations(self) -> frozenset[str]:
        """照合に使う駅の集合。"""
        routes = rail.parse_routes(self.access)
        if routes:
            return frozenset(r.station for r in routes if r.station)
        # `stations` is empty on a snapshot taken before the list was recorded,
        # and the scalar field is then all there is.
        source = self.stations or ([self.nearest_station]
                                   if self.nearest_station else [])
        return frozenset(rail.canonical_station(s) for s in source
                         if rail.canonical_station(s))

    @property
    def match_lines(self) -> frozenset[str]:
        """照合に使う路線の集合。表記揺れを吸収した正準名で持つ。

        対応表にない表記は落とす。別路線を同一と判定するくらいなら、その物件に
        ついて同一沿線の加点を見送るほうが安全である。
        """
        routes = rail.parse_routes(self.access)
        if routes:
            return frozenset(r.canonical for r in routes if r.canonical)
        legacy = self.train_lines or ([self.train_line]
                                      if self.train_line else [])
        return frozenset(name for name in
                         (rail.canonical_line(l) for l in legacy) if name)

    @property
    def match_walk(self) -> int:
        """照合に使う徒歩分数。最寄りの駅までの分数。

        タクソノミー側の `walktime` は実測値ではなく区分値で、「交通」欄の分数と
        一致したのは 2,064件中 331件しかない（5・10・15・20 に偏る）。だから
        「交通」欄に経路が書かれていれば、そこに分数が無くても区分値には戻らず、
        徒歩加点と同点時の並びから外れる番兵を返す。
        """
        routes = rail.parse_routes(self.access)
        if not routes:
            return self.walk_minutes
        walks = [r.walk for r in routes if r.walk is not None]
        return min(walks) if walks else _NO_WALK

    @property
    def municipality(self) -> str:
        """市区町村 for proximity, from the address first and the area term second.

        `city` holds the `area` taxonomy value, which is what the site displays
        and what the duplicate-building guard compares, so it stays as it is.
        Proximity needs something finer: the taxonomy's 「愛知 その他エリア」 is a
        catch-all covering three separate cities.
        """
        from src.matching import area       # local: area must not import models
        return area.resolve_city(self.address, self.city)


@dataclass
class NGHit:
    word: str
    category: str
    # 強制停止: the word alone holds the mail. 文脈判定: the word is recorded but
    # only holds the mail if the AI also judges the context a problem — 審査 or
    # 折り返し appear in perfectly ordinary enquiries, and blocking on the word
    # alone stopped those. Defaults to 強制停止 so an unmarked word is as strict
    # as before the column existed.
    mode: str = "強制停止"


@dataclass
class CheckResult:
    is_clean: bool
    ng_hits: list[NGHit]
    discriminatory: bool
    discriminatory_reason: str
    # A cost question on its own is routine, but the same words wrapped in
    # anger or dissatisfaction need a person. Judged by context, not keywords.
    complaint: bool = False
    complaint_reason: str = ""
    # True when the AI judgement could not be made at all (API
    # unreachable, no credit). Distinct from "a problem was found".
    check_failed: bool = False

    @property
    def requires_review(self) -> bool:
        return not self.is_clean


@dataclass
class Inquiry:
    id: str
    received_at: datetime
    customer_name: str
    customer_email: str
    inquiry_property_name: str
    inquiry_property_url: str
    raw_body: str
    message_id: str = ""
    in_reply_to: str = ""
    status: str = "未対応"
    is_vacant: Optional[bool] = None
    matched_property: Optional[Property] = None
    alt_properties: list[Property] = field(default_factory=list)
    ai_draft: str = ""
    ai_draft_checked: bool = False
    auto_send_eligible: bool = False
    ng_hits: list[NGHit] = field(default_factory=list)
    ng_category: str = ""
    discriminatory_flag: bool = False
    discriminatory_reason: str = ""
    # Not 追客中: follow-up only starts once a first mail has actually been sent
    # (schedule_followup). Defaulting to 追客中 made every untouched row read on
    # the admin screen as an active follow-up sequence.
    followup_status: str = "未送信"
    next_followup_at: Optional[datetime] = None
    sent_at: Optional[datetime] = None
    send_message_id: str = ""
    followup_count: int = 0
    staff_memo: str = ""
    # The matched listing's WordPress post ID. A follow-up days later has only
    # the sheet row to work from, and re-deriving the listing from its name or
    # URL is lossy — a title edit changes the slug, and a formal name with a
    # wing letter never matched at all, which is how a 2nd mail went out with an
    # empty 物件URL. The post ID does not move.
    matched_wp_id: int = 0
    # Post IDs already offered as alternatives, across every mail in the
    # sequence, so the 2nd and 3rd do not re-offer what the 1st sent.
    suggested_wp_ids: list[int] = field(default_factory=list)
    # 市区町村 of the enquired property, kept so the follow-up can still keep its
    # suggestions local when the listing itself cannot be resolved. For a portal
    # enquiry about a full building this is the only area signal there is.
    inquiry_city: str = ""

    def to_sheets_row(self) -> list:
        """Googleスプレッドシートへの書き込み用フラットリスト"""
        ng_words_str = ", ".join(f"{h.word}({h.category})" for h in self.ng_hits)
        return [
            self.id,
            fmt_dt(self.received_at),
            self.customer_name,
            self.customer_email,
            self.inquiry_property_name,
            self.inquiry_property_url,
            "あり" if self.is_vacant else ("なし" if self.is_vacant is False else "不明"),
            self.status,
            self.ai_draft,
            "要確認" if self.discriminatory_flag or bool(self.ng_hits) else "自動送信可",
            ng_words_str,
            self.ng_category,
            self.discriminatory_reason,
            self.followup_status,
            fmt_dt(self.next_followup_at),
            fmt_dt(self.sent_at),
            self.followup_count,
            self.staff_memo,
            self.message_id,
            self.matched_wp_id or "",
            ",".join(str(i) for i in self.suggested_wp_ids),
            self.inquiry_city,
        ]

    @classmethod
    def sheets_headers(cls) -> list[str]:
        return [
            "ID", "受信日時", "顧客名", "メールアドレス",
            "問い合わせ物件", "物件URL", "空室有無",
            "ステータス", "AI返信文案", "自動送信可否",
            "NGワード", "NGカテゴリ", "差別表現判定理由",
            "追客ステータス", "次回追客予定日", "送信日時",
            "追客回数", "担当者メモ", "受信メッセージID",
            "物件ID", "紹介済み物件ID", "問い合わせエリア",
        ]

    @classmethod
    def from_sheets_record(cls, rec: dict) -> "Inquiry":
        """Reconstruct an Inquiry from a get_all_records() row (keys = headers).

        Used by the follow-up scheduler and the admin panel. Property objects are
        not restored here — callers re-resolve them from WordPress when needed.
        """
        def _dt(val):
            val = str(val or "").strip()
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
                try:
                    return datetime.strptime(val, fmt)
                except ValueError:
                    continue
            return None

        vac = str(rec.get("空室有無", "")).strip()
        is_vacant = True if vac == "あり" else (False if vac == "なし" else None)

        # Sheets hands back "1.0" for a numeric cell often enough that int() alone
        # would silently reset the counter to 0 and re-send an earlier follow-up.
        try:
            followup_count = int(float(str(rec.get("追客回数", 0) or 0)))
        except ValueError:
            followup_count = 0

        # Sheets hands numbers back as floats ("31148.0"), and a cleared cell as
        # "". Anything unparseable means "not recorded", never post 0.
        def _wp_id(val) -> int:
            try:
                return int(float(str(val or "").strip()))
            except ValueError:
                return 0

        suggested = [n for n in
                     (_wp_id(part) for part in
                      str(rec.get("紹介済み物件ID", "") or "").split(","))
                     if n]

        return cls(
            id=str(rec.get("ID", "")).strip(),
            received_at=_dt(rec.get("受信日時")) or datetime.now(),
            customer_name=str(rec.get("顧客名", "")).strip(),
            customer_email=str(rec.get("メールアドレス", "")).strip(),
            inquiry_property_name=str(rec.get("問い合わせ物件", "")).strip(),
            inquiry_property_url=str(rec.get("物件URL", "")).strip(),
            raw_body="",
            status=str(rec.get("ステータス", "")).strip(),
            is_vacant=is_vacant,
            ai_draft=str(rec.get("AI返信文案", "")),
            followup_status=str(rec.get("追客ステータス", "")).strip() or "未送信",
            next_followup_at=_dt(rec.get("次回追客予定日")),
            sent_at=_dt(rec.get("送信日時")),
            followup_count=followup_count,
            staff_memo=str(rec.get("担当者メモ", "")),
            matched_wp_id=_wp_id(rec.get("物件ID")),
            suggested_wp_ids=suggested,
            inquiry_city=str(rec.get("問い合わせエリア", "")).strip(),
        )
