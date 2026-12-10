"""Offline tests for new_carriers.py.

The API call is replaced with a fake that returns fictional records, so the
tests run without network access:

    python3 -m unittest discover -s tests -v
"""

import csv
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import new_carriers as nc  # noqa: E402

# Fictional carriers that cover each path through the script.
FIXTURE = [
    {"dot_number": "4000001", "legal_name": "ACME HAULING LLC", "add_date": "20261206",
     "status_code": "A", "carrier_operation": "A", "classdef": "AUTHORIZED FOR HIRE",
     "hm_ind": "N", "power_units": "1", "total_drivers": "1", "total_cdl": "1",
     "phy_city": "FRESNO", "phy_state": "CA", "phy_zip": "93701",
     "docket1prefix": "MC", "docket1": "1700001", "email_address": "owner@example.com"},
    {"dot_number": "4000002", "legal_name": "BLUE RIDGE FREIGHT INC", "add_date": "20261205",
     "status_code": "A", "carrier_operation": "A", "classdef": "AUTHORIZED FOR HIRE",
     "hm_ind": "Y", "power_units": "14", "total_drivers": "16", "total_cdl": "16",
     "phy_city": "RENO", "phy_state": "NV", "phy_zip": "89501"},
    {"dot_number": "4000003", "legal_name": "CITY OF SOMEWHERE", "add_date": "20261205",
     "status_code": "A", "carrier_operation": "C", "classdef": "LOCAL GOVERNMENT",
     "hm_ind": "N", "power_units": "150", "total_drivers": "220", "total_cdl": "200",
     "phy_state": "OH"},
    {"dot_number": "4000004", "legal_name": "PRAIRIE BUS LINES", "add_date": "20261130",
     "status_code": "A", "carrier_operation": "A", "classdef": "AUTHORIZED FOR HIRE;PASSENGER",
     "hm_ind": "N", "power_units": "0", "bus_units": "4", "total_drivers": "5",
     "phy_state": "TX"},
    {"dot_number": "4000005", "legal_name": "NO COUNT CO", "add_date": "20261201",
     "status_code": "A", "carrier_operation": "B", "hm_ind": "N",
     "power_units": "", "total_drivers": "", "phy_state": "FL"},
    {"dot_number": "4000006", "legal_name": "MISMATCH TRANSPORT", "add_date": "20261204",
     "status_code": "A", "carrier_operation": "A", "classdef": "PRIVATE PROPERTY",
     "hm_ind": "N", "power_units": "2", "total_drivers": "600", "phy_state": "GA"},
]


class NewCarriersTest(unittest.TestCase):
    def setUp(self):
        self.captured = {}

        def fake_fetch(where, select, app_token=None, retries=3):
            self.captured["where"] = where
            self.captured["select"] = select
            return [dict(r) for r in FIXTURE]

        self._real_fetch = nc.fetch
        nc.fetch = fake_fetch
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        nc.fetch = self._real_fetch
        self._tmp.cleanup()

    def run_main(self, *args):
        out = os.path.join(self._tmp.name, "out.csv")
        nc.main(list(args) + ["--out", out])
        if not os.path.exists(out):
            return {}
        with open(out, newline="", encoding="utf-8") as f:
            return {r["usdot_number"]: r for r in csv.DictReader(f)}

    # Query building

    def test_default_query(self):
        self.run_main("--since", "2026-12-01")
        self.assertEqual(self.captured["where"],
                         "add_date >= '20261201' AND status_code = 'A'")

    def test_filtered_query(self):
        self.run_main("--since", "2026-12-01", "--states", "ca, nv", "--interstate-only")
        where = self.captured["where"]
        self.assertIn("carrier_operation = 'A'", where)
        self.assertIn("phy_state in('CA','NV')", where)

    # Contact data stays off unless asked for

    def test_contacts_off_by_default(self):
        rows = self.run_main("--since", "2026-12-01")
        self.assertNotIn("email_address", self.captured["select"])
        self.assertNotIn("email", next(iter(rows.values())))

    def test_contacts_when_requested(self):
        rows = self.run_main("--since", "2026-12-01", "--include-contacts")
        self.assertIn("email_address", self.captured["select"])
        self.assertEqual(rows["4000001"]["email"], "owner@example.com")

    # Tiers and routing

    def test_fleet_tiers(self):
        rows = self.run_main("--since", "2026-12-01")
        self.assertEqual(rows["4000001"]["fleet_tier"], "Owner-operator")
        self.assertEqual(rows["4000001"]["motion"], "Self-serve")
        self.assertEqual(rows["4000002"]["fleet_tier"], "Mid-size (11 to 100)")
        self.assertEqual(rows["4000002"]["motion"], "Sales")
        self.assertEqual(rows["4000003"]["fleet_tier"], "Large (101+)")

    def test_missing_counts_go_to_review(self):
        rows = self.run_main("--since", "2026-12-01")
        self.assertEqual(rows["4000005"]["fleet_tier"], "Unknown")
        self.assertEqual(rows["4000005"]["motion"], "Review")

    def test_mismatched_counts_go_to_review_not_sales(self):
        rows = self.run_main("--since", "2026-12-01")
        self.assertEqual(rows["4000006"]["fleet_tier"], "Check counts")
        self.assertEqual(rows["4000006"]["motion"], "Review")
        self.assertTrue(rows["4000006"]["data_check"])

    # Safety audit timing

    def test_property_carrier_audit_window(self):
        rows = self.run_main("--since", "2026-12-01")
        r = rows["4000001"]
        self.assertEqual(r["est_safety_audit_by"], "2027-12-06")
        self.assertEqual(r["outreach_window_start"], "2027-06-06")
        self.assertEqual(r["outreach_window_end"], "2027-09-06")

    def test_passenger_carrier_audit_window(self):
        rows = self.run_main("--since", "2026-11-01")
        r = rows["4000004"]
        self.assertEqual(r["passenger_carrier"], "Y")
        self.assertEqual(r["est_safety_audit_by"], "2027-03-30")
        self.assertEqual(r["outreach_window_start"], "2026-11-30")
        self.assertEqual(r["outreach_window_end"], "2027-01-29")

    def test_no_audit_window_for_intrastate(self):
        rows = self.run_main("--since", "2026-12-01")
        self.assertEqual(rows["4000003"]["est_safety_audit_by"], "")
        self.assertEqual(rows["4000005"]["est_safety_audit_by"], "")

    # Filters applied after the pull

    def test_min_drivers_filter(self):
        rows = self.run_main("--since", "2026-12-01", "--min-drivers", "2")
        self.assertNotIn("4000001", rows)
        self.assertNotIn("4000005", rows)
        self.assertIn("4000002", rows)

    # Date math

    def test_add_months_clamps_to_month_end(self):
        self.assertEqual(nc.add_months(date(2026, 8, 31), 6), date(2027, 2, 28))
        self.assertEqual(nc.add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(nc.add_months(date(2026, 12, 6), 12), date(2027, 12, 6))

    # Already-routed carriers (--seen)

    def seen_path(self):
        return os.path.join(self._tmp.name, "routed.csv")

    def test_first_run_creates_seen_file(self):
        rows = self.run_main("--since", "2026-11-01", "--seen", self.seen_path())
        with open(self.seen_path(), newline="", encoding="utf-8") as f:
            seen = {r["usdot_number"] for r in csv.DictReader(f)}
        self.assertEqual(seen, set(rows))
        self.assertEqual(len(seen), len(FIXTURE))

    def test_repeat_run_returns_only_new_carriers(self):
        self.run_main("--since", "2026-11-01", "--seen", self.seen_path())
        late = {"dot_number": "4000007", "legal_name": "LATE ARRIVAL LLC", "add_date": "20261205",
                "status_code": "A", "carrier_operation": "A", "classdef": "AUTHORIZED FOR HIRE",
                "hm_ind": "N", "power_units": "3", "total_drivers": "3", "phy_state": "AZ"}
        FIXTURE.append(late)
        try:
            rows = self.run_main("--since", "2026-11-01", "--seen", self.seen_path())
        finally:
            FIXTURE.remove(late)
        self.assertEqual(set(rows), {"4000007"})

    def test_nothing_new_overwrites_old_output(self):
        self.run_main("--since", "2026-11-01", "--seen", self.seen_path())
        rows = self.run_main("--since", "2026-11-01", "--seen", self.seen_path())
        self.assertEqual(rows, {})  # header only, not the first run's rows

    def test_filtered_out_carriers_are_not_marked_routed(self):
        self.run_main("--since", "2026-11-01", "--min-drivers", "2", "--seen", self.seen_path())
        rows = self.run_main("--since", "2026-11-01", "--seen", self.seen_path())
        self.assertIn("4000001", rows)  # one driver, filtered out on the first run

    def test_bad_seen_file_stops_instead_of_guessing(self):
        with open(self.seen_path(), "w", encoding="utf-8") as f:
            f.write("dot,when\n4000001,2026-12-01\n")
        with self.assertRaises(SystemExit):
            self.run_main("--since", "2026-11-01", "--seen", self.seen_path())

    def test_default_lookback_is_ten_days(self):
        self.assertEqual(nc.DEFAULT_LOOKBACK_DAYS, 10)
        self.run_main()
        expected = date.fromordinal(date.today().toordinal() - 10)
        self.assertEqual(self.captured["where"],
                         f"add_date >= '{expected:%Y%m%d}' AND status_code = 'A'")


if __name__ == "__main__":
    unittest.main()
