#!/usr/bin/env python3
"""Unit tests for the shared rules in scripts/observatory_definitions.py.

These functions feed both the offline rebuild and the static contract checks,
so a silent change here would shift every bloc aggregate on the dashboard.

Usage:
    python scripts/test_observatory_definitions.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import observatory_definitions as D  # noqa: E402


class AnalyticalBlocTests(unittest.TestCase):
    def test_aes_members_are_ecowas_before_the_treaty_year(self):
        for iso3 in sorted(D.AES_MEMBERS):
            self.assertEqual(
                D.analytical_bloc(iso3, 2023),
                ("ECOWAS", "analytical_ecowas_before_aes_cohort"),
            )

    def test_aes_members_switch_in_2024(self):
        # The treaty (6 Jul 2024) precedes 31 Dec 2024, so 2024 is AES.
        for iso3 in sorted(D.AES_MEMBERS):
            self.assertEqual(
                D.analytical_bloc(iso3, 2024),
                ("AES", "analytical_aes_cohort_from_2024_07_06"),
            )
            self.assertEqual(D.analytical_bloc(iso3, D.END_YEAR + 1)[0], "AES")

    def test_other_members_are_backcast(self):
        for year in (D.START_YEAR, 2010, D.END_YEAR):
            self.assertEqual(D.analytical_bloc("NGA", year), ("ECOWAS", "current_member_backcast"))
            self.assertEqual(D.analytical_bloc("CMR", year), ("CEMAC", "current_member_backcast"))

    def test_unknown_country_raises(self):
        with self.assertRaises(KeyError):
            D.analytical_bloc("FRA", 2020)

    def test_aes_members_match_country_table(self):
        current_aes = {c for c, (_, _, bloc) in D.COUNTRIES.items() if bloc == "AES"}
        self.assertEqual(current_aes, D.AES_MEMBERS)


class BlocMembersTests(unittest.TestCase):
    def test_every_country_in_exactly_one_bloc_each_year(self):
        for year in (D.START_YEAR, 2023, 2024, D.END_YEAR):
            seen = []
            for bloc in D.BLOC_NAMES:
                seen.extend(D.bloc_members(bloc, year))
            self.assertEqual(sorted(seen), sorted(D.COUNTRIES), year)

    def test_bloc_sizes_before_and_after_aes(self):
        self.assertEqual(len(D.bloc_members("CEMAC", 2023)), 6)
        self.assertEqual(len(D.bloc_members("ECOWAS", 2023)), 15)
        self.assertEqual(D.bloc_members("AES", 2023), [])
        self.assertEqual(len(D.bloc_members("ECOWAS", 2024)), 12)
        self.assertEqual(D.bloc_members("AES", 2024), ["BFA", "MLI", "NER"])

    def test_members_are_sorted(self):
        members = D.bloc_members("ECOWAS", 2010)
        self.assertEqual(members, sorted(members))


class PerMillionTests(unittest.TestCase):
    def test_basic_rate(self):
        self.assertEqual(D.per_million(50, 25.0), 2.0)

    def test_zero_count_is_kept(self):
        self.assertEqual(D.per_million(0, 10.0), 0.0)

    def test_nulls_and_bad_population_propagate_as_none(self):
        self.assertIsNone(D.per_million(None, 10.0))
        self.assertIsNone(D.per_million(5, None))
        self.assertIsNone(D.per_million(5, 0))
        self.assertIsNone(D.per_million(5, -1.0))


class HhiTests(unittest.TestCase):
    def test_single_partner_is_fully_concentrated(self):
        self.assertEqual(D.hhi([42.0]), 1.0)

    def test_equal_shares(self):
        self.assertAlmostEqual(D.hhi([1, 1, 1, 1]), 0.25, places=15)

    def test_ignores_null_zero_and_negative_values(self):
        self.assertEqual(D.hhi([3, None, 0, -5, 1]), D.hhi([3, 1]))
        self.assertAlmostEqual(D.hhi([3, 1]), 0.625, places=15)

    def test_empty_or_all_zero_returns_none(self):
        self.assertIsNone(D.hhi([]))
        self.assertIsNone(D.hhi([0, None, -1]))

    def test_order_independent(self):
        vals = [1e9, 3.3, 7e5, 0.1, 12345.678]
        self.assertEqual(D.hhi(vals), D.hhi(list(reversed(vals))))


class FsumTests(unittest.TestCase):
    def test_exact_rounding(self):
        self.assertEqual(D.fsum([0.1] * 10), 1.0)
        self.assertEqual(D.fsum([1e16, 1.0, -1e16]), 1.0)


class FsiPillarTests(unittest.TestCase):
    def test_pillars_cover_every_indicator_once(self):
        indicators = [code for codes in D.FSI_PILLARS.values() for code in codes]
        self.assertEqual(len(indicators), len(set(indicators)))
        self.assertEqual(set(indicators), set(D.FSI_COLUMNS) - {"TOTAL"})


class CounterpartRolesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roles = D.load_counterpart_roles()

    def test_world_code_has_world_role(self):
        self.assertEqual(self.roles[D.IMTS_WORLD_CODE]["role"], "world")

    def test_only_one_world_row(self):
        worlds = [c for c, r in self.roles.items() if r["role"] == "world"]
        self.assertEqual(worlds, [D.IMTS_WORLD_CODE])

    def test_roles_use_documented_vocabulary(self):
        allowed = {"world", "named_partner", "aggregate", "unallocated"}
        self.assertLessEqual({r["role"] for r in self.roles.values()}, allowed)

    def test_observatory_countries_are_named_partners(self):
        for iso3 in D.COUNTRIES:
            self.assertEqual(self.roles[iso3]["role"], "named_partner", iso3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
