#!/usr/bin/env python
"""Load the marts into OpenMetadata with its own connectors, run inside its ingestion container: the Postgres connector for the tables and columns, then the dbt connector for
the model and column descriptions, the tests and the lineage, from the files `dbt build` and `dbt docs generate` wrote.

    docker network connect ae-om_app_net ae-warehouse          # once: lets the ingestion container reach the warehouse
    python analytics-engineering/openmetadata/ingest_warehouse.py

It signs in to the local OpenMetadata, writes a connector config on the fly (the sign-in token goes to the container through stdin, not into any file of this repository) and
runs `metadata ingest -c` in the container named ae-om-ingestion. Prints the connector's own summary.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from glossary import OM, SERVICE  # noqa: E402

DBT_TARGET = HERE.parent / "dbt" / "target"
CONTAINER = "ae-om-ingestion"


def server_config(token: str) -> str:
    return f"""workflowConfig:
  loggerLevel: WARN
  openMetadataServerConfig:
    hostPort: http://ae-om-server:8585/api
    authProvider: openmetadata
    securityConfig:
      jwtToken: {token}
"""


def postgres_config(token: str) -> str:
    return f"""source:
  type: postgres
  serviceName: {SERVICE}
  serviceConnection:
    config:
      type: Postgres
      username: ae
      authType:
        password: ae
      hostPort: ae-warehouse:5432
      database: warehouse
  sourceConfig:
    config:
      type: DatabaseMetadata
      schemaFilterPattern:
        includes:
          - ^analytics$
          - ^raw$
sink:
  type: metadata-rest
  config: {{}}
""" + server_config(token)


def dbt_config(token: str) -> str:
    return f"""source:
  type: dbt
  serviceName: {SERVICE}
  sourceConfig:
    config:
      type: DBT
      dbtConfigSource:
        dbtConfigType: local
        dbtCatalogFilePath: /tmp/dbt/catalog.json
        dbtManifestFilePath: /tmp/dbt/manifest.json
        dbtRunResultsFilePath: /tmp/dbt/run_results.json
      dbtUpdateDescriptions: true
      includeTags: true
sink:
  type: metadata-rest
  config: {{}}
""" + server_config(token)


def run(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=500)


def ingest(name: str, config: str) -> bool:
    path = f"/tmp/{name}.yaml"
    w = run(["docker", "exec", "-i", CONTAINER, "sh", "-c", f"cat > {path}"], stdin=config)
    if w.returncode:
        print(w.stderr)
        return False
    p = run(["docker", "exec", CONTAINER, "metadata", "ingest", "-c", path])
    run(["docker", "exec", CONTAINER, "rm", "-f", path])  # the config holds the token
    print(f"--- metadata ingest ({name}), exit {p.returncode}")
    print("\n".join((p.stdout + p.stderr).splitlines()[-25:]))
    return p.returncode == 0


def main() -> int:
    token = OM().token
    ok = ingest("postgres", postgres_config(token))
    if ok:
        run(["docker", "exec", CONTAINER, "mkdir", "-p", "/tmp/dbt"])
        for f in ("catalog.json", "manifest.json", "run_results.json"):
            r = run(["docker", "cp", str(DBT_TARGET / f), f"{CONTAINER}:/tmp/dbt/{f}"])
            if r.returncode:
                print(r.stderr)
                return 1
        ok = ingest("dbt", dbt_config(token))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
