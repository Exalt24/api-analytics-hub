# Runs the GCP tests in Docker: the fake-gcs-server emulator for Cloud Storage, Beam in one virtualenv, Airflow in the other.
# Usage (from analytics-engineering/logistics):  powershell -File gcp/run_dev.ps1
# Builds the image once, starts the emulator on its own network, runs both test groups, then removes the container and the network.
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..").Path
docker build -f "$root\gcp\Dockerfile.dev" -t ae-gcp-dev "$root\gcp" | Out-Null
docker network create ae-gcp-net | Out-Null
try {
  docker run -d --name ae-fake-gcs --network ae-gcp-net fsouza/fake-gcs-server:latest -scheme http -port 4443 -public-host ae-fake-gcs:4443 | Out-Null
  Start-Sleep 3
  $env:MSYS_NO_PATHCONV = "1"
  docker run --rm --network ae-gcp-net -v "${root}:/work" -w /work/gcp -e STORAGE_EMULATOR_HOST=http://ae-fake-gcs:4443 -e PYTHONDONTWRITEBYTECODE=1 ae-gcp-dev /opt/beam/bin/python -m pytest test_gcp.py -q -p no:cacheprovider
  $beam = $LASTEXITCODE
  docker run --rm -v "${root}:/work" -w /work/gcp -e PYTHONDONTWRITEBYTECODE=1 -e AIRFLOW__CORE__LOAD_EXAMPLES=False -e AIRFLOW__CORE__UNIT_TEST_MODE=True ae-gcp-dev /opt/af/bin/python -m pytest test_gcp.py -q -p no:cacheprovider -k "dag or airflow"
  $af = $LASTEXITCODE
} finally {
  docker rm -f ae-fake-gcs 2>$null | Out-Null
  docker network rm ae-gcp-net 2>$null | Out-Null
}
exit ([int]($beam -ne 0 -or $af -ne 0))
