"""Orchestration helpers: Asana, Linear and Azure DevOps clients, Asana and Linear webhook receivers, failure to ticket, a spend anomaly throttle and the pipeline gates.

Everything here is written from the vendors' public documentation (docs/vendor-contract/asana, docs/vendor-contract/linear, docs/vendor-contract/azure-devops) and tested against stand-in servers in
app/connectors/asana_fake.py, app/connectors/linear_fake.py and app/connectors/ado_fake.py. docs/orchestration.md says what also ran against a real free Asana account, a real free Linear workspace and
what could not be run (no Azure DevOps organization was made).
"""
