#!/usr/bin/env python3
"""Offline unit tests for extraction/extract/acled_extract.py.

Covers argument validation, the retry policy of acled_get, payload checks and
pagination in fetch_country_year, with request_json mocked so no network or
ACLED credentials are needed.

Usage:
    python scripts/test_acled_extract.py
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "extraction" / "extract"))

import acled_extract as A  # noqa: E402

BASE_ARGS = ["--iso3-codes", "NGA", "--start-year", "2020", "--end-year", "2021", "--out", "x.jsonl"]
NIGERIA = next(c for c in A.PROJECT_COUNTRIES if c["iso3"] == "NGA")


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "error", {}, io.BytesIO(b""))


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


class ParseArgsTests(unittest.TestCase):
    def parse_fails(self, extra: list[str]) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            A.parse_args(BASE_ARGS + extra)

    def test_defaults(self):
        args = A.parse_args(BASE_ARGS)
        self.assertEqual((args.start_year, args.end_year, args.limit), (2020, 2021, 5000))

    def test_rejects_reversed_years(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            A.parse_args(["--all-cemac-ecowas", "--start-year", "2022",
                          "--end-year", "2021", "--out", "x.jsonl"])

    def test_rejects_non_positive_limits(self):
        self.parse_fails(["--limit", "0"])
        self.parse_fails(["--max-retries", "0"])
        self.parse_fails(["--max-pages-per-country-year", "0"])
        self.parse_fails(["--sleep-seconds", "-1"])

    def test_unknown_iso3_is_reported(self):
        args = A.parse_args(["--iso3-codes", "NGA", "KEN", "--start-year", "2020",
                             "--end-year", "2020", "--out", "x.jsonl"])
        with self.assertRaisesRegex(A.AcledRequestError, "KEN"):
            A.selected_countries(args)


class RetryPolicyTests(unittest.TestCase):
    def test_is_retryable(self):
        for code in (429, 500, 503):
            self.assertTrue(A.is_retryable(http_error(code)))
        for code in (400, 401, 403, 404):
            self.assertFalse(A.is_retryable(http_error(code)))
        self.assertTrue(A.is_retryable(urllib.error.URLError("dns")))
        self.assertTrue(A.is_retryable(TimeoutError("read timed out")))
        self.assertTrue(A.is_retryable(ConnectionResetError()))
        self.assertTrue(A.is_retryable(json.JSONDecodeError("truncated", "{", 1)))
        self.assertFalse(A.is_retryable(ValueError("other")))

    def call(self, side_effect, max_retries=3):
        with mock.patch.object(A, "request_json", side_effect=side_effect) as req, \
                mock.patch.object(A.time, "sleep"), quiet():
            try:
                return A.acled_get({}, "token", max_retries=max_retries, retry_delay=0), req
            except A.AcledRequestError as exc:
                return exc, req

    def test_retries_timeout_then_succeeds(self):
        result, req = self.call([TimeoutError("slow"), {"status": 200, "data": []}])
        self.assertEqual(result, {"status": 200, "data": []})
        self.assertEqual(req.call_count, 2)

    def test_retries_truncated_json_then_succeeds(self):
        result, req = self.call([json.JSONDecodeError("cut", "{", 1), {"data": [{"a": 1}]}])
        self.assertEqual(result["data"], [{"a": 1}])
        self.assertEqual(req.call_count, 2)

    def test_gives_up_after_max_retries(self):
        result, req = self.call([http_error(503)] * 3)
        self.assertIsInstance(result, A.AcledRequestError)
        self.assertIn("HTTP 503", str(result))
        self.assertEqual(req.call_count, 3)

    def test_fails_fast_on_auth_error(self):
        result, req = self.call([http_error(403), {"data": []}])
        self.assertIsInstance(result, A.AcledRequestError)
        self.assertEqual(req.call_count, 1)

    def test_rejects_bad_payloads(self):
        for payload in ({"status": 403, "data": []}, {"status": "error"},
                        {"data": {"error": "x"}}, ["not", "a", "dict"]):
            result, _ = self.call([payload])
            self.assertIsInstance(result, A.AcledRequestError, payload)

    def test_max_retries_must_be_positive(self):
        result, req = self.call([{"data": []}], max_retries=0)
        self.assertIsInstance(result, A.AcledRequestError)
        self.assertEqual(req.call_count, 0)


class PaginationTests(unittest.TestCase):
    def args(self, **overrides) -> argparse.Namespace:
        values = dict(limit=2, max_pages_per_country_year=5, max_retries=1, sleep_seconds=0)
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_stops_on_short_page(self):
        pages = [{"data": [{"id": 1}, {"id": 2}]}, {"data": [{"id": 3}]}]
        with mock.patch.object(A, "acled_get", side_effect=pages) as get, quiet():
            rows = A.fetch_country_year(NIGERIA, 2020, "t", self.args())
        self.assertEqual([r["id"] for r in rows], [1, 2, 3])
        self.assertEqual([c.args[0]["page"] for c in get.call_args_list], ["1", "2"])

    def test_empty_or_null_data_is_zero_rows(self):
        for payload in ({"data": []}, {"data": None}, {}):
            with mock.patch.object(A, "acled_get", return_value=payload), quiet():
                self.assertEqual(A.fetch_country_year(NIGERIA, 2020, "t", self.args()), [])

    def test_page_guard(self):
        full = {"data": [{"id": 1}, {"id": 2}]}
        with mock.patch.object(A, "acled_get", return_value=full), quiet(), \
                self.assertRaisesRegex(A.AcledRequestError, "Page guard"):
            A.fetch_country_year(NIGERIA, 2020, "t", self.args(max_pages_per_country_year=2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
