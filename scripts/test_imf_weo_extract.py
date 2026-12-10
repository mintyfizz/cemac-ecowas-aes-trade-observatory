#!/usr/bin/env python3
"""Offline unit tests for extraction/extract/imf_weo_extract.py.

Covers SDMX XML parsing, missing-value handling and the retry policy, without
calling the IMF API.

Usage:
    python scripts/test_imf_weo_extract.py
"""

from __future__ import annotations

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "extraction" / "extract"))

import imf_weo_extract as W  # noqa: E402

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<message:StructureSpecificData
    xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
    xmlns:ss="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/data/structurespecific">
  <message:DataSet ss:dataScope="DataStructure">
    <Series COUNTRY="NGA" INDICATOR="NGDP_RPCH" FREQUENCY="A" SCALE="0">
      <Obs TIME_PERIOD="2022" OBS_VALUE="3.1"/>
      <Obs TIME_PERIOD="2023" OBS_VALUE="NaN"/>
      <Obs TIME_PERIOD="2024" OBS_VALUE=""/>
      <Obs TIME_PERIOD="2025"/>
    </Series>
    <Series COUNTRY="CMR" INDICATOR="NOT_A_PROJECT_INDICATOR" FREQUENCY="A">
      <Obs TIME_PERIOD="2022" OBS_VALUE="1.0"/>
    </Series>
  </message:DataSet>
</message:StructureSpecificData>
"""


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "error", {}, io.BytesIO(b""))


class ParseObsValueTests(unittest.TestCase):
    def test_numeric_values_parse(self):
        self.assertEqual(W.parse_obs_value("3.1"), 3.1)
        self.assertEqual(W.parse_obs_value("-0.5"), -0.5)

    def test_missing_markers_become_none(self):
        for raw in (None, "", " ", "NaN", "nan", "NA", "n/a", "--"):
            self.assertIsNone(W.parse_obs_value(raw), raw)

    def test_garbage_still_raises(self):
        with self.assertRaises(ValueError):
            W.parse_obs_value("three")


class ParseWeoXmlTests(unittest.TestCase):
    def setUp(self):
        self.records = W.parse_weo_xml(SAMPLE_XML)

    def test_only_project_indicators_are_kept(self):
        self.assertEqual({r["indicator_code"] for r in self.records}, {"NGDP_RPCH"})
        self.assertEqual(len(self.records), 4)

    def test_values_and_metadata(self):
        by_year = {r["year"]: r for r in self.records}
        self.assertEqual(by_year[2022]["value"], 3.1)
        self.assertEqual(by_year[2022]["country_name"], "Nigeria")
        self.assertEqual(by_year[2022]["unit"], "annual_percent_change")
        for year in (2023, 2024, 2025):
            self.assertIsNone(by_year[year]["value"], year)

    def test_output_is_strict_json(self):
        # json.dumps would emit a bare NaN token for float('nan').
        for record in self.records:
            json.loads(json.dumps(record, allow_nan=False))


class RetryPolicyTests(unittest.TestCase):
    def test_retryable_errors(self):
        for exc in (http_error(429), http_error(503), urllib.error.URLError("dns"), TimeoutError()):
            self.assertTrue(W.is_retryable(exc), exc)

    def test_client_errors_are_not_retried(self):
        for code in (400, 404):
            self.assertFalse(W.is_retryable(http_error(code)), code)

    def _fetch(self, side_effect):
        with mock.patch.object(W.urllib.request, "urlopen", side_effect=side_effect) as urlopen, \
                mock.patch.object(W.time, "sleep") as sleep:
            try:
                W.fetch_weo_xml(["NGA"], "NGDP_RPCH", 2020, 2024, max_retries=3)
            except W.WeoRequestError:
                pass
        return urlopen.call_count, sleep.call_count

    def test_404_fails_fast(self):
        self.assertEqual(self._fetch(http_error(404)), (1, 0))

    def test_timeouts_are_retried_up_to_the_limit(self):
        self.assertEqual(self._fetch(TimeoutError("read timed out")), (3, 2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
