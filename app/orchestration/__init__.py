"""Orchestration helpers: Asana, Linear, Azure DevOps and Jira clients, Asana, Linear and Jira webhook receivers, failure to ticket, a spend anomaly throttle and the pipeline gates.

Everything here is written from the vendors' public documentation (docs/vendor-contract/asana, linear, azure-devops and jira) and tested against stand-in servers in
app/connectors/asana_fake.py, linear_fake.py, ado_fake.py and jira_fake.py. docs/orchestration.md says what also ran against a real free Asana account, a real free Linear workspace and
what could not be run (no Azure DevOps organization or Jira site was made).
"""
