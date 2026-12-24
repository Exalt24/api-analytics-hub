"""The SQLite store: one row per org number, rebuilt from the bulk file and kept current from the change feed."""
from __future__ import annotations

import csv
import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from norway_leads.dedupe import Candidate, Existing, dedupe
from norway_leads.normalize import name_key, phone_digits

COLUMNS = (
    "org_number", "name", "name_key", "org_form", "list", "trade", "trade_match", "mentioned", "industry_code", "industry", "services", "municipality",
    "mobile", "other_phone", "phones", "unreadable_phones", "email", "website", "website_status", "website_evidence", "source_link",
    "lookup_link", "accounts_year", "employees", "has_employees", "vat_registered", "date_checked", "source",
)
#: Set by the deduplication pass, never by a source.
MARKS = ("duplicate_of", "duplicate_reason", "conflict")

_QUOTED = ", ".join(f'"{column}"' for column in COLUMNS)
_PLACEHOLDERS = ", ".join("?" for _ in COLUMNS)


def _table(name: str) -> str:
    others = ", ".join(f'"{column}"' for column in COLUMNS[1:])
    return (f'CREATE TABLE IF NOT EXISTS {name} (org_number TEXT PRIMARY KEY, {others}, '
            "duplicate_of TEXT NOT NULL DEFAULT '', duplicate_reason TEXT NOT NULL DEFAULT '', conflict TEXT NOT NULL DEFAULT '')")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute(_table("records"))
        self.db.execute("CREATE TABLE IF NOT EXISTS existing (org_number TEXT, name_key TEXT, phones TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # meta -----------------------------------------------------------------------------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))

    # records --------------------------------------------------------------------------------------------------------------------------
    def replace_all(self, records: Iterable[dict[str, Any]]) -> int:
        """Replaces every record in one transaction and returns how many rows repeated an org number. A source that fails half way leaves
        the old records as they were. Website check results are carried over for a business whose name did not change."""
        repeated = 0
        with self.db:
            self.db.execute("DROP TABLE IF EXISTS records_new")
            self.db.execute(_table("records_new"))
            insert = f"INSERT OR IGNORE INTO records_new ({_QUOTED}) VALUES ({_PLACEHOLDERS})"
            for record in records:
                repeated += self.db.execute(insert, [record[column] for column in COLUMNS]).rowcount == 0
            self.db.execute(
                "UPDATE records_new SET website = o.website, website_status = o.website_status, website_evidence = o.website_evidence "
                "FROM records o WHERE o.org_number = records_new.org_number AND o.name_key = records_new.name_key "
                "AND records_new.website_status = 'not checked' AND o.website_status NOT IN ('not checked', 'registered')")
            self.db.execute("DROP TABLE records")
            self.db.execute("ALTER TABLE records_new RENAME TO records")
        return repeated

    def upsert(self, record: dict[str, Any]) -> None:
        old = self.db.execute("SELECT name_key, website, website_status, website_evidence FROM records WHERE org_number = ?",
                              (record["org_number"],)).fetchone()
        if (old and record["website_status"] == "not checked" and old["name_key"] == record["name_key"]
                and old["website_status"] not in ("not checked", "registered")):
            record = {**record, "website": old["website"], "website_status": old["website_status"],
                      "website_evidence": old["website_evidence"]}
        self.db.execute(f"INSERT OR REPLACE INTO records ({_QUOTED}) VALUES ({_PLACEHOLDERS})", [record[column] for column in COLUMNS])

    def delete(self, org_number: str) -> int:
        return self.db.execute("DELETE FROM records WHERE org_number = ?", (org_number,)).rowcount

    def set_website(self, org_number: str, website: str, status: str, evidence: str) -> None:
        with self.db:
            self.db.execute("UPDATE records SET website = ?, website_status = ?, website_evidence = ? WHERE org_number = ?",
                            (website, status, evidence, org_number))

    def rows(self, where: str = "1", params: tuple = ()) -> Iterable[sqlite3.Row]:
        return self.db.execute(f"SELECT * FROM records WHERE {where}", params)

    # existing records and deduplication ---------------------------------------------------------------------------------------------
    def load_existing(self, path: Path) -> int:
        """Replaces the existing-records list from a CSV with any of the columns org_number, phone, name (Norwegian headers work too)."""
        aliases = {"org_number": ("org_number", "orgnr", "organisasjonsnummer", "org number"),
                   "phone": ("phone", "mobile", "telefon", "mobil"), "name": ("name", "company", "company name", "navn")}
        with path.open(encoding="utf-8-sig", newline="") as handle:
            sample = handle.readline()
            handle.seek(0)
            reader = csv.DictReader(handle, delimiter=";" if sample.count(";") > sample.count(",") else ",")
            headers = {(header or "").strip().lower(): header for header in reader.fieldnames or []}
            columns = {key: [headers[name] for name in names if name in headers] for key, names in aliases.items()}
            if not any(columns.values()):
                raise ValueError(f"{path.name} has none of the columns org_number, phone or name")
            rows = []
            for row in reader:
                org = "".join(ch for column in columns["org_number"] for ch in (row[column] or "") if ch.isdigit())[:9]
                phones = {digits for column in columns["phone"] if (digits := phone_digits(row[column] or ""))}
                key = next((name_key(row[column]) for column in columns["name"] if (row[column] or "").strip()), "")
                if org or phones or key:
                    rows.append((org, key, " ".join(sorted(phones))))
        with self.db:
            self.db.execute("DELETE FROM existing")
            self.db.executemany("INSERT INTO existing VALUES (?, ?, ?)", rows)
        return len(rows)

    def run_dedupe(self) -> None:
        candidates = [
            Candidate(row["org_number"], row["name_key"], frozenset(row["phones"].split()),
                      (row["accounts_year"] or 0, row["vat_registered"], row["has_employees"], bool(row["mobile"]), bool(row["email"])))
            for row in self.db.execute("SELECT * FROM records")
        ]
        existing = [Existing(row["org_number"], row["name_key"], frozenset(row["phones"].split()))
                    for row in self.db.execute("SELECT * FROM existing")]
        verdicts = dedupe(candidates, existing)
        with self.db:
            self.db.execute("UPDATE records SET duplicate_of = '', duplicate_reason = '', conflict = ''")
            self.db.executemany("UPDATE records SET duplicate_of = ?, duplicate_reason = ?, conflict = ? WHERE org_number = ?",
                                [(v.duplicate_of, v.reason, v.conflict, org) for org, v in verdicts.items()])
