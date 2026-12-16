"""沿線名・駅名の語彙 — 「交通」欄の表記と `train` タクソノミーの突き合わせ。

WordPress は交通情報を二か所に持つ。物件ページが表示する手書きの「交通」欄と、
検索用の `train` タクソノミー（事業者 → 路線 → 駅の三階層）である。両者は同じ
路線を別の文字列で書く: 2,055件中、路線名の表記が完全に一致するのは 60件しかない。
「東山線」と「名古屋市東山線」、「東海道線」と「東海道本線」、「愛知環状線」と
「愛知環状鉄道」はいずれも同一路線であり、同一として扱わなければ同一沿線の加点
（60点）がほぼ全件で失われる。

一方で、接頭辞と語尾を機械的に削る正規化は「名鉄名古屋本線」と「近鉄名古屋線」を
どちらも「名古屋」に潰してしまう。別路線を同一と誤判定することは避けたいという
客先の指示（2026-12-15）により、正規化は機械規則ではなく下の対応表で行う。表に
ない表記は、誤って他路線に寄せるより「路線不明」として扱う。

バス停は駅ではない。「[ バス ]「名鉄バス　和泉中」停徒歩3分」のような経路を駅と
読むと、メールが停留所名を「◯◯駅」と案内してしまう（3件該当）。読み飛ばす。
"""
from __future__ import annotations

import re
from typing import NamedTuple, Optional

# 徒歩分数が記録されていない物件に `_first_int()` が返す番兵。実測値ではないため
# 文面にも加点にも使わない。
NO_WALK = 99999


class Route(NamedTuple):
    """「交通」欄の一経路。

    `line` は物件ページがその路線をどう書いているか（「愛知環状線」）、
    `canonical` は照合用の正準名（「愛知環状鉄道」）。メール文面は `line` を使う
    ──お客様が物件ページと突き合わせられる文字列でなければ意味がない。
    """
    line: str
    canonical: str
    station: str
    walk: Optional[int]


_CANON: dict[str, str] = {}


def _alias(canonical: str, *spellings: str) -> None:
    for name in (canonical,) + spellings:
        existing = _CANON.get(name)
        if existing is not None and existing != canonical:
            raise ValueError(f"{name} は {existing} と {canonical} の両方に割り当て")
        _CANON[name] = canonical


# 正準名はタクソノミーの路線 term 名に合わせてある。別名は「交通」欄に実在した
# 表記のみを採録した（推測で増やさない）。
_alias("名鉄名古屋本線", "名鉄本線", "名古屋本線")
_alias("名古屋市東山線", "東山線", "地下鉄東山線")
_alias("東海道本線", "東海道線", "JR東海道線", "JR東海道本線",
       "JＲ東海道本線", "ＪＲ東海道本線", "ＪＲ東海道線")
_alias("名古屋市名城線", "名城線", "地下鉄名城線")
_alias("愛知環状鉄道", "愛知環状線", "愛知環状鉄道線")
_alias("名古屋市桜通線", "桜通線", "地下鉄桜通線")
_alias("名古屋市鶴舞線", "鶴舞線", "地下鉄鶴舞線")
_alias("名鉄三河線", "三河線")
_alias("名鉄西尾線", "西尾線")
_alias("中央本線", "中央線", "JR中央本線", "JR中央線", "ＪＲ中央本線")
_alias("名鉄豊田線", "豊田線")
_alias("あおなみ線", "名古屋臨海高速鉄道西名古屋港線", "西名古屋港線")
_alias("名鉄瀬戸線", "瀬戸線")
_alias("名古屋市名港線", "名港線", "地下鉄名港線")
_alias("名鉄常滑線", "常滑線")
# 「名古屋線」は近鉄。名鉄のそれは「名古屋本線」であり、別路線として区別する。
_alias("近鉄名古屋線", "名古屋線")
_alias("名鉄犬山線", "犬山線")
_alias("リニモ")
_alias("武豊線", "ＪＲ武豊線", "JR武豊線")
_alias("名鉄河和線", "河和線")
_alias("東海道新幹線", "東海新幹線")
_alias("東海交通事業城北線", "城北線", "JR城北線")
_alias("名鉄小牧線", "小牧線")
_alias("名古屋市上飯田線", "上飯田線")
_alias("名鉄尾西線", "尾西線")
_alias("ゆとりーとライン")
_alias("豊橋鉄道東田本線", "東田本線")
_alias("豊橋鉄道渥美線", "渥美線")
# タクソノミー側で駅名が路線階層に登録されてしまっている term。直せるのは
# WordPress 側だけなので、こちらは自分自身に写して素通しする。
for _misplaced in ("喜多山", "尾張一宮", "尾張瀬戸"):
    _CANON[_misplaced] = _misplaced

# 長い別名から試す。「東海道本線」を「本線」より先に当てるため。
_ALIASES = sorted(_CANON, key=len, reverse=True)

# 一行に複数経路が書かれている物件があるため、徒歩分数の捜索を次の 「 までに
# 限る。限らないと先頭の駅が次の経路の分数を拾う。
_STATION_RE = re.compile(r"[「『](?P<station>[^」』\r\n]+)[」』]")
_LINE_BREAK_RE = re.compile(r"[\r\n]")

# 一つの経路を閉じる所要時間の記述。
_LEG_TOKEN_RE = re.compile(r"(?:徒歩|バス)\s*(?:約)?\s*\d+\s*分")
# 直前が「バスN分」で終わるなら、この括弧は降り先のバス停である。
_BUS_LEG_RE = re.compile(r"バス\s*(?:約)?\s*\d+\s*分$")
_WALK_RE = re.compile(r"徒歩\s*(?:約)?\s*(?P<walk>\d+)\s*分")


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


# 路線名らしさ。対応表に無い表記を素通しするかどうかの判断に使う。実在する
# 最長の路線名は「名古屋臨海高速鉄道西名古屋港線」の14文字。
_LINE_SHAPED = re.compile(r".*(?:線|ライン|リニモ)$")
_LINE_MAX = 15


def _match_alias(text: str) -> tuple[str, str]:
    """(ページ上の表記, 正準名)。対応表に無ければ自分自身を正準名とする。

    末尾一致で引く。「地下鉄東山線」のように事業者名を冠した表記も、対応表にある
    最も長い綴りで引ける。前の経路の残りは parse_routes が落としてから渡す。

    対応表に無い表記を捨てずに自分自身へ写すのは、同じ文字列は同じ路線だからで
    ある。これなら表記揺れを吸収しつつ、違う綴りの別路線と一致することはない。
    捨ててしまうと、「名鉄線」としか書かれていない物件がどの物件とも同一沿線に
    ならなくなる。
    """
    squashed = _squash(text).replace("ＪR", "ＪＲ")
    for alias in _ALIASES:
        if squashed.endswith(alias):
            return alias, _CANON[alias]
    if len(squashed) <= _LINE_MAX and _LINE_SHAPED.match(squashed):
        return squashed, squashed
    return "", ""


def canonical_line(text: str) -> str:
    """照合用の正準路線名。路線名と読めない記述は空。"""
    return _match_alias(text)[1]


def display_line(text: str) -> str:
    """物件ページ自身の路線表記。文面に出すのはこちら。"""
    return _match_alias(text)[0]


def canonical_station(name: str) -> str:
    """駅名の照合形。「妙音通駅 」と「妙音通」を同じ駅として扱う。"""
    squashed = _squash(name)
    if len(squashed) > 1 and squashed.endswith("駅"):
        squashed = squashed[:-1]
    return squashed


def _preamble(pre: str) -> str:
    """この経路自身の前置き。

    一行に経路を連ねた「中央線「大曽根」徒歩5分 名城線「大曽根」徒歩9分」の
    ような書き方では、二つ目の経路の前に一つ目の所要時間が残る。最後の
    「徒歩N分」「バスN分」より後ろを取れば、この経路の路線名だけが残る。
    """
    end = 0
    for token in _LEG_TOKEN_RE.finditer(pre):
        end = token.end()
    return pre[end:]


def _is_bus(pre: str, station: str, post: str) -> bool:
    return ("バス" in _squash(_preamble(pre))
            or _BUS_LEG_RE.search(_squash(pre)) is not None
            or "バス" in _squash(station)
            or _squash(post).startswith("停"))


def parse_routes(access: str) -> list[Route]:
    """「交通」欄に書かれた鉄道経路を、書かれている順に。バス停は含めない。

    駅名の括弧を探し、その前後の地の文を前置き・後置きとして読む。前後を一つの
    正規表現でまとめて捉らえると、後置きが次の経路の路線名まで食い、一行に経路を
    連ねた物件の二つ目以降が路線名を失う（2,067件中10経路）。駅と駅の間の地の文は、
    前の経路の所要時間であり同時に次の経路の路線名でもあるので、両方から読む。
    行をまたいだ地の文は読まない。
    """
    text = access or ""
    marks = list(_STATION_RE.finditer(text))
    routes: list[Route] = []
    for index, mark in enumerate(marks):
        head = marks[index - 1].end() if index else 0
        tail = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        pre = _LINE_BREAK_RE.split(text[head:mark.start()])[-1]
        post = _LINE_BREAK_RE.split(text[mark.end():tail])[0]
        station = mark.group("station")
        if _is_bus(pre, station, post):
            continue
        name = canonical_station(station)
        if not name:
            continue
        preamble = _preamble(pre)
        walk = _WALK_RE.search(post)
        routes.append(Route(line=display_line(preamble),
                            canonical=canonical_line(preamble),
                            station=name,
                            walk=int(walk.group("walk")) if walk else None))
    return routes
