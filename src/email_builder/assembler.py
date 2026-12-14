from __future__ import annotations
from datetime import datetime

import logging
import re

from src.core.models import Inquiry, Property
from src.email_builder import followup_blocks as fb
from src.email_builder import template_store as ts

logger = logging.getLogger(__name__)


_SIGNATURE = """\
■□━━━━━━━━━━━━━━━━━━━━━━━━
リノベーション・デザイナーズなどピッタリな賃貸をお探しなら
レントマガジン株式会社 / Rent Magazine

本社
〒472-0012
愛知県知立市八ツ田町1-8-3 YATSUDA APARTMENT 1F
TEL：0566-70-7117　Fax：0566-70-7228
Mail：contact@rentmagazine.jp
WEB：https://rentmagazine.jp
Instagram：https://www.instagram.com/rent_magazine/
━━━━━━━━━━━━━━━━━━━━━━━━■□"""

_SCHEDULE_TEMPLATE = """\
ご日程をお知らせ頂けましたら、確認の後ご返信させて頂きます。
下記ひな形をご活用ください。

・第一希望　月　日　午前　午後　時頃
・第二希望　月　日　午前　午後　時頃
・第三希望　月　日　午前　午後　時頃"""

_CTA_COMMON = """\
まだまだご紹介しきれない魅力を、ぜひお部屋をご覧いただいた際にお伝えしたいと思っております。
もしよろしければ弊社、割引制度も設けていますので、お部屋情報とあわせてご案内させて頂きたく、一度ご来店はいかがでしょうか？

個人割引：
https://rentmagazine.jp/campaign1/

さらにネット掲載前の最新情報や、オーナー様の意向で非公開になっている情報等も、ご条件にあわせてご紹介させて頂くことも可能です。
もちろん、お選び頂いたお部屋の現地まで弊社の車でご案内させて頂きます。
遠方などの場合は、オンライン内見もご案内させていただいています。"""

# The same block minus its opening line. 「まだまだご紹介しきれない魅力を」 reads
# as a reference to rooms shown just above, so it cannot lead a mail that showed
# none. Everything after it stands on its own.
_CTA_NO_ALTS = "\n".join(_CTA_COMMON.split("\n")[1:]).lstrip("\n")

_OUT_OF_HOURS_NOTE = """\
※ 現在営業時間外（10:00〜18:00）のため、翌営業日にご確認のうえご返信いたします。
お急ぎの場合は、翌営業日に改めてご連絡をいただけますと幸いです。"""

# The placeholder an operator may position themselves. Templates that do not
# carry it still get the note, inserted just above {署名} — the client asked for
# the note above their signature rather than below it, and every one of their
# nine bodies ends with {署名}, so that marker is where it goes
# (client, 2026-12-09). A body with neither marker takes it at the end.
NOTE_TOKEN = "営業時間外案内"
_SIGNATURE_TOKEN = "署名"

def _join_blocks(parts: list[str]) -> str:
    """Join body sections with exactly one blank line between them.

    Sections carry their own trailing newlines, so a plain join left triple
    newlines wherever a section was empty — visible now that the AI 一言 is gone.
    """
    return "\n\n".join(p.strip("\n") for p in parts if p and p.strip())


# Stated once per mail, after the listings — never once per property.
_INITIAL_COST_NOTE = (
    "今回お送りさせて頂きました弊社WEBのURLの初期費用に記載させて"
    "いただいていますので、ご参考いただければと思います。"
)

# Lead-in for the alternatives block. Which one is used depends on *why* we are
# suggesting alternatives — see _select_body.
_LEAD_TAKEN = """\
せっかくお問い合わせいただきましたが、タッチ差でお申し込みが入ってしまい、ご紹介できない状況ですので弊社がオススメの物件をご紹介させていただきます。"""

# Used when the enquiry could not be matched to a listing. It must not claim the
# property was taken — we simply do not know which property was asked about.
_LEAD_UNIDENTIFIED = """\
お問い合わせいただいたお部屋の詳細を確認しております。確認でき次第、改めてご連絡いたします。
あわせて、ご希望に近いお部屋をいくつかご紹介させていただきます。"""


class EmailAssembler:
    """
    Assembles the final reply email from fixed text blocks and AI-generated segments.
    AI-generated text is injected only at designated placeholders.
    All fixed sections (company info, URLs, signature) are never touched by AI.
    """

    def __init__(self, company: dict, is_business_hours: bool, templates=None,
                 show_deal_type: bool = True, out_of_hours_note: str | None = None):
        self._co = company
        self._in_hours = is_business_hours
        self._show_deal_type = show_deal_type
        # None: the 設定 row is absent, so the built-in wording stands.
        # "":   the client emptied the row, so no note is added at all.
        self._hours_note = out_of_hours_note
        # A TemplateStore, or None to always use the built-in text. `usable()`
        # returns None for an unconfigured mail, which is the normal case until
        # the client edits the sheet — a *broken* template never reaches here,
        # because the caller refuses to send while blocking_errors() is non-empty.
        self._templates = templates

    def _note(self) -> str:
        """The 営業時間外 notice for this mail, or "" when none belongs on it."""
        if self._in_hours:
            return ""
        if self._hours_note is None:
            return _OUT_OF_HOURS_NOTE
        return self._hours_note.strip()

    @staticmethod
    def _with_note_slot(body: str) -> str:
        """Give a template body a place for the notice if it has none.

        Returned text still holds the token: substitution fills it with the
        notice or with nothing, so one template serves both hours.
        """
        if f"{{{NOTE_TOKEN}}}" in body:
            return body
        sig = f"{{{_SIGNATURE_TOKEN}}}"
        slot = f"{{{NOTE_TOKEN}}}"
        if sig in body:
            # Before the first signature, not every one: a body that somehow
            # repeats it would otherwise carry the notice twice.
            return body.replace(sig, f"{slot}\n\n{sig}", 1)
        return f"{body}\n\n{slot}"

    def _rendered(self, kind: str, inquiry: Inquiry, property_intro: str,
                  alt_intros: list[tuple[Property, str]]) -> tuple[str, str] | None:
        """(subject, body) from the operator's template, or None to use built-in."""
        if self._templates is None:
            return None
        # Chosen from vacancy as known right now — for a follow-up that is the
        # live re-check made moments ago, not what was true at intake.
        variant = ts.variant_key(inquiry.is_vacant, bool(alt_intros))
        if (kind == ts.THIRD and variant != ts.VACANT
                and not self._offered_before(inquiry)):
            # The 3rd mail's wording opens by asking about rooms introduced
            # earlier. With nothing ever introduced that is false, and this mail
            # is in fact the customer's first sight of any — which is what the
            # 2nd mail's wording is written for. It cannot duplicate a mail they
            # already have: a 2nd mail that used this wording had rooms, which
            # would have made the check below true (client, 2026-12-08).
            logger.info("3rd mail for %s: nothing was offered before, so the "
                        "2nd mail's 「%s」 wording is used instead",
                        inquiry.id, variant)
            kind = ts.SECOND
        tpl = self._templates.usable(kind, variant)
        if tpl is None:
            return None
        prop = inquiry.matched_property
        ctx = {
            "顧客名": inquiry.customer_name,
            "物件名": inquiry.inquiry_property_name or (prop.name if prop else ""),
            "物件URL": prop.url if prop else "",
            "AI紹介文": property_intro,
            "最寄駅": self._station_text(prop),
            "担当者名": self._staff_name,
            "署名": self._signature(),
            "物件情報": self._property_section(inquiry, property_intro, alt_intros),
            NOTE_TOKEN: self._note(),
        }
        # A body only gains a slot when there is something to put in it, so an
        # in-hours mail is byte-for-byte what it was before this existed. A
        # template that places the token itself still resolves it to "" in
        # hours, leaving whatever spacing the operator chose around it.
        body = tpl.body
        if self._note():
            body = self._with_note_slot(body)
        # The subject never takes the notice, whatever the template says.
        return (ts.render(tpl.subject, {**ctx, NOTE_TOKEN: ""}),
                ts.render(body, ctx))

    @staticmethod
    def _offered_before(inquiry: Inquiry) -> bool:
        """Has this customer ever been shown a room we picked for them?

        `紹介済み物件ID` records every alternative offered across the sequence,
        and a follow-up records this mail's own only after it is sent, so during
        a 2nd or 3rd build this is strictly what the earlier mails carried.
        """
        return bool(getattr(inquiry, "suggested_wp_ids", None))

    def _signature(self) -> str:
        """The operator's signature when they have written one.

        Applies to the built-in bodies too: editing 署名 must change every mail,
        not only those whose body template has also been customised.
        """
        if self._templates is not None:
            edited = self._templates.signature()
            if edited:
                return edited
        return _SIGNATURE

    def _opt_out_text(self) -> str:
        """The operator's 配信停止 notice, falling back to the built-in one."""
        if self._templates is not None:
            edited = self._templates.opt_out()
            if edited:
                return edited
        return fb.OPT_OUT

    def _property_section(self, inquiry: Inquiry, property_intro: str,
                          alt_intros: list[tuple[Property, str]]) -> str:
        """The property part of the mail, in whichever shape the data requires."""
        prop = inquiry.matched_property
        if prop is not None and inquiry.is_vacant:
            commission = ("\n※弊社でのご成約の場合、仲介手数料無料でご案内させていただいております。\n"
                          if prop.is_commission_free else "")
            return (f"◆お問い合わせ物件\n"
                    f"物件名／タイトル：{inquiry.inquiry_property_name or prop.name}\n"
                    f"{prop.url}{self._deal_line(prop)}\n"
                    f"{_INITIAL_COST_NOTE}{commission}\n\n"
                    f"{property_intro}")
        return self._alt_section(alt_intros)

    def build_first_mail_parts(
        self,
        inquiry: Inquiry,
        property_intro: str,
        visit_invitation: str,
        alt_intros: list[tuple[Property, str]],
    ) -> tuple[str, str]:
        """Return (subject, plain_body). Plain body is what the operator reviews/edits."""
        rendered = self._rendered(ts.FIRST, inquiry, property_intro, alt_intros)
        if rendered is not None:
            return rendered
        subject = f"【{inquiry.inquiry_property_name}】お問い合わせありがとうございます"
        return subject, self._select_body(
            inquiry, property_intro, visit_invitation, alt_intros)

    def build_first_mail(
        self,
        inquiry: Inquiry,
        property_intro: str,         # AI generated (vacant path)
        visit_invitation: str,       # AI generated (both paths)
        alt_intros: list[tuple[Property, str]],  # [(Property, AI intro)] for unavailable path
    ) -> tuple[str, str]:
        """Return (subject, html_body)."""
        subject, body = self.build_first_mail_parts(
            inquiry, property_intro, visit_invitation, alt_intros)
        return subject, self._wrap_html(body)

    def build_second_mail_parts(self, inquiry: Inquiry, property_intro: str,
                                visit_invitation: str,
                                alt_intros: list[tuple[Property, str]],
                                after_call: bool = False) -> tuple[str, str]:
        """Return (subject, plain_body) — the plain body is what the NG scan reads."""
        return self._followup_parts(inquiry, "2nd", property_intro, alt_intros,
                                    after_call)

    def build_second_mail(self, inquiry: Inquiry, property_intro: str,
                          visit_invitation: str,
                          alt_intros: list[tuple[Property, str]]) -> tuple[str, str]:
        subject, body = self.build_second_mail_parts(
            inquiry, property_intro, visit_invitation, alt_intros)
        return subject, self._wrap_html(body)

    def build_third_mail_parts(self, inquiry: Inquiry, property_intro: str,
                               visit_invitation: str,
                               alt_intros: list[tuple[Property, str]],
                               after_call: bool = False) -> tuple[str, str]:
        """Return (subject, plain_body) — the plain body is what the NG scan reads."""
        return self._followup_parts(inquiry, "3rd", property_intro, alt_intros,
                                    after_call)

    def build_third_mail(self, inquiry: Inquiry, property_intro: str,
                         visit_invitation: str,
                         alt_intros: list[tuple[Property, str]]) -> tuple[str, str]:
        subject, body = self.build_third_mail_parts(
            inquiry, property_intro, visit_invitation, alt_intros)
        return subject, self._wrap_html(body)

    def _followup_parts(self, inquiry: Inquiry, kind: str, property_intro: str,
                        alt_intros: list[tuple[Property, str]],
                        after_call: bool = False) -> tuple[str, str]:
        """Assemble a 2nd or 3rd follow-up from the client's template.

        The two differ only in their lead paragraph: the 2nd re-confirms a
        viewing, the 3rd shifts towards comparing similar rooms. Everything
        after that is shared.
        """
        rendered = self._rendered(kind, inquiry, property_intro, alt_intros)
        if rendered is not None:
            return rendered

        name = inquiry.inquiry_property_name
        subject = f"【{name}】先日はお問い合わせありがとうございます！"

        opening = (fb.OPENING_AFTER_CALL.format(staff=self._staff_name, property_name=name)
                   if after_call
                   else fb.OPENING_NORMAL.format(staff=self._staff_name))
        # Does this mail actually carry a room? Either the enquiry's own, still
        # free, or an alternative we found just now. Decided per mail: the
        # search runs again every time, so a sequence moves between these in
        # either direction as rooms come and go.
        offers = bool(alt_intros) or (inquiry.matched_property is not None
                                      and inquiry.is_vacant)
        if after_call:
            # The opening has already named the property and said why we write.
            if offers:
                lead = (fb.SECOND_LEAD_AFTER_CALL if kind == "2nd"
                        else fb.THIRD_LEAD_AFTER_CALL)
            else:
                lead = (fb.SECOND_LEAD_NO_ALTS_AFTER_CALL if kind == "2nd"
                        else fb.THIRD_LEAD_NO_ALTS_AFTER_CALL)
        elif offers:
            lead = (fb.SECOND_LEAD if kind == "2nd" else fb.THIRD_LEAD).format(
                property_name=name)
        else:
            lead = (fb.SECOND_LEAD_NO_ALTS if kind == "2nd"
                    else fb.THIRD_LEAD_NO_ALTS).format(property_name=name)

        prop = inquiry.matched_property
        body = [self._header_name(inquiry.customer_name), opening, lead]

        if prop is not None and inquiry.is_vacant:
            body += [fb.PROPERTY_BLOCK.format(name=name, url=prop.url,
                                             deal=self._deal_line(prop)),
                     property_intro]
        elif alt_intros:
            body.append(self._alt_section(alt_intros))
        # With nothing to list, the lead above has already explained that in
        # full — appending the one-line note as well would say it twice.

        body += [fb.VIEWING_PROMPT.format(name=inquiry.customer_name),
                 fb.MEETING]

        station = self._station_line(prop)
        if station:
            body.append(station)

        body.append(fb.PHONE_BOOKING.format(tel=self._co.get("tel_reservation", "")))
        body.append(
            fb.COMMISSION_FREE if (prop is not None and prop.is_commission_free)
            else fb.DISCOUNT.format(url=self._co.get("discount_url", "")))
        body += [fb.WEB_MEMBER.format(url=self._co.get("mypage_url", "")),
                 fb.CONDITIONS,
                 fb.LINE_INVITE.format(url=self._co.get("line_url", "")),
                 fb.CLOSING]

        body.append(self._note())
        body.append(self._opt_out_text())
        body.append(self._signature())
        return subject, _join_blocks(body)

    def _header_name(self, customer_name: str) -> str:
        return f"{customer_name}様"

    def _deal_line(self, prop: Property | None) -> str:
        """The 取引態様 line, or "" when it is not shown or not known.

        Switchable from the 設定 sheet: whether 宅建業法第34条 is satisfied by the
        linked listing page rather than repeating it in the mail is the client's
        legal call, not ours, and they wanted to be able to act on their
        adviser's answer without waiting for a deploy.
        """
        if not self._show_deal_type:
            return ""
        if prop is None or not prop.deal_type:
            return ""
        return fb.DEAL_TYPE_LINE.format(deal_type=prop.deal_type)

    @staticmethod
    def _station_text(prop: Property | None) -> str:
        """`名鉄本線「牛田」徒歩20分` -> `名鉄本線「牛田」`, with no label.

        Reads `stated_access`, the same source the AI intro is given. These were
        two separate readings of the same fact until 2026-12-13, when the 最寄駅
        line said 愛知環状線「新豊田」 while the prose beside it said 名鉄名古屋
        本線「堀田」 — one mail, two stations, both from this system.
        """
        if prop is None:
            return ""
        line, station, _ = prop.stated_access
        if not station:
            return ""
        return f"{line}「{station}」" if line else f"「{station}」"

    @classmethod
    def _station_line(cls, prop: Property | None) -> str:
        """The 【最寄駅】 line of the built-in template."""
        text = cls._station_text(prop)
        if not text:
            return ""
        line, _, station = text.partition("「")
        return fb.NEAREST_STATION.format(line=line, station=station.rstrip("」"))

    def _alt_section(self, alt_intros: list[tuple[Property, str]]) -> str:
        """Alternatives block for a follow-up when the room is unavailable."""
        if not alt_intros:
            return fb.NO_ALTERNATIVES_NOTE
        blocks = []
        for prop, intro in alt_intros:
            free = "（仲介手数料無料）" if prop.is_commission_free else ""
            blocks.append(
                f"◆おすすめ物件{free}\n"
                f"物件名／タイトル：{prop.name}\n"
                f"{prop.url}\n\n"
                f"{intro}"
            )
        return "\n\n".join(blocks) + f"\n\n{_INITIAL_COST_NOTE}"

    @property
    def _staff_name(self) -> str:
        return self._co.get("staff_name", "")

    def _select_body(self, inquiry: Inquiry, property_intro: str,
                     visit_invitation: str,
                     alt_intros: list[tuple[Property, str]]) -> str:
        """Pick the body that matches what we actually know about the property.

        Three distinct cases — collapsing the last two would tell a customer
        their property was taken when we merely failed to identify it.
        """
        if inquiry.matched_property is None:
            # Its second line promises rooms as well; the first line alone says
            # only that we are checking, which stays true with nothing to offer.
            lead = (_LEAD_UNIDENTIFIED if alt_intros
                    else _LEAD_UNIDENTIFIED.split("\n")[0])
            return self._alternatives_body(inquiry, alt_intros, visit_invitation,
                                           lead)
        if inquiry.is_vacant:
            return self._vacant_body(inquiry, property_intro, visit_invitation)
        # _LEAD_TAKEN ends 「弊社がオススメの物件をご紹介させていただきます」 and
        # sits directly above the list, so it cannot stand when the list is
        # empty.
        lead = _LEAD_TAKEN if alt_intros else fb.FIRST_LEAD_NO_ALTS
        return self._alternatives_body(inquiry, alt_intros, visit_invitation,
                                       lead)

    def _header(self, customer_name: str) -> str:
        return (
            f"{customer_name}様\n\n"
            "この度はお問い合わせ頂きありがとうございます。\n"
            f"レントマガジン株式会社でございます。"
        )

    def _vacant_body(self, inquiry: Inquiry, property_intro: str,
                     visit_invitation: str) -> str:
        prop = inquiry.matched_property
        prop_block = ""
        if prop:
            commission = "\n※弊社でのご成約の場合、仲介手数料無料でご案内させていただいております。\n" if prop.is_commission_free else ""
            prop_block = (
                f"◆お問い合わせ物件\n"
                # The formal name as it appeared in the enquiry. The post title
                # is marketing copy and is not what the customer saw on the
                # portal. Recommendations below keep their titles, as asked.
                f"物件名／タイトル：{inquiry.inquiry_property_name or prop.name}\n"
                f"{prop.url}{self._deal_line(prop)}\n"
                f"{_INITIAL_COST_NOTE}{commission}\n\n"
                f"{property_intro}\n"
            )

        hours_note = self._note()

        return _join_blocks([
            self._header(inquiry.customer_name),
            prop_block,
            visit_invitation,
            _CTA_COMMON,
            _SCHEDULE_TEMPLATE,
            f"{inquiry.customer_name}様にピッタリなお部屋をしっかりとご紹介させて頂きます！\n"
            "ご返事お待ちしていますので、よろしくお願い申し上げます。",
            hours_note,
            self._opt_out_text(),
            self._signature(),
        ])

    def _alternatives_body(self, inquiry: Inquiry,
                           alt_intros: list[tuple[Property, str]],
                           visit_invitation: str, lead: str) -> str:
        alt_blocks: list[str] = []
        for prop, intro in alt_intros:
            commission = "（仲介手数料無料）" if prop.is_commission_free else ""
            alt_blocks.append(
                f"◆おすすめ物件{commission}\n"
                f"物件名／タイトル：{prop.name}\n"
                f"{prop.url}\n\n"
                f"{intro}"
            )
        if alt_blocks:
            alt_section = "\n\n".join(alt_blocks)
            # Once, after every listing — not repeated per property.
            alt_section = f"{alt_section}\n\n{_INITIAL_COST_NOTE}"
        else:
            # This used to read 「現在条件に近い物件を検索中です。」, which sat
            # directly under a lead that had just said we found nothing — and
            # promised a search that had already finished. The lead now carries
            # the whole message, and _join_blocks drops the empty section.
            alt_section = ""

        header = f"{self._header(inquiry.customer_name)}\n\n{lead}"

        hours_note = self._note()

        return _join_blocks([
            header,
            alt_section,
            visit_invitation,
            _CTA_COMMON if alt_blocks else _CTA_NO_ALTS,
            _SCHEDULE_TEMPLATE,
            f"{inquiry.customer_name}様にピッタリなお部屋をしっかりとご紹介させて頂きます！\n"
            "ご返事お待ちしていますので、よろしくお願い申し上げます。",
            hours_note,
            self._opt_out_text(),
            self._signature(),
        ])

    @staticmethod
    def wrap_html(text: str) -> str:
        """Wrap plain text (incl. operator-edited drafts) in the mail HTML shell."""
        escaped = (text
                   .replace("&", "&amp;")
                   .replace("<", "&lt;")
                   .replace(">", "&gt;")
                   .replace("\n", "<br>"))
        return (
            '<html><body style="font-family:\'Hiragino Mincho ProN\',serif;font-size:10pt;">'
            f"{escaped}"
            "</body></html>"
        )

    # backwards-compatible alias
    _wrap_html = wrap_html
