#!/usr/bin/env python3
"""
new_carriers.py

Pull motor carriers newly added to FMCSA's Company Census File, tag each one
by fleet size and sales motion, and estimate its new entrant safety audit
window. Writes a CSV you can load into Clay, a CRM or a sheet.

Data source: FMCSA Company Census File on the DOT Open Data Portal
(dataset az4n-8mr2, https://data.transportation.gov/d/az4n-8mr2).
No API key is needed. For a higher rate limit, create a free app token at
https://data.transportation.gov/profile/edit/developer_settings and set it:

    export SODA_APP_TOKEN=your_token

Usage:
    python3 new_carriers.py                         # carriers added since yesterday
    python3 new_carriers.py --days 7                # last 7 days
    python3 new_carriers.py --days 7 --min-drivers 2 --states CA,NV,AZ
    python3 new_carriers.py --interstate-only --out ca_new.csv
    python3 new_carriers.py --include-contacts      # adds email and phone columns

Notes:
- Uses only the Python standard library (Python 3.8+).
- Contact fields are off by default. Many new carriers are one-person
  businesses, so the census email and phone are often personal. Follow
  CAN-SPAM for email, and get consent before calling or texting cell
  phones (TCPA). Keep the file out of shared or public folders.
- Audit timing: FMCSA performs a safety audit on new interstate carriers
  within 12 months for property carriers and within 120 days for passenger
  carriers (49 CFR Part 385). The script estimates the deadline from the
  date the carrier was added and leaves it blank for intrastate carriers.
"""

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

ENDPOINT = "https://data.transportation.gov/resource/az4n-8mr2.json"
PAGE_SIZE = 50000  # SODA maximum rows per request

# Fleet size tiers (by driver count, falling back to power units).
# (upper bound inclusive, tier name, motion). Adjust to Foley's real routing.
TIERS = [
    (1, "Owner-operator", "Self-serve"),
    (10, "Small fleet (2 to 10)", "Self-serve"),
    (100, "Mid-size (11 to 100)", "Sales"),
    (10**9, "Large (101+)", "Sales"),
]

# Suggested outreach window for audit prep, in months after the add date.
PROPERTY_AUDIT_MONTHS = 12
PROPERTY_OUTREACH_START_MONTHS = 6
PROPERTY_OUTREACH_END_MONTHS = 9
PASSENGER_AUDIT_DAYS = 120

OPERATION_LABELS = {
    "A": "Interstate",
    "B": "Intrastate hazmat",
    "C": "Intrastate non-hazmat",
}

BASE_FIELDS = [
    "dot_number", "legal_name", "dba_name", "add_date", "status_code",
    "carrier_operation", "classdef", "hm_ind", "power_units", "truck_units",
    "bus_units", "total_drivers", "total_cdl", "phy_city", "phy_state",
    "phy_zip", "docket1prefix", "docket1",
]
CONTACT_FIELDS = ["company_officer_1", "email_address", "phone", "cell_phone"]


def to_int(value):
    """Census counts are stored as text; return an int or None."""
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def parse_census_date(value):
    """Census dates look like '20261206' or '20261206 0000'."""
    if not value:
        return None
    digits = str(value).strip()[:8]
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


def add_months(d, months):
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    # Clamp the day to the last day of the target month.
    next_month = date(year + (month == 12), (month % 12) + 1, 1)
    last_day = (next_month - timedelta(days=1)).day
    return date(year, month, min(d.day, last_day))


def fleet_tier(drivers, power_units):
    size = drivers if drivers else power_units
    if not size:
        return "Unknown", "Review", None
    for upper, name, motion in TIERS:
        if size <= upper:
            return name, motion, size
    return TIERS[-1][1], TIERS[-1][2], size


# Self-reported MCS-150 counts are sometimes wrong (for example, 600 drivers
# and 2 trucks). Hold records for review when one count is at least
# COUNT_CHECK_RATIO times the other and the larger count is at least
# COUNT_CHECK_MIN, instead of routing them to sales.
COUNT_CHECK_RATIO = 10
COUNT_CHECK_MIN = 50


def counts_look_wrong(drivers, power_units):
    if not drivers or not power_units:
        return False
    high, low = max(drivers, power_units), min(drivers, power_units)
    return high >= COUNT_CHECK_MIN and high >= COUNT_CHECK_RATIO * low


def is_passenger(record):
    bus_units = to_int(record.get("bus_units")) or 0
    classdef = (record.get("classdef") or "").upper()
    return bus_units > 0 or "PASSENGER" in classdef


def fetch(where, select, app_token=None, retries=3):
    """Fetch every matching row from the census, page by page."""
    rows, offset = [], 0
    headers = {"Accept": "application/json"}
    if app_token:
        headers["X-App-Token"] = app_token
    while True:
        params = {
            "$select": ",".join(select),
            "$where": where,
            "$order": "dot_number",
            "$limit": PAGE_SIZE,
            "$offset": offset,
        }
        url = ENDPOINT + "?" + urllib.parse.urlencode(params)
        for attempt in range(1, retries + 1):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=60) as resp:
                    page = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as err:
                body = err.read().decode("utf-8", "replace")[:300]
                if err.code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(5 * attempt)
                    continue
                sys.exit(f"Request failed ({err.code}): {body}")
            except urllib.error.URLError as err:
                if attempt < retries:
                    time.sleep(5 * attempt)
                    continue
                sys.exit(f"Could not reach the DOT data portal: {err.reason}")
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def build_where(since, status, interstate_only, states):
    clauses = [f"add_date >= '{since:%Y%m%d}'"]
    if status:
        clauses.append(f"status_code = '{status}'")
    if interstate_only:
        clauses.append("carrier_operation = 'A'")
    if states:
        quoted = ",".join(f"'{s}'" for s in states)
        clauses.append(f"phy_state in({quoted})")
    return " AND ".join(clauses)


def load_input(path):
    """Read records saved earlier as JSON (a list of objects) or CSV."""
    with open(path, encoding="utf-8") as f:
        if path.lower().endswith(".json"):
            return json.load(f)
        return list(csv.DictReader(f))


def filter_local(records, since, status, interstate_only, states):
    """Apply the same filters the API query uses, for records read from a file."""
    since_text = f"{since:%Y%m%d}"
    kept = []
    for r in records:
        if (r.get("add_date") or "")[:8] < since_text:
            continue
        if status and r.get("status_code") != status:
            continue
        if interstate_only and r.get("carrier_operation") != "A":
            continue
        if states and (r.get("phy_state") or "").upper() not in states:
            continue
        kept.append(r)
    return kept


def enrich(record, include_contacts):
    added = parse_census_date(record.get("add_date"))
    drivers = to_int(record.get("total_drivers"))
    units = to_int(record.get("power_units"))
    tier, motion, size = fleet_tier(drivers, units)
    count_flag = counts_look_wrong(drivers, units)
    if count_flag:
        tier, motion = "Check counts", "Review"
    passenger = is_passenger(record)

    # The New Entrant Safety Assurance Program covers carriers starting
    # interstate operations, so only estimate audit timing for those.
    interstate = record.get("carrier_operation") == "A"
    audit_by = outreach_start = outreach_end = None
    if added and interstate:
        if passenger:
            audit_by = added + timedelta(days=PASSENGER_AUDIT_DAYS)
            outreach_start, outreach_end = added, added + timedelta(days=60)
        else:
            audit_by = add_months(added, PROPERTY_AUDIT_MONTHS)
            outreach_start = add_months(added, PROPERTY_OUTREACH_START_MONTHS)
            outreach_end = add_months(added, PROPERTY_OUTREACH_END_MONTHS)

    prefix, docket = record.get("docket1prefix"), record.get("docket1")
    row = {
        "usdot_number": record.get("dot_number"),
        "legal_name": record.get("legal_name"),
        "dba_name": record.get("dba_name"),
        "added_date": added.isoformat() if added else "",
        "fleet_tier": tier,
        "motion": motion,
        "fleet_size_used": size if size is not None else "",
        "total_drivers": drivers if drivers is not None else "",
        "power_units": units if units is not None else "",
        "cdl_drivers": "" if to_int(record.get("total_cdl")) is None else to_int(record.get("total_cdl")),
        "data_check": "Driver and truck counts don't match; verify before routing" if count_flag else "",
        "operation": OPERATION_LABELS.get(record.get("carrier_operation"), record.get("carrier_operation") or ""),
        "classification": record.get("classdef") or "",
        "hazmat": "Y" if record.get("hm_ind") == "Y" else "N",
        "passenger_carrier": "Y" if passenger else "N",
        "docket": f"{prefix}{docket}" if prefix and docket else "",
        "city": record.get("phy_city"),
        "state": record.get("phy_state"),
        "zip": record.get("phy_zip"),
        "est_safety_audit_by": audit_by.isoformat() if audit_by else "",
        "outreach_window_start": outreach_start.isoformat() if outreach_start else "",
        "outreach_window_end": outreach_end.isoformat() if outreach_end else "",
        "safer_snapshot": (
            "https://safer.fmcsa.dot.gov/query.asp?searchtype=ANY&query_type=queryCarrierSnapshot"
            f"&query_param=USDOT&query_string={record.get('dot_number')}"
        ),
    }
    if include_contacts:
        row.update({
            "company_officer": record.get("company_officer_1") or "",
            "email": record.get("email_address") or "",
            "phone": record.get("phone") or "",
            "cell_phone": record.get("cell_phone") or "",
        })
    return row


def in_range(value, low, high):
    if value is None or value == "":
        return low is None
    if low is not None and value < low:
        return False
    if high is not None and value > high:
        return False
    return True


TIER_ORDER = {name: i for i, (_, name, _) in enumerate(reversed(TIERS))}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pull new FMCSA carriers and tag them for outreach.")
    parser.add_argument("--days", type=int, default=1, help="Look back this many days (default 1).")
    parser.add_argument("--since", help="Start date YYYY-MM-DD (overrides --days).")
    parser.add_argument("--status", default="A", help="Census status: A active, I inactive, P pending. Use '' for all.")
    parser.add_argument("--states", help="Comma-separated state codes, e.g. CA,NV,AZ.")
    parser.add_argument("--interstate-only", action="store_true", help="Only interstate carriers.")
    parser.add_argument("--min-drivers", type=int)
    parser.add_argument("--max-drivers", type=int)
    parser.add_argument("--min-units", type=int)
    parser.add_argument("--max-units", type=int)
    parser.add_argument("--include-contacts", action="store_true", help="Add officer, email and phone columns.")
    parser.add_argument("--out", help="Output CSV path (default new_carriers_<date>.csv).")
    parser.add_argument("--input", help="Read records from a saved JSON or CSV file instead of the API.")
    args = parser.parse_args(argv)

    since = (datetime.strptime(args.since, "%Y-%m-%d").date()
             if args.since else date.today() - timedelta(days=args.days))
    states = [s.strip().upper() for s in args.states.split(",")] if args.states else None
    select = BASE_FIELDS + (CONTACT_FIELDS if args.include_contacts else [])
    where = build_where(since, args.status, args.interstate_only, states)

    if args.input:
        print(f"Reading {args.input} for carriers added since {since:%Y-%m-%d}...")
        records = filter_local(load_input(args.input), since, args.status,
                               args.interstate_only, states)
    else:
        print(f"Querying FMCSA census for carriers added since {since:%Y-%m-%d}...")
        records = fetch(where, select, os.environ.get("SODA_APP_TOKEN"))
    rows = [enrich(r, args.include_contacts) for r in records]
    rows = [
        r for r in rows
        if in_range(r["total_drivers"], args.min_drivers, args.max_drivers)
        and in_range(r["power_units"], args.min_units, args.max_units)
    ]
    rows.sort(key=lambda r: (TIER_ORDER.get(r["fleet_tier"], 99),
                             -(r["fleet_size_used"] or 0), r["added_date"]))

    out = args.out or f"new_carriers_{date.today():%Y-%m-%d}.csv"
    if rows:
        with open(out, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    print(f"{len(records)} carriers pulled, {len(rows)} after filters.")
    counts = {}
    for r in rows:
        counts[(r["fleet_tier"], r["motion"])] = counts.get((r["fleet_tier"], r["motion"]), 0) + 1
    for (tier, motion), n in sorted(counts.items(), key=lambda kv: TIER_ORDER.get(kv[0][0], 99)):
        print(f"  {tier:<24} {motion:<11} {n}")
    if rows:
        print(f"Saved to {out}")
    else:
        print("No carriers matched; no file written.")


if __name__ == "__main__":
    main()
