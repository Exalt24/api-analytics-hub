#!/usr/bin/env python
"""Write the synthetic raw rows of one aquatics company, or check that they still match the committed manifest.

A company is a JSON file in `companies/` (its id and short code, a seed, an as-of day, the business lines it runs, its locations and a few sizes). This script turns
that file into rows for the 16 tables of `schema.py`: a swim school (children, parents, classes in eight week terms, lesson enrolments by level, attendance, family
and school cancellations, a waitlist), lifeguard staffing (guards, certifications with expiry dates, shifts, no shows, unfilled shifts) and pool service (customers,
visits, chemical readings, repeat visits, invoices). The three lines share one customer table and one location table.

Everything is invented and built from a seeded generator: no clock, no network, no real person. Names are plainly synthetic (`Family 0007`, `Child 0012`, `Staff 003`,
`Facility 02`), and a child's record holds a first name, a birth year, a level and the parent's customer id and nothing else. Two runs write the same bytes.

    python analytics-engineering/aquatics/generate_aquatics.py                  # prints row counts per company and table
    python analytics-engineering/aquatics/generate_aquatics.py --check          # exit 1 if a table differs from manifest.json
    python analytics-engineering/aquatics/generate_aquatics.py --write-manifest # after a deliberate change to the generator
    python analytics-engineering/aquatics/generate_aquatics.py --out some/dir   # also write one CSV file per table under some/dir/<company_id>/
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import re
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from schema import CHILD_COLUMNS, LEVELS, LINES, RAW_TABLES  # noqa: E402

COMPANIES = HERE / "companies"
MANIFEST = HERE / "manifest.json"

COMPANY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")  # it becomes part of a schema and a role name, so nothing else may get through
CODE_RE = re.compile(r"^[A-Z]{2,4}$")

TERM_DAYS = 56  # eight weeks
CLASSES_PER_LEVEL = {"water_babies": 2, "tadpole": 2, "minnow": 2, "fish": 1, "stroke": 1, "advanced": 1}
LEVEL_PRICE = {"water_babies": 12000, "tadpole": 14000, "minnow": 15000, "fish": 16000, "stroke": 17000, "advanced": 18000}
LEVEL_AGE = {"water_babies": (2, 4), "tadpole": (4, 6), "minnow": (5, 7), "fish": (6, 9), "stroke": (8, 11), "advanced": (10, 13)}
DEFAULT_SCALE = {"families_per_location": 40, "facility_customers": 6, "service_customers_per_location": 14, "technicians": 3, "guards_per_location": 6,
                 "instructors_per_location": 4, "class_capacity": 6}
GUARD_MAX_SHIFTS_PER_WEEK = 5
SHIFT_START_HOUR, SHIFT_END_HOUR = 9, 17
CERT_DAYS = {"lifeguard": 730, "cpr_aed": 730, "wsi": 730, "cpo": 1825}
#: days left on the certifications placed on a boundary of the status rule (30 and 31, 0 and -1, 90 and 91)
BOUNDARY_DAYS = (30, 31, 0, -1, 90, 91)


class ConfigError(ValueError):
    pass


def validate_config(cfg: dict) -> dict:
    """Check a company file and return it with the default sizes filled in. Raises ConfigError naming the first problem."""
    for key in ("company_id", "code", "name", "seed", "as_of", "history_start", "lines", "locations"):
        if key not in cfg:
            raise ConfigError(f"the company file has no '{key}'")
    if not COMPANY_ID_RE.match(str(cfg["company_id"])):
        raise ConfigError("company_id must be lower case letters, digits and underscores, starting with a letter, at most 31 characters")
    if not CODE_RE.match(str(cfg["code"])):
        raise ConfigError("code must be two to four capital letters")
    unknown = [ln for ln in cfg["lines"] if ln not in LINES]
    if not cfg["lines"] or unknown or len(set(cfg["lines"])) != len(cfg["lines"]):
        raise ConfigError(f"lines must be a non empty list without repeats drawn from {list(LINES)}")
    start, as_of = date.fromisoformat(cfg["history_start"]), date.fromisoformat(cfg["as_of"])
    if start.weekday() != 0:
        raise ConfigError("history_start must be a Monday (terms start on Mondays)")
    if (as_of - start).days < 2 * TERM_DAYS:
        raise ConfigError("the history must cover at least two terms (112 days)")
    if not cfg["locations"]:
        raise ConfigError("a company needs at least one location")
    seen = set()
    for loc in cfg["locations"]:
        lid = str(loc.get("location_id", ""))
        if not lid.startswith(cfg["code"] + "-") or lid in seen or not all(loc.get(k) for k in ("name", "city", "state")):
            raise ConfigError(f"location {lid!r}: its id must start with '{cfg['code']}-', be unique, and the location needs a name, a city and a state")
        seen.add(lid)
    scale = {**DEFAULT_SCALE, **cfg.get("scale", {})}
    bad = [k for k, v in scale.items() if k not in DEFAULT_SCALE or not isinstance(v, int) or isinstance(v, bool) or v < 0]
    if bad:
        raise ConfigError(f"scale values must be whole numbers from zero up, and only these names are known: {sorted(DEFAULT_SCALE)}; bad: {bad}")
    if "pool_service" in cfg["lines"] and scale["technicians"] < 1:
        raise ConfigError("a company with pool service needs at least one technician")
    return {**cfg, "scale": scale}


def load_config(path: Path) -> dict:
    return validate_config(json.loads(Path(path).read_text(encoding="utf-8")))


def all_company_files() -> list[Path]:
    return sorted(COMPANIES.glob("*.json"))


def _rng(cfg: dict, purpose: str) -> random.Random:
    return random.Random(f"{cfg['seed']}:{cfg['company_id']}:{purpose}")


def _month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _cert_dates(rng: random.Random, as_of: date, kind: str) -> tuple[date, date]:
    """Issue and expiry of one certification. Most are comfortably valid, about one in eight expires in the next 30 days, and about one in twelve has lapsed."""
    span = CERT_DAYS[kind]
    r = rng.random()
    if r < 0.80:
        ago = rng.randint(0, span - 31)
    elif r < 0.92:
        ago = rng.randint(span - 30, span - 1)
    else:
        ago = rng.randint(span + 1, span + 70)
    issued = as_of - timedelta(days=ago)
    return issued, issued + timedelta(days=span)


def build(cfg: dict) -> dict[str, list[list]]:
    """Every table of one company as lists of values in the column order of schema.RAW_TABLES, sorted by primary key."""
    cfg = validate_config(cfg)
    cid, code = cfg["company_id"], cfg["code"]
    as_of, start = date.fromisoformat(cfg["as_of"]), date.fromisoformat(cfg["history_start"])
    lines, sc = set(cfg["lines"]), cfg["scale"]
    out: dict[str, list[list]] = {t: [] for t in RAW_TABLES}
    out["companies"].append([cid, cfg["name"], as_of, start])
    locs = [loc["location_id"] for loc in cfg["locations"]]
    for loc in cfg["locations"]:
        out["locations"].append([cid, loc["location_id"], loc["name"], loc["city"], loc["state"]])
    loc_of_idx = {i: lid for i, lid in enumerate(locs)}
    n_terms = (as_of - start).days // TERM_DAYS + 1

    # ---------------------------------------------------------------- customers and pools (shared tables, one per company)
    rng = _rng(cfg, "customers")
    customers: dict[str, dict] = {}
    pools: dict[str, dict] = {}

    def add_customer(cust_id: str, name: str, ctype: str, loc: str) -> None:
        customers[cust_id] = {"id": cust_id, "name": name, "type": ctype, "loc": loc}
        out["customers"].append([cid, cust_id, name, ctype, loc, start - timedelta(days=rng.randint(0, 400))])

    def add_pool(pool_id: str, loc: str, cust: str | None, name: str, line: str, kind: str, rate: int | None) -> None:
        pools[pool_id] = {"id": pool_id, "loc": loc, "cust": cust, "line": line, "kind": kind, "rate": rate}
        out["pools"].append([cid, pool_id, loc, cust, name, line, kind, rate])

    n_pool = 0
    families: list[str] = []
    if "swim_school" in lines:
        seq = 0
        for i, loc in loc_of_idx.items():
            n_pool += 1
            add_pool(f"{code}-P{n_pool:03d}", loc, None, f"School pool {i + 1}", "swim_school", "school", None)
            for _ in range(sc["families_per_location"]):
                seq += 1
                fid = f"{code}-F{seq:04d}"
                add_customer(fid, f"Family {seq:04d}", "family", loc)
                families.append(fid)
    facilities: list[str] = []
    if "lifeguard_staffing" in lines:
        for k in range(1, sc["facility_customers"] + 1):
            fid = f"{code}-B{k:03d}"
            loc = loc_of_idx[(k - 1) % len(locs)]
            add_customer(fid, f"Facility {k:02d}", "facility", loc)
            facilities.append(fid)
            for p in range(1 + (k % 2 == 0)):
                n_pool += 1
                add_pool(f"{code}-P{n_pool:03d}", loc, fid, f"Facility {k:02d} pool {p + 1}", "lifeguard_staffing", "facility", 2800 + 200 * ((k + p) % 5))
    service_customers: list[str] = []
    if "pool_service" in lines:
        seq = 0
        for i, loc in loc_of_idx.items():
            for _ in range(sc["service_customers_per_location"]):
                seq += 1
                commercial = seq % 5 == 0
                sid = f"{code}-S{seq:04d}"
                add_customer(sid, f"{'Business' if commercial else 'Property'} {seq:04d}", "commercial" if commercial else "residential", loc)
                service_customers.append(sid)
                n_pool += 1
                add_pool(f"{code}-P{n_pool:03d}", loc, sid, f"Service pool {seq:04d}", "pool_service", "commercial" if commercial else "residential", 9500 if commercial else 6500)
        # cross selling: about one family in eight also has its home pool serviced
        if "swim_school" in lines:
            for fid in families:
                if rng.random() < 0.125:
                    n_pool += 1
                    add_pool(f"{code}-P{n_pool:03d}", customers[fid]["loc"], fid, f"Home pool of {fid}", "pool_service", "residential", 6500)
                    service_customers.append(fid)

    # ---------------------------------------------------------------- staff and certifications
    rng = _rng(cfg, "staff")
    staff_loc: dict[str, str] = {}
    valid_until: dict[str, date] = {}  # the last day the staff member's defining certification is valid
    guards: dict[str, list[str]] = {l: [] for l in locs}
    instructors: dict[str, list[str]] = {l: [] for l in locs}
    technicians: list[str] = []
    n_staff = n_cert = 0
    pins = [0]

    def add_staff(role: str, loc: str, kinds: tuple[str, ...]) -> str:
        nonlocal n_staff, n_cert
        n_staff += 1
        sid = f"{code}-T{n_staff:03d}"
        out["staff"].append([cid, sid, f"Staff {n_staff:03d}", role, loc, as_of - timedelta(days=rng.randint(200, 1500))])
        staff_loc[sid] = loc
        for kind in kinds:
            n_cert += 1
            issued, expires = _cert_dates(rng, as_of, kind)
            if kind != kinds[0]:  # a person's second certification: one in four sits exactly on a status boundary, so a rule moved by a day changes an answer
                pins[0] += 1
                if pins[0] % 4 == 0:
                    expires = as_of + timedelta(days=BOUNDARY_DAYS[(pins[0] // 4 - 1) % len(BOUNDARY_DAYS)])
                    issued = expires - timedelta(days=CERT_DAYS[kind])
            out["certifications"].append([cid, f"{code}-Q{n_cert:04d}", sid, kind, issued, expires])
            if kind == kinds[0]:
                valid_until[sid] = expires
        return sid

    if "lifeguard_staffing" in lines:
        for loc in locs:
            for _ in range(sc["guards_per_location"]):
                guards[loc].append(add_staff("guard", loc, ("lifeguard", "cpr_aed")))
    if "swim_school" in lines:
        for loc in locs:
            for _ in range(sc["instructors_per_location"]):
                instructors[loc].append(add_staff("instructor", loc, ("wsi", "cpr_aed")))
    if "pool_service" in lines:
        for k in range(sc["technicians"]):
            technicians.append(add_staff("technician", locs[k % len(locs)], ("cpo",)))

    invoices: list[tuple] = []  # (date, line, customer, location, amount, source_ref)

    # ---------------------------------------------------------------- swim school
    if "swim_school" in lines:
        rng = _rng(cfg, "classes")
        classes: dict[str, dict] = {}
        by_slot: dict[tuple, list[str]] = {}
        sessions_of: dict[str, list[tuple]] = {}
        busy: set[tuple] = set()
        school_pool = {p["loc"]: p["id"] for p in pools.values() if p["line"] == "swim_school"}
        n_class = n_session = 0
        for seq in range(1, n_terms + 1):
            tstart = start + timedelta(days=TERM_DAYS * (seq - 1))
            for loc in locs:
                m = 0
                for lvl in LEVELS:
                    for _ in range(CLASSES_PER_LEVEL[lvl]):
                        n_class += 1
                        klass = f"{code}-K{n_class:05d}"
                        weekday = m % 6
                        hour = 9 if weekday == 5 else 16 + (m % 3)
                        pool_instr = instructors[loc]
                        assigned = pool_instr[m % len(pool_instr)] if pool_instr else None
                        classes[klass] = {"id": klass, "loc": loc, "level": lvl, "seq": seq, "cap": sc["class_capacity"], "price": LEVEL_PRICE[lvl], "weekday": weekday,
                                          "hour": hour, "start": tstart, "instr": assigned}
                        by_slot.setdefault((loc, lvl, seq), []).append(klass)
                        out["classes"].append([cid, klass, loc, school_pool[loc], lvl, f"{code}-T{seq:02d}", seq, tstart, weekday, hour, sc["class_capacity"], assigned, LEVEL_PRICE[lvl]])
                        m += 1
                        sessions_of[klass] = []
                        for k in range(8):
                            d = tstart + timedelta(days=weekday + 7 * k)
                            if d > as_of:
                                break
                            n_session += 1
                            sid = f"{code}-N{n_session:05d}"
                            who, status = assigned, "held"
                            if rng.random() < 0.015:
                                status = "cancelled_weather"
                            else:
                                ok = lambda s: s is not None and valid_until[s] >= d and (s, d, hour) not in busy  # noqa: E731
                                if not (ok(assigned) and rng.random() >= 0.05):
                                    subs = [s for s in pool_instr if s != assigned and ok(s)]
                                    who = subs[0] if subs and rng.random() >= 0.35 else None  # a substitute is not always reachable in time
                                    if who is None:
                                        status = "cancelled_no_instructor"
                            if who is not None and status == "held":
                                busy.add((who, d, hour))
                            if status == "cancelled_weather":
                                who = assigned
                            out["class_sessions"].append([cid, sid, klass, d, who, status])
                            sessions_of[klass].append((sid, d, status))

        # children, their terms, enrolments, waitlist and attendance
        rng = _rng(cfg, "children")
        kids: list[dict] = []
        for fid in families:
            for _ in range(rng.choices([1, 2, 3], weights=[55, 35, 10])[0]):
                kids.append({"parent": fid, "loc": customers[fid]["loc"], "join": rng.choices(range(1, max(n_terms - 1, 1) + 1), weights=[n_terms - i for i in range(max(n_terms - 1, 1))])[0],
                             "lvl": rng.randint(0, 3), "prev": None})
        kids.sort(key=lambda k: k["parent"])
        for n, kid in enumerate(kids, 1):
            kid["id"] = f"{code}-C{n:05d}"
        enrolled_n: dict[str, int] = {}
        enrolments: list[dict] = []
        waitlist: list[dict] = []
        for seq in range(1, n_terms + 1):
            tstart = start + timedelta(days=TERM_DAYS * (seq - 1))
            order = list(kids)
            rng.shuffle(order)
            for kid in order:
                if seq < kid["join"]:
                    continue
                if seq == kid["join"]:
                    wants = True
                elif kid["prev"] == "enrolled":
                    wants = rng.random() < 0.78
                    if wants and rng.random() < 0.5:
                        kid["lvl"] = min(kid["lvl"] + 1, len(LEVELS) - 1)
                elif kid["prev"] == "waitlisted":
                    wants = rng.random() < 0.8
                else:
                    wants = rng.random() < 0.15
                if not wants:
                    kid["prev"] = "lapsed"
                    continue
                slot = by_slot[(kid["loc"], LEVELS[kid["lvl"]], seq)]
                room = sorted((enrolled_n.get(k, 0), k) for k in slot if enrolled_n.get(k, 0) < classes[k]["cap"])
                if room:
                    klass = room[0][1]
                    enrolled_n[klass] = enrolled_n.get(klass, 0) + 1
                    enrolments.append({"kid": kid, "class": klass, "seq": seq, "on": max(start, tstart - timedelta(days=rng.randint(1, 14)))})
                    kid["prev"] = "enrolled"
                else:
                    r = rng.random()
                    status = ("waiting" if r < 0.6 else "offered") if seq == n_terms else ("expired" if r < 0.6 else "offered")
                    waitlist.append({"kid": kid, "class": slot[0], "on": max(start, tstart - timedelta(days=rng.randint(1, 20))), "status": status})
                    kid["prev"] = "waitlisted"
        enrolments.sort(key=lambda e: (e["seq"], e["kid"]["id"]))
        rng = _rng(cfg, "attendance")
        n_att = 0
        for n, e in enumerate(enrolments, 1):
            eid = f"{code}-E{n:05d}"
            klass = classes[e["class"]]
            sessions = sessions_of[e["class"]]
            drop_after = rng.randint(3, 6) if rng.random() < 0.06 else None
            status, ended = ("active" if e["seq"] == n_terms else "completed"), None
            if drop_after is not None and drop_after <= len(sessions):
                status, ended = "dropped", sessions[drop_after - 1][1]
            out["enrolments"].append([cid, eid, e["kid"]["id"], e["class"], e["on"], status, ended])
            for sid, d, sstatus in sessions:
                if ended is not None and d > ended:
                    break
                if d < e["on"]:
                    continue
                if sstatus != "held":
                    a = "school_cancelled"
                else:
                    r = rng.random()
                    a = "cancelled_by_family" if r < 0.06 else ("absent" if r < 0.11 else "present")
                n_att += 1
                out["attendance"].append([cid, f"{code}-A{n_att:06d}", eid, sid, a])
            invoices.append((e["on"], "swim_school", e["kid"]["parent"], klass["loc"], klass["price"], eid))
        for n, w in enumerate(sorted(waitlist, key=lambda w: (w["on"], w["kid"]["id"])), 1):
            out["waitlist"].append([cid, f"{code}-W{n:05d}", w["kid"]["id"], w["class"], w["on"], w["status"]])
        for kid in kids:
            lo, hi = LEVEL_AGE[LEVELS[kid["lvl"]]]
            tstart = start + timedelta(days=TERM_DAYS * (kid["join"] - 1))
            out["children"].append([cid, kid["id"], f"Child {int(kid['id'].rsplit('C', 1)[1]):04d}", tstart.year - rng.randint(lo, hi), LEVELS[kid["lvl"]], kid["parent"]])

    # ---------------------------------------------------------------- lifeguard staffing
    if "lifeguard_staffing" in lines:
        rng = _rng(cfg, "shifts")
        staffed = [p for p in pools.values() if p["line"] == "lifeguard_staffing"]
        week_count: dict[tuple, int] = {}
        n_shift = 0
        worked_hours: dict[tuple, int] = {}  # (customer, month) -> hours x rate
        day = start
        while day <= as_of:
            iso = day.isocalendar()
            for loc in locs:
                roster = guards[loc]
                if not roster:
                    continue
                turn = (day - start).days % len(roster)
                order = roster[turn:] + roster[:turn]
                used: set[str] = set()
                for pool in (p for p in staffed if p["loc"] == loc):
                    base = 1 + (int(pool["id"][-3:]) % 2)
                    for _ in range(base + (1 if base == 2 and day.weekday() >= 5 else 0)):
                        pick = None
                        for g in order:
                            if g in used or valid_until[g] < day or week_count.get((g, iso[0], iso[1]), 0) >= GUARD_MAX_SHIFTS_PER_WEEK or rng.random() < 0.10:
                                continue
                            pick = g
                            break
                        n_shift += 1
                        status = "unfilled"
                        if pick is not None:
                            used.add(pick)
                            week_count[(pick, iso[0], iso[1])] = week_count.get((pick, iso[0], iso[1]), 0) + 1
                            status = "no_show" if rng.random() < 0.035 else "worked"
                        out["shifts"].append([cid, f"{code}-H{n_shift:06d}", pool["id"], day, SHIFT_START_HOUR, SHIFT_END_HOUR, pick, status])
                        if status == "worked":
                            key = (pool["cust"], day.strftime("%Y-%m"))
                            worked_hours[key] = worked_hours.get(key, 0) + (SHIFT_END_HOUR - SHIFT_START_HOUR) * pool["rate"]
            day += timedelta(days=1)
        for (cust, month), amount in sorted(worked_hours.items()):
            end = _month_end(date.fromisoformat(month + "-01"))
            if end <= as_of:
                invoices.append((end, "lifeguard_staffing", cust, customers[cust]["loc"], amount, month))

    # ---------------------------------------------------------------- pool service
    if "pool_service" in lines:
        rng = _rng(cfg, "visits")
        serviced = [p for p in pools.values() if p["line"] == "pool_service"]
        visits: list[dict] = []

        def add_visit(pool: dict, d: date, vtype: str, repeat_of: dict | None, index: int) -> dict:
            tech = technicians[index % len(technicians)]
            if rng.random() < 0.03:
                tech = technicians[(index + 1) % len(technicians)]
            v = {"pool": pool, "date": d, "type": vtype, "of": repeat_of, "tech": tech, "min": rng.randint(20, 45) if vtype != "emergency" else rng.randint(60, 120)}
            # one reading per visit; about one scheduled visit in twelve finds the water out of range, and half of those need a second visit
            bad = rng.random() < (0.08 if vtype == "scheduled" else 0.10)
            v["bad"] = bad
            chlorine, ph = rng.randint(12, 28), rng.randint(722, 778)
            if bad:  # one of the four ways the water goes out of range (free chlorine 1.0 to 3.0 ppm, pH 7.2 to 7.8)
                which = rng.randint(0, 3)
                chlorine, ph = (rng.randint(2, 8) if which == 0 else rng.randint(32, 45) if which == 1 else chlorine, rng.randint(690, 715) if which == 2 else rng.randint(785, 800) if which == 3 else ph)
            v["reading"] = (chlorine, ph, rng.randint(80, 120))
            visits.append(v)
            return v

        for idx, pool in enumerate(serviced):
            d = start + timedelta(days=idx % 5)
            while d <= as_of:
                v = add_visit(pool, d, "scheduled", None, idx)
                if v["bad"] and rng.random() < 0.5:
                    again = d + timedelta(days=rng.randint(3, 8))
                    if again <= as_of:
                        add_visit(pool, again, "repeat", v, idx)
                if rng.random() < 0.004:
                    extra = d + timedelta(days=rng.randint(1, 5))
                    if extra <= as_of:
                        add_visit(pool, extra, "emergency", None, idx)
                d += timedelta(days=7)
        visits.sort(key=lambda v: (v["date"], v["pool"]["id"], v["type"]))
        for n, v in enumerate(visits, 1):
            v["id"] = f"{code}-V{n:06d}"
        owed: dict[tuple, int] = {}
        for n, v in enumerate(visits, 1):
            pool = v["pool"]
            out["service_visits"].append([cid, v["id"], pool["id"], pool["cust"], v["tech"], v["date"], v["type"], v["of"]["id"] if v["of"] else None, v["min"]])
            out["chemical_readings"].append([cid, f"{code}-M{n:06d}", v["id"], *v["reading"]])
            price = {"scheduled": pool["rate"], "repeat": 0, "emergency": 2 * pool["rate"]}[v["type"]]
            key = (pool["cust"], v["date"].strftime("%Y-%m"))
            owed[key] = owed.get(key, 0) + price
        for (cust, month), amount in sorted(owed.items()):
            end = _month_end(date.fromisoformat(month + "-01"))
            if end <= as_of:
                invoices.append((end, "pool_service", cust, customers[cust]["loc"], amount, month))

    # ---------------------------------------------------------------- invoices
    rng = _rng(cfg, "invoices")
    invoices.sort(key=lambda i: (i[0], i[1], i[2], i[5]))
    for n, (d, line, cust, loc, amount, ref) in enumerate(invoices, 1):
        r = rng.random()
        out["invoices"].append([cid, f"{code}-I{n:06d}", cust, line, loc, d, amount, "paid" if r < 0.90 else ("open" if r < 0.97 else "void"), ref])

    for table, rows in out.items():
        pk = 0 if table == "companies" else 1  # every other table has company_id first and its own id second
        rows.sort(key=lambda r: str(r[pk]))
        for r in rows:
            assert len(r) == len(RAW_TABLES[table]), table
    assert tuple(c for c, _ in RAW_TABLES["children"]) == CHILD_COLUMNS
    return out


def to_csv(table: str, rows: list[list]) -> str:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([c for c, _ in RAW_TABLES[table]])
    for r in rows:
        w.writerow(["" if v is None else (v.isoformat() if isinstance(v, date) else v) for v in r])
    return buf.getvalue()


def fingerprint(rows_by_table: dict[str, list[list]]) -> dict[str, dict]:
    return {t: {"rows": len(rows), "sha256": hashlib.sha256(to_csv(t, rows).encode("utf-8")).hexdigest()} for t, rows in rows_by_table.items()}


def current_manifest() -> dict:
    return {load_config(p)["company_id"]: fingerprint(build(load_config(p))) for p in all_company_files()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if any table differs from manifest.json")
    ap.add_argument("--write-manifest", action="store_true")
    ap.add_argument("--out", help="also write one CSV file per table under OUT/<company_id>/")
    args = ap.parse_args()
    now = current_manifest()
    if args.check:
        want = json.loads(MANIFEST.read_text(encoding="utf-8"))
        bad = [f"{c}.{t}" for c, tables in now.items() for t, f in tables.items() if want.get(c, {}).get(t) != f] + [c for c in want if c not in now]
        print("the rows match manifest.json" if not bad else "differs: " + ", ".join(bad))
        return 1 if bad else 0
    if args.write_manifest:
        MANIFEST.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for p in all_company_files():
        cfg = load_config(p)
        rows = build(cfg)
        print(cfg["company_id"] + ": " + ", ".join(f"{t} {len(r)}" for t, r in rows.items()))
        if args.out:
            d = Path(args.out) / cfg["company_id"]
            d.mkdir(parents=True, exist_ok=True)
            for t, r in rows.items():
                (d / f"{t}.csv").write_bytes(to_csv(t, r).encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

