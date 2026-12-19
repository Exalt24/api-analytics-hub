# One image for the receiver and the loader; the manifest picks the command. Build context is analytics-engineering/logistics.
FROM python:3.12-slim
RUN useradd --uid 10001 --no-create-home app && pip install --no-cache-dir psycopg2-binary google-cloud-bigquery
WORKDIR /app
COPY common.py sinks.py pg_to_bq.py webhook_receiver.py ./
USER 10001
