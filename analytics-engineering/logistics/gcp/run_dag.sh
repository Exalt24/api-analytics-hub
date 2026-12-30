#!/usr/bin/env bash
# Runs inside the image run_dag.ps1 builds: makes the landing bucket on the emulator, sets up Airflow's own database and runs the DAG for one day.
set -euo pipefail
/opt/af/bin/python -c 'import os; from google.cloud import storage; storage.Client().create_bucket(os.environ["LANDING_BUCKET"])'
/opt/af/bin/airflow db migrate > /dev/null
# with no webhook given, the health alerts go to the local Slack stand-in and are printed after the run
if [ -z "${SLACK_WEBHOOK_URL:-}" ]; then
  /opt/af/bin/python /alerts/fake_slack.py --port 9099 --log /tmp/slack_posts.jsonl > /dev/null &
  export SLACK_WEBHOOK_URL=http://127.0.0.1:9099/services/T000/B000/XXXX
fi
/opt/af/bin/airflow dags test logistics_daily "$1"
if [ -f /tmp/slack_posts.jsonl ]; then echo "posted to the Slack stand-in:"; cat /tmp/slack_posts.jsonl; fi
