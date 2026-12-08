# -*- coding: utf-8 -*-
"""A mail that has no rooms to offer must not promise any (2026-12-08).

テスト17's 2nd mail was correct in substance — 碧南市 had exactly one qualifying
room, the 1st mail used it, and the exclusion rule then left nothing — but it
still read 「ご希望条件に近いおすすめの物件をピックアップいたしましたので、ご紹
介させていただきます。」 with no list underneath. The promise sits in fixed text
immediately above {物件情報}, so nothing about an empty list could remove it.

The client asked for four things, and each has its own class below:

1. a dedicated 紹介物件なし template per mail, editable like the others;
2. a blank row falling back to wording written for *this* case, never to the
   空室なし wording that carries the promise;
3. no contradiction when earlier mails introduced nothing either;
4. the search re-running at every send, so a room that appears later is offered.
"""
import unittest
from datetime import datetime
from unittest.mock import MagicMock

from src.core.models import Inquiry, Property
from src.email_builder import followup_blocks as fb
from src.email_builder import template_store as ts
from src.email_builder.assembler import EmailAssembler

CO = {"staff_name": "新家", "tel_reservation": "0566-70-8282",
      "discount_url": "https://x/c", "mypage_url": "https://x/m",
      "line_url": "https://x/l"}

# The sentences that must never appear above an empty list.
PROMISES = ("弊社がオススメの物件をご紹介させていただきます",
            "ご希望に近いお部屋をいくつかあわせてご案内させていただければ")
# The 3rd mail's claim that we have introduced something before.
CLAIMS_EARLIER = "先日ご紹介させていただきました物件"


def _prop(vacant=True, wp_id=1):
    return Property(
        wp_id=wp_id, name="物件", url="https://x/p/", rent=64000,
        management_fee=0, layout="1R", nearest_station="", train_line="名鉄本線",
        city="碧南市", walk_minutes=20, category=[], equipment=[],
        is_vacant=vacant, is_commission_free=False, area_sqm=50.0,
        building_type="", building_name="物件", room_number="107", address="",
        access='名鉄本線「牛田」徒歩20分')


def _inq(vacant=False, suggested=None):
    return Inquiry(
        id="i", received_at=datetime(2026, 12, 1), customer_name="テスト17",
        customer_email="a@b.c", inquiry_property_name="カモに先を越されることも",
        inquiry_property_url="", raw_body="", is_vacant=vacant,
        matched_property=_prop(vacant),
        suggested_wp_ids=list(suggested or []))


def _alt():
    return [(_prop(True, wp_id=19067), "おすすめ紹介文")]


def _store(rows):
    sheets = MagicMock()
    sheets.read_templates.return_value = [
        {"テンプレート名": k, "内容": v} for k, v in rows.items()]
    s = ts.TemplateStore(sheets)
    s.refresh()
    return s


def _bodies(assembler, inquiry, alts):
    """(1st, 2nd, 3rd) plain bodies for the same inquiry."""
    return (assembler.build_first_mail_parts(inquiry, "", "", alts)[1],
            assembler.build_second_mail_parts(inquiry, "", "", alts)[1],
            assembler.build_third_mail_parts(inquiry, "", "", alts)[1])


# ── ① a dedicated, editable template per mail ───────────────────────────────

class TestTheVariantIsSelectable(unittest.TestCase):
    def test_there_is_a_row_for_every_mail(self):
        for kind in ts.KINDS:
            self.assertIn((kind, ts.NO_ALTERNATIVES), ts.SUBJECT_ROW)
            self.assertIn((kind, ts.NO_ALTERNATIVES), ts.BODY_ROW)

    def test_the_row_is_named_for_the_operator(self):
        self.assertEqual(ts.BODY_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)],
                         "2ndメール_本文（紹介物件なし）")

    def test_no_alternatives_selects_it(self):
        self.assertEqual(ts.variant_key(False, has_alternatives=False),
                         ts.NO_ALTERNATIVES)

    def test_having_alternatives_keeps_the_unavailable_wording(self):
        self.assertEqual(ts.variant_key(False, has_alternatives=True),
                         ts.UNAVAILABLE)

    def test_a_free_room_is_unaffected(self):
        self.assertEqual(ts.variant_key(True, has_alternatives=False), ts.VACANT)

    def test_the_operators_wording_is_used_when_written(self):
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "紹介なし件名",
            ts.BODY_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "お探し中です {顧客名}",
        }))
        subject, body = a.build_second_mail_parts(_inq(), "", "", [])
        self.assertEqual(subject, "紹介なし件名")
        self.assertIn("お探し中です テスト17", body)

    def test_it_does_not_hijack_a_mail_that_has_rooms(self):
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "紹介なし件名",
            ts.BODY_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "お探し中です",
            ts.SUBJECT_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "空室なし件名",
            ts.BODY_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "〈空室なし本文〉 {物件情報}",
        }))
        subject, body = a.build_second_mail_parts(
            _inq(suggested=[1]), "", "", _alt())
        self.assertEqual(subject, "空室なし件名")
        self.assertIn("〈空室なし本文〉", body)


# ── ② a blank row falls back to wording written for this case ───────────────

class TestTheBuiltInFallbackFitsTheCase(unittest.TestCase):
    """Blank must not mean "use the 空室なし wording" — that is the defect."""

    def setUp(self):
        self.a = EmailAssembler(CO, True)      # no templates at all

    def test_no_mail_promises_rooms_it_does_not_have(self):
        for body in _bodies(self.a, _inq(), []):
            for promise in PROMISES:
                self.assertNotIn(promise, body)

    def test_each_mail_says_plainly_that_there_is_nothing_yet(self):
        for body in _bodies(self.a, _inq(), []):
            self.assertTrue(
                "ございませんでした" in body or "出ておりません" in body,
                "a mail with nothing to offer never says so: %r" % body[:200])

    def test_the_first_mail_still_reports_the_room_is_gone(self):
        """That is the reason for writing; only the promise may go."""
        body = self.a.build_first_mail_parts(_inq(), "", "", [])[1]
        self.assertIn("タッチ差でお申し込みが入ってしまい", body)

    def test_the_promise_survives_when_there_are_rooms(self):
        body = self.a.build_first_mail_parts(
            _inq(suggested=[1]), "", "", _alt())[1]
        self.assertIn(PROMISES[0], body)

    def test_an_empty_row_falls_through_to_the_built_in(self):
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "",
            ts.BODY_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "",
            ts.SUBJECT_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "空室なし件名",
            ts.BODY_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "〈空室なし本文〉 {物件情報}",
        }))
        subject, body = a.build_second_mail_parts(_inq(), "", "", [])
        self.assertNotEqual(subject, "空室なし件名")
        self.assertNotIn("〈空室なし本文〉", body)
        self.assertIn("出ておりません", body)

    def test_the_note_is_not_also_appended(self):
        """The lead already explains it; saying it twice reads as a stutter."""
        body = self.a.build_second_mail_parts(_inq(), "", "", [])[1]
        self.assertNotIn(fb.NO_ALTERNATIVES_NOTE, body)

    def test_a_template_keeping_the_placeholder_still_gets_something(self):
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "件名",
            ts.BODY_ROW[(ts.SECOND, ts.NO_ALTERNATIVES)]: "本文\n{物件情報}",
        }))
        body = a.build_second_mail_parts(_inq(), "", "", [])[1]
        self.assertIn(fb.NO_ALTERNATIVES_NOTE, body)


# ── ③ no contradiction when earlier mails introduced nothing ────────────────

class TestItNeverClaimsAnEarlierIntroduction(unittest.TestCase):
    def setUp(self):
        self.a = EmailAssembler(CO, True)

    def test_the_third_mail_with_nothing_makes_no_claim(self):
        body = self.a.build_third_mail_parts(_inq(), "", "", [])[1]
        self.assertNotIn(CLAIMS_EARLIER, body)

    def test_the_third_mail_with_rooms_but_no_history_makes_no_claim(self):
        """1st and 2nd both found nothing; the 3rd finally has something.

        This is the case the client asked about: the room is new to the
        customer, so wording that asks what they thought of it is false.
        """
        body = self.a.build_third_mail_parts(
            _inq(suggested=[]), "", "", _alt())[1]
        self.assertNotIn(CLAIMS_EARLIER, body)

    def test_the_built_in_third_lead_never_claimed_one(self):
        """Worth locking: 「先日ご紹介させていただきました物件」 is in the
        client's sheet template, not here, so only the template path needed the
        swap. If the built-in wording ever grows that sentence, this fails."""
        self.assertNotIn(CLAIMS_EARLIER, fb.THIRD_LEAD)
        self.assertNotIn(CLAIMS_EARLIER, fb.THIRD_LEAD_NO_ALTS)

    def test_with_rooms_the_third_mail_uses_its_comparison_wording(self):
        body = self.a.build_third_mail_parts(
            _inq(suggested=[19067]), "", "", _alt())[1]
        self.assertIn("まずは比較してみたい", body)
        self.assertNotIn("出ておりません", body)

    def test_the_template_path_swaps_to_the_second_mails_wording(self):
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "2nd件名",
            ts.BODY_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "はじめてのご紹介 {物件情報}",
            ts.SUBJECT_ROW[(ts.THIRD, ts.UNAVAILABLE)]: "3rd件名",
            ts.BODY_ROW[(ts.THIRD, ts.UNAVAILABLE)]: "先日ご紹介した物件は {物件情報}",
        }))
        subject, body = a.build_third_mail_parts(
            _inq(suggested=[]), "", "", _alt())
        self.assertEqual(subject, "2nd件名")
        self.assertIn("はじめてのご紹介", body)

    def test_the_swap_does_not_happen_when_history_exists(self):
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "2nd件名",
            ts.BODY_ROW[(ts.SECOND, ts.UNAVAILABLE)]: "はじめてのご紹介 {物件情報}",
            ts.SUBJECT_ROW[(ts.THIRD, ts.UNAVAILABLE)]: "3rd件名",
            ts.BODY_ROW[(ts.THIRD, ts.UNAVAILABLE)]: "先日ご紹介した物件は {物件情報}",
        }))
        subject, _ = a.build_third_mail_parts(
            _inq(suggested=[19067]), "", "", _alt())
        self.assertEqual(subject, "3rd件名")

    def test_a_free_room_is_never_swapped(self):
        """The enquiry's own room is the content; history is irrelevant."""
        a = EmailAssembler(CO, True, templates=_store({
            ts.SUBJECT_ROW[(ts.SECOND, ts.VACANT)]: "2nd空室あり",
            ts.BODY_ROW[(ts.SECOND, ts.VACANT)]: "2nd本文",
            ts.SUBJECT_ROW[(ts.THIRD, ts.VACANT)]: "3rd空室あり",
            ts.BODY_ROW[(ts.THIRD, ts.VACANT)]: "3rd本文",
        }))
        subject, _ = a.build_third_mail_parts(_inq(vacant=True), "", "", [])
        self.assertEqual(subject, "3rd空室あり")

    def test_the_swapped_mail_cannot_repeat_what_the_second_sent(self):
        """A 2nd mail using this wording had rooms, which records history —
        so the swap and a 2nd mail with the same wording cannot both happen."""
        a = EmailAssembler(CO, True)
        second_with_rooms = a.build_second_mail_parts(
            _inq(suggested=[1]), "", "", _alt())[1]
        third_swapped = a.build_third_mail_parts(
            _inq(suggested=[]), "", "", _alt())[1]
        # Reaching the swap means the 2nd had nothing, so it cannot have been
        # the mail above.
        self.assertNotEqual(second_with_rooms, third_swapped)


# ── ④ the search re-runs at every send ──────────────────────────────────────

class TestEveryMailSearchesAgain(unittest.TestCase):
    """Nothing caches an empty result: a room appearing later is offered."""

    def test_a_mail_that_found_nothing_records_nothing(self):
        """So the next mail's exclusion list is unchanged and still correct."""
        from src.scheduling import followup_scheduler as fs
        import inspect
        src = inspect.getsource(fs.FollowupScheduler)
        self.assertIn("if alt_intros:", src)

    def test_the_scheduler_selects_at_send_time(self):
        from src.scheduling import followup_scheduler as fs
        import inspect
        src = inspect.getsource(fs.FollowupScheduler._build_segments)
        self.assertIn("find_alternatives", src)

    def test_the_same_inquiry_offers_rooms_once_they_exist(self):
        a = EmailAssembler(CO, True)
        nothing = a.build_second_mail_parts(_inq(), "", "", [])[1]
        something = a.build_second_mail_parts(
            _inq(suggested=[1]), "", "", _alt())[1]
        self.assertIn("出ておりません", nothing)
        self.assertNotIn("出ておりません", something)
        self.assertIn("おすすめ物件", something)


if __name__ == "__main__":
    unittest.main()
