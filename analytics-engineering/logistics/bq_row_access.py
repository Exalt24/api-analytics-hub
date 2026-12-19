"""BigQuery multi tenant check: a row access policy lets each grantee see only its own tenant's rows.

Uses the partitioned events table made by bq_partitioning.py. One account stands in for every tenant here: before the policy a query sees every tenant, with a policy
granting this account only tenant t07 the same query returns t07 rows and nothing else, and dropping the policy brings the other tenants back.
A second Google identity was not used, so "tenant A cannot read tenant B" is shown by the filter on one login, not by two logins.

    python analytics-engineering/logistics/bq_row_access.py --project analytics-hub-aeng-5921 --dataset logi_demo
"""
from __future__ import annotations

import argparse
import json
import os


def main() -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--dataset", default="logi_demo")
    ap.add_argument("--me", required=True, help="the signed in account's email")
    a = ap.parse_args()
    from google.cloud import bigquery as bq
    from google.oauth2.credentials import Credentials
    token = os.environ.get("AE_BQ_ACCESS_TOKEN")
    client = bq.Client(project=a.project, credentials=Credentials(token) if token else None)
    t = f"`{a.project}.{a.dataset}.events_pc`"
    where = "event_ts >= timestamp('2026-12-01')"
    out: dict = {}
    out["before_policy_tenants"] = [r.tenant_id for r in client.query(f"select distinct tenant_id from {t} where {where} order by 1 limit 5").result()]
    client.query(f"create or replace row access policy tenant_t07 on {t} grant to ('user:{a.me}') filter using (tenant_id = 't07')").result()
    out["after_policy_tenants"] = [r.tenant_id for r in client.query(f"select distinct tenant_id from {t} where {where}").result()]
    out["after_policy_rows"] = list(client.query(f"select count(*) c from {t} where {where}").result())[0].c
    client.query(f"drop all row access policies on {t}").result()
    out["after_drop_tenants_seen"] = len(list(client.query(f"select distinct tenant_id from {t} where {where}").result()))
    print(json.dumps(out, indent=2))
    return out


if __name__ == "__main__":
    main()
