# Runs the logistics_daily DAG end to end with Airflow in Docker: the day's raw deliveries from Postgres, Cloud Storage on the fake-gcs-server
# emulator, Beam on the DirectRunner, then the load into a real BigQuery project and the health check.
# Usage (from analytics-engineering/logistics):  powershell -File gcp/run_dag.ps1 -Project <bigquery project> [-Day 2026-12-19]
# Needs: gcloud signed in, and the operational Postgres on LOGI_DSN as seen from a container (default host.docker.internal:5452).
param([Parameter(Mandatory)][string]$Project, [string]$Day = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd"),
      [string]$Dsn = "postgresql://postgres:pw@host.docker.internal:5452/logi", [string]$Dataset = "logi_dag", [string]$SlackUrl = "")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..").Path
docker build -f "$root\gcp\Dockerfile.dev" -t ae-gcp-dev "$root\gcp" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "image build failed" }
$env:AE_BQ_ACCESS_TOKEN = (gcloud auth print-access-token)
# clear what an interrupted run left behind
foreach ($c in "ae-dag-run", "ae-fake-gcs") { if (docker ps -aq -f "name=^$c$") { docker rm -f $c | Out-Null } }
if (docker network ls -q -f "name=^ae-gcp-net$") { docker network rm ae-gcp-net | Out-Null }
docker network create ae-gcp-net | Out-Null
try {
  docker run -d --name ae-fake-gcs --network ae-gcp-net fsouza/fake-gcs-server:latest -scheme http -port 4443 -public-host ae-fake-gcs:4443 | Out-Null
  Start-Sleep 3
  $env:MSYS_NO_PATHCONV = "1"
  # the token is passed by name, so it never appears on a command line
  docker run --rm --name ae-dag-run --network ae-gcp-net -e SLACK_WEBHOOK_URL=$SlackUrl -v "${root}:/work" -v "${root}\..\alerts:/alerts" -w /work/gcp -e STORAGE_EMULATOR_HOST=http://ae-fake-gcs:4443 `
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/work:/work/gcp -e BEAM_PYTHON=/opt/beam/bin/python -e AIRFLOW__CORE__LOAD_EXAMPLES=False `
    -e AIRFLOW__CORE__DAGS_FOLDER=/work/gcp/airflow_dag.py -e LOGI_DSN=$Dsn -e GCP_PROJECT=$Project -e BQ_DATASET=$Dataset -e AE_BQ_ACCESS_TOKEN `
    -e LANDING_BUCKET=logistics-landing ae-gcp-dev bash /work/gcp/run_dag.sh $Day
  $code = $LASTEXITCODE
} finally {
  docker rm -f ae-dag-run ae-fake-gcs 2>$null | Out-Null
  docker network rm ae-gcp-net 2>$null | Out-Null
}
exit $code
