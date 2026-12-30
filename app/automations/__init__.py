"""The flows that act: what app/orchestration/ does, run for a tenant with that tenant's own stored credentials and state.

app/orchestration/ holds the vendor clients and the rules; nothing there knows about a tenant or a database. These modules load a tenant's connected tool, hand the
client to the flow in a thread (the clients are synchronous), and keep what happened in Postgres under row level security. The routes are in app/api/, the timed
work in `clock.py`.
"""
