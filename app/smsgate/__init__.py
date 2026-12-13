"""The SMS gateway core: segment counting, an SMPP 3.4 client, an A2P 10DLC compliance gate and a multi-provider dispatcher.

Standard library only, no network at import time, no database. Written from the SMPP 3.4 specification and Twilio's A2P 10DLC pages
and tested against a stand-in SMSC on localhost (tests/smsc_stand_in.py). It has never spoken to a real carrier or aggregator; see docs/sms-platform.md.
"""
