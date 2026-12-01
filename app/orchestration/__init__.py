"""Orchestration helpers: Asana and Azure DevOps clients, an Asana webhook receiver, failure to ticket, a spend anomaly throttle and the pipeline gates.

Everything here is written from the vendors' public documentation (docs/vendor-contract/asana, docs/vendor-contract/azure-devops) and tested against stand-in servers in
app/connectors/asana_fake.py and app/connectors/ado_fake.py. docs/orchestration.md says what also ran against a real free Asana account and a real free Azure DevOps organization.
"""
