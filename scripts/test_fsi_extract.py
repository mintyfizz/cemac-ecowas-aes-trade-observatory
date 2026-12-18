#!/usr/bin/env python3
"""Offline unit tests for extraction/extract/fsi_extract.py.

Covers cell parsing, the minimal XLSX reader, per-year row extraction and the
retry policy, using an in-memory workbook instead of the Fund for Peace site.

Usage:
    python scripts/test_fsi_extract.py
"""

from __future__ import annotations

import io
import json
import sys
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "extraction" / "extract"))

import fsi_extract as F  # noqa: E402

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def build_xlsx(rows: list[list[object]]) -> bytes:
    """Build a one-sheet XLSX; strings go to sharedStrings, numbers inline."""
    shared: list[str] = []
    row_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, value in enumerate(row):
            if value is None:
                continue
            ref = f"{chr(65 + c_idx)}{r_idx}"
            if isinstance(value, str):
                shared.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
            else:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet = f'<worksheet xmlns="{NS}"><sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    strings = "".join(f"<si><t>{s}</t></si>" for s in shared)
    sst = f'<sst xmlns="{NS}">{strings}</sst>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("xl/sharedStrings.xml", sst)
    return buf.getvalue()


HEADER = ["Country", "Year", "Rank", "Total", "C1: Security Apparatus", "E1: Economy"]
SAMPLE_ROWS = [
    HEADER,
    ["Nigeria", 45000, "15th", 98.0, 8.9, "NaN"],
    ["Côte d'Ivoire", 45000, "31st", 89.5, None, 6.1],
    ["Kenya", 45000, "35th", 86.0, 7.5, 6.0],  # not a project country
    [None, None, None, None, None, None],
]


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "error", {}, io.BytesIO(b""))


class CellParsingTests(unittest.TestCase):
    def test_column_index(self):
        self.assertEqual(F.column_index("A1"), 0)
        self.assertEqual(F.column_index("Z9"), 25)
        self.assertEqual(F.column_index("AA10"), 26)
        self.assertEqual(F.column_index(""), 0)

    def test_parse_float(self):
        self.assertEqual(F.parse_float("8.9"), 8.9)
        self.assertEqual(F.parse_float(7), 7.0)
        for missing in (None, "", "n/a", "NaN", "inf", "-Infinity"):
            self.assertIsNone(F.parse_float(missing), missing)

    def test_parse_rank(self):
        self.assertEqual(F.parse_rank("15th"), 15)
        self.assertEqual(F.parse_rank("7"), 7)
        self.assertIsNone(F.parse_rank(""))
        self.assertIsNone(F.parse_rank("n/a"))

    def test_normalize_country_name_strips_accents(self):
        self.assertEqual(F.normalize_country_name("Côte d'Ivoire"), "Cote d'Ivoire")

    def test_indicator_from_header(self):
        self.assertEqual(F.indicator_from_header("Total"), ("TOTAL", "Total score"))
        self.assertEqual(F.indicator_from_header("P2: Public Services"), ("P2", "Public Services"))
        with self.assertRaises(F.FsiExtractError):
            F.indicator_from_header("Change from previous year")


class WorkbookTests(unittest.TestCase):
    def test_read_xlsx_first_sheet_keeps_column_positions(self):
        rows = F.read_xlsx_first_sheet(build_xlsx(SAMPLE_ROWS))
        self.assertEqual(rows[0], HEADER)
        # Missing C1 cell for Côte d'Ivoire stays a gap, not a shifted value.
        self.assertIsNone(rows[2][4])
        self.assertEqual(rows[2][5], "6.1")

    def test_parse_year_file_filters_countries_and_values(self):
        data = build_xlsx(SAMPLE_ROWS)
        with mock.patch.object(F, "http_get", return_value=data):
            records = F.parse_year_file(2023, "https://example.test/fsi-2023.xlsx", {"NGA", "CIV"})

        by_key = {(r["country_iso3"], r["indicator_code"]): r for r in records}
        self.assertEqual(
            set(by_key),
            {("NGA", "TOTAL"), ("NGA", "C1"), ("CIV", "TOTAL"), ("CIV", "E1")},
        )
        nga = by_key[("NGA", "TOTAL")]
        self.assertEqual(nga["year"], 2023)  # file year, not the Excel date serial
        self.assertEqual(nga["rank"], 15)
        self.assertEqual(nga["value"], 98.0)
        self.assertEqual(by_key[("CIV", "E1")]["category"], "economic")
        self.assertEqual(by_key[("CIV", "E1")]["country_name"], "Cote d'Ivoire")
        # Output must stay strict JSON.
        for record in records:
            json.loads(json.dumps(record, allow_nan=False))

    def test_parse_year_file_rejects_missing_columns(self):
        data = build_xlsx([["Country", "Year", "Total"], ["Nigeria", 2023, 98.0]])
        with mock.patch.object(F, "http_get", return_value=data):
            with self.assertRaises(F.FsiExtractError):
                F.parse_year_file(2023, "https://example.test/x.xlsx", {"NGA"})


class RetryPolicyTests(unittest.TestCase):
    def test_is_retryable(self):
        self.assertTrue(F.is_retryable(http_error(503)))
        self.assertTrue(F.is_retryable(http_error(429)))
        self.assertFalse(F.is_retryable(http_error(404)))
        self.assertTrue(F.is_retryable(urllib.error.URLError("dns")))
        self.assertTrue(F.is_retryable(TimeoutError()))

    def test_http_get_retries_transient_errors(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"ok"
        side_effects = [http_error(503), TimeoutError(), response]
        with mock.patch.object(F.urllib.request, "urlopen", side_effect=side_effects) as urlopen, \
                mock.patch.object(F.time, "sleep") as sleep:
            self.assertEqual(F.http_get("https://example.test", max_retries=3), b"ok")
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_http_get_fails_fast_on_404(self):
        with mock.patch.object(F.urllib.request, "urlopen", side_effect=http_error(404)) as urlopen, \
                mock.patch.object(F.time, "sleep") as sleep:
            with self.assertRaises(F.FsiExtractError):
                F.http_get("https://example.test", max_retries=3)
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_http_get_gives_up_after_max_retries(self):
        with mock.patch.object(F.urllib.request, "urlopen", side_effect=http_error(502)) as urlopen, \
                mock.patch.object(F.time, "sleep"):
            with self.assertRaises(F.FsiExtractError):
                F.http_get("https://example.test", max_retries=2)
        self.assertEqual(urlopen.call_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
