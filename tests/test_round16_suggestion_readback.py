# -*- coding: utf-8 -*-
"""The 2nd mail re-offered the same three rooms as the 1st (2026-12-04).

Round 8 fixed the write: `record_suggested` sends RAW so Sheets cannot read
「66913,3685,70363」 as a number carrying thousands separators. The cell really
does keep its commas — `ws.get` returns them.

The loss was on the read. `get_all_records` numericises every value it hands
back, and gspread's numericiser strips commas before parsing, so a cell holding
three post IDs returns as the single integer 66913368570363. The follow-up then
excluded one listing that does not exist and re-offered all three.

The live sheet recorded the shape of it exactly. テスト15 ended up holding

    66913368570363,66913,3685,70363

— the fused read from the 1st mail, then the same three IDs offered again by
the 2nd. A row with only one suggestion (19067) was never affected, because a
single number has no comma to lose, which is why this survived earlier testing.
"""
import unittest
from unittest.mock import MagicMock

import gspread.utils

from src.core.models import Inquiry
from src.integrations.sheets_client import SheetsClient, _SUGGESTED_COL


HEADERS = Inquiry.sheets_headers()


class _Worksheet:
    """A worksheet that numericises exactly the way gspread does.

    Mocking this away is what let the defect through: round 8's round-trip test
    went from `record_suggested` straight to `from_sheets_record` and never
    crossed the layer that was destroying the value.
    """

    def __init__(self, row: dict):
        self._row = row

    def get_all_records(self, numericise_ignore=()):
        ignore = set(numericise_ignore or ())
        out = {}
        for col, header in enumerate(HEADERS, start=1):
            raw = self._row.get(header, "")
            out[header] = (raw if col in ignore or "all" in ignore
                           else gspread.utils.numericise(raw))
        return [out]


def _client(row: dict) -> SheetsClient:
    c = SheetsClient.__new__(SheetsClient)
    c._retry = lambda fn, *a, **k: fn()
    c._ws = lambda _key: _Worksheet(row)
    return c


class TestTheNumericiserIsWhatBreaksIt(unittest.TestCase):
    def test_gspread_really_does_strip_the_commas(self):
        """Not a Sheets behaviour — gspread's own, applied after the fetch."""
        self.assertEqual(gspread.utils.numericise("66913,3685,70363"),
                         66913368570363)

    def test_a_lone_id_was_never_at_risk(self):
        self.assertEqual(gspread.utils.numericise("19067"), 19067)


class TestTheListSurvivesTheReadBack(unittest.TestCase):
    def _ids(self, stored: str) -> list[int]:
        rec = _client({"ID": "i1", "紹介済み物件ID": stored}).read_inquiries()[0]
        return Inquiry.from_sheets_record(rec).suggested_wp_ids

    def test_three_suggestions_come_back_as_three(self):
        self.assertEqual(self._ids("66913,3685,70363"), [66913, 3685, 70363])

    def test_the_round_trip_from_record_suggested_survives(self):
        ids = [74883, 36856, 7558]
        w = SheetsClient.__new__(SheetsClient)
        w._retry = lambda fn, *a, **k: fn()
        w.find_inquiry_row = lambda _id: 7
        ws = MagicMock()
        w._ws = lambda _key: ws
        w.record_suggested("i1", ids)
        stored = ws.update.call_args[0][0][0][0]
        self.assertEqual(self._ids(stored), ids)

    def test_one_suggestion_still_reads_back(self):
        self.assertEqual(self._ids("19067"), [19067])

    def test_an_empty_cell_means_nothing_was_offered(self):
        self.assertEqual(self._ids(""), [])

    def test_the_fused_value_left_in_live_rows_does_not_hide_the_real_ids(self):
        """テスト15 as the sheet holds it today. Cleaning it is optional:
        66913368570363 matches no listing, and the three real IDs are there."""
        got = self._ids("66913368570363,66913,3685,70363")
        for wp_id in (66913, 3685, 70363):
            self.assertIn(wp_id, got)


class TestTheColumnIsRequestedVerbatim(unittest.TestCase):
    def test_read_inquiries_asks_gspread_to_leave_the_column_alone(self):
        seen = {}

        class _W:
            def get_all_records(self, numericise_ignore=()):
                seen["ignore"] = list(numericise_ignore)
                return []

        c = SheetsClient.__new__(SheetsClient)
        c._retry = lambda fn, *a, **k: fn()
        c._ws = lambda _key: _W()
        c.read_inquiries()
        self.assertIn(_SUGGESTED_COL, seen["ignore"])

    def test_other_sheets_keep_their_numbers(self):
        """追客回数 and the 設定 values are read as numbers elsewhere; only the
        column holding a list is exempted."""
        seen = {}

        class _W:
            def get_all_records(self, numericise_ignore=()):
                seen["ignore"] = list(numericise_ignore)
                return []

        c = SheetsClient.__new__(SheetsClient)
        c._retry = lambda fn, *a, **k: fn()
        c._ws = lambda _key: _W()
        c._records(c._ws("templates"))
        self.assertEqual(seen["ignore"], [])


class TestTheFollowUpThenExcludesThem(unittest.TestCase):
    def test_the_second_mail_sees_what_the_first_offered(self):
        """The whole point of the column: `already` must hold real post IDs."""
        rec = _client({"ID": "i1", "顧客名": "テスト15(空室なし1)",
                       "紹介済み物件ID": "66913,3685,70363",
                       "追客回数": 1}).read_inquiries()[0]
        inquiry = Inquiry.from_sheets_record(rec)
        self.assertEqual(set(inquiry.suggested_wp_ids), {66913, 3685, 70363})
        self.assertEqual(inquiry.followup_count, 1)


if __name__ == "__main__":
    unittest.main()
