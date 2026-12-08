"""
Fixed sections of the 2nd and 3rd follow-up mails.

Transcribed from the client's 「2nd・3rdメールテンプレート整理版」 (2026-05-18).
Everything here is fixed text or a config value — the AI writes only the
property introduction, exactly as their spec requires.

One deliberate departure: their example viewing prompt opens with
「大変人気のお部屋になっておりまして…」. That asserts demand for a specific
listing, and their own rules forbid stating inventory status unless it is known
to be true, so the neutral wording below is used instead.
"""
from __future__ import annotations

# Deliberately no date arithmetic here. An earlier version proposed three
# concrete slots (tomorrow / +2 / +3 days), but the system cannot know whether a
# member of staff is free then, so the mail was committing the office to times it
# might not be able to honour. The customer is asked for their preferences
# instead and the office confirms afterwards (client's instruction, 2026-09-14).
# This matches the 1st mail, which already asked rather than proposed.

VIEWING_PROMPT = """\
写真や条件だけでは分かりにくい広さや日当たり、周辺の雰囲気は、
実際にご覧いただくことでご比較いただきやすくなります。

ご内覧・ご来店をご希望の場合は、{name}様のご都合のよい日時を
下記のテンプレートよりいくつかお知らせいただけますでしょうか。
日程を確認のうえ、あらためてご連絡させていただきます。

・第一希望　月　日　午前／午後　時頃
・第二希望　月　日　午前／午後　時頃
・第三希望　月　日　午前／午後　時頃"""

MEETING = """\
物件現地での待ち合わせも可能です。
最寄駅までお迎えいたしますので、お気軽にお申し付けください。"""

PHONE_BOOKING = """\
お電話でのご予約の際は、{tel}までご連絡をお願いいたします。
［営業時間：10時〜18時］"""

COMMISSION_FREE = """\
ご案内・ご入居手続きを弊社でさせていただきましたら、
仲介手数料無料でご案内させていただいております。
この機会をお見逃しなく！"""

DISCOUNT = """\
▼個人割引：女性割引もあるのでぜひチェック✅
{url}"""

WEB_MEMBER = """\
WEB会員様限定で、仲介手数料無料の物件を発信中です。

弊社限定情報で初期費用を抑えやすい物件もあり、このところご登録者様が増えています。
いいお部屋から無くなっていきますので、早めの会員登録もおすすめです。

{url}"""

CONDITIONS = """\
また、ご予算やご希望のエリア、間取りなどをお知らせいただければ、
他にも物件をご紹介させていただきます。お気軽にお申し付けください。

【ご希望条件】
家　賃：〜　　　万円 →
間取り：　　　　　　 →
エリア：　　　　　　 →
最寄駅：　　　　　　 →
その他こだわり条件：
　例：ペット可、インターネット無料 等"""

LINE_INVITE = """\
★LINEからでも可能です♪
↓↓↓
{url}

友達追加で、お部屋情報をLINEにお届けします⭐"""

CLOSING = """\
ご質問やご不安な点がございましたら、何なりとご連絡ください。
ご検討よろしくお願いいたします。"""

# ── opening paragraphs ───────────────────────────────────────────────────────

OPENING_NORMAL = """\
先日はお問い合わせ誠にありがとうございます。
レントマガジン株式会社の{staff}と申します。"""

# Used when a call was attempted and not answered, selected from the operator's
# 担当者メモ via called_before_followup() below.
OPENING_AFTER_CALL = """\
先日はお問い合わせ頂きありがとうございました。
レントマガジン株式会社の{staff}と申します。

先ほどお電話にて「{property_name}」についてご紹介させていただきたく
ご連絡させていただきました。"""

SECOND_LEAD = """\
先日お問い合わせいただきました「{property_name}」について、
その後いかがでしょうか。

現在もご案内可能な場合は、ぜひ一度ご内覧いただければと思います。"""

THIRD_LEAD = """\
先日お問い合わせいただきました「{property_name}」について、
改めてご連絡させていただきました。

実際にご来店・ご内覧いただくお客様の中には、写真では分かりにくい広さや
周辺環境、日当たり、同条件の比較物件などを確認される方が多いです。
「まずは比較してみたい」という段階でも大丈夫ですので、
ご希望に近いお部屋をいくつかあわせてご案内させていただければと思います。"""

# ── nothing to offer ────────────────────────────────────────
# Used when the search returned no room we can put in front of the customer.
# These are the built-in wording for the 紹介物件なし templates, and what a
# blank row falls back to — never the 空室なし leads above, each of which
# promises a list immediately before the place that list would go.
#
# None of them claims we introduced anything earlier. A 3rd mail can be the
# first one with nothing to show, or the first with something, so wording that
# opens 「先日ご紹介させていただきました物件は」 would be false (client,
# 2026-12-08).
SECOND_LEAD_NO_ALTS = """\
その後、お部屋探しのご状況はいかがでしょうか。
お問い合わせいただきました「{property_name}」につきましては、
現在もご案内が難しい状況が続いております。

ご希望の条件に近いお部屋もあわせてお探ししておりますが、
現時点ではご紹介できる空室が出ておりません。
新しいお部屋が出ましたら、すぐにご案内させていただきます。"""

THIRD_LEAD_NO_ALTS = """\
その後、お部屋探しのご状況はいかがでしょうか。

ご希望に近いお部屋を引き続きお探ししておりますが、
あいにく現時点では、新たにご紹介できる空室が出ておりません。
ご希望の条件を少し広げていただけましたら、ご提案の幅が広がりますので、
下記よりお知らせいただけますと幸いです。"""

# After-call variants: the opening has already named the property.
SECOND_LEAD_NO_ALTS_AFTER_CALL = """\
ご希望の条件に近いお部屋もあわせてお探ししておりますが、
現時点ではご紹介できる空室が出ておりません。
新しいお部屋が出ましたら、すぐにご案内させていただきます。"""

THIRD_LEAD_NO_ALTS_AFTER_CALL = """\
ご希望に近いお部屋を引き続きお探ししておりますが、
あいにく現時点では、新たにご紹介できる空室が出ておりません。
ご希望の条件を少し広げていただけましたら、ご提案の幅が広がりますので、
下記よりお知らせいただけますと幸いです。"""

# The 1st mail still has to report that the room the customer asked about has
# gone — that is the reason for writing — but it must not go on to promise
# rooms it does not have.
FIRST_LEAD_NO_ALTS = """\
せっかくお問い合わせいただきましたが、タッチ差でお申し込みが入ってしまい、
ご紹介できない状況となってしまいました。

あいにく現在、ご希望に近い条件でご案内できるお部屋がございませんでした。
ご希望の条件をお知らせいただけましたら、
あらためてお探ししてご連絡させていただきます。"""

# Stands in for the property list when there is none, so a template that keeps
# {物件情報} does not leave a hole where the customer expects rooms. The leads
# above already explain the situation, so it stays to one line.
NO_ALTERNATIVES_NOTE = "ご希望に近いお部屋をお探ししております。"


# In the after-call variant the opening has already named the property and given
# the reason for writing, so these drop that sentence and keep only the pitch.
SECOND_LEAD_AFTER_CALL = """\
現在もご案内可能な場合は、ぜひ一度ご内覧いただければと思います。"""

THIRD_LEAD_AFTER_CALL = """\
実際にご来店・ご内覧いただくお客様の中には、写真では分かりにくい広さや
周辺環境、日当たり、同条件の比較物件などを確認される方が多いです。
「まずは比較してみたい」という段階でも大丈夫ですので、
ご希望に近いお部屋をいくつかあわせてご案内させていただければと思います。"""

# The URL sits directly under the name, with no blank line between them: the
# two are one item and the gap made the mail longer than it needed to be
# (client's instruction, 2026-11-30). The built-in blocks in assembler.py are
# already written this way; this one was the odd one out.
PROPERTY_BLOCK = """\
◆お問い合わせ物件
物件名／タイトル：{name}
{url}{deal}

※上記URL内に初期費用を記載させていただきました"""

# 宅建業法第34条. Omitted entirely when the listing records no 取引態様 we can
# state with certainty — saying nothing is lawful, saying the wrong thing is not.
DEAL_TYPE_LINE = "\n取引態様：{deal_type}"

# 特定電子メール法第4条第2号. These mails carry campaign and membership links, so
# they are 広告メール and must show how to refuse further ones. Reply-based, so
# the refusal address is the sending address itself — and a reply already stops
# the sequence, which makes the promise true the day it ships.
# Deliberately one line. The hard break and leading 全角 space that used to sit
# before 「配信停止」 re-wrapped badly on a phone, leaving a stray indent mid
# sentence; the rest of the mail keeps the client's own line breaks.
OPT_OUT = ("※今後このようなご案内が不要な場合は、本メールへのご返信にて"
           "「配信停止」とお知らせください。以後の送信を停止いたします。")

NEAREST_STATION = "【最寄駅】{line}「{station}」"


# ── after-call detection ────────────────────────────────────────────────────
# The client's template has a variant for "we phoned and you were out". Nothing
# in the mail flow can know a call was placed, so the operator records it in the
# 担当者メモ column (editable on the inquiry page) and the scheduler reads it.
# Kept to explicit markers: a memo merely mentioning 電話番号 must not trigger a
# mail claiming the customer was called.
_CALL_MARKERS = ("電話済", "架電済", "架電", "TEL済", "tel済", "電話不在", "不在")


def called_before_followup(memo: str) -> bool:
    """True when the operator has noted an outbound call on this inquiry."""
    text = str(memo or "")
    return any(marker in text for marker in _CALL_MARKERS)
