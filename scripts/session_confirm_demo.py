# LIFESPAN: permanent (the end to end run of the "confirm your session" example against the stand-ins)
"""Stand-in Twilio and Gmail servers, the session service, one call from the Base44 JavaScript function (Node), then a signed "yes".

    python scripts/session_confirm_demo.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from app import gmail, sms  # noqa: E402
from app.messaging_inbound import twilio_signature  # noqa: E402
from app.session_confirm import INBOUND_PATH, SessionService, make_server  # noqa: E402
from gmail_stand_in import GmailStandIn  # noqa: E402
from sms_stand_in import StandIn  # noqa: E402

SID, TOKEN, SERVICE_TOKEN = "AC" + "0" * 32, "stand-in-auth-token", "stand-in-service-token"
PHONE = "+639170000001"


def main() -> int:
    node = shutil.which("node")
    if not node:
        print("node is not installed")
        return 1
    twilio, google = StandIn(SID, TOKEN).start(), GmailStandIn().start()
    creds = gmail.Credentials(google.client_id, google.refresh_token, google.client_secret)
    service = SessionService(sms.SmsSender(sms.Credentials(SID, TOKEN), "+15005550006", base_url=twilio.base_url),
                             gmail.GmailClient(creds, api_url=google.base_url, token_url=google.base_url + "/token"), TOKEN)
    server = make_server(service, SERVICE_TOKEN)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        payload = {"session_id": "s-1001", "phone": PHONE, "email": "pat@example.test", "starts": "Tuesday 3:00 PM"}
        env = {**os.environ, "SESSION_SERVICE_URL": base, "SESSION_SERVICE_TOKEN": SERVICE_TOKEN}
        run = subprocess.run([node, str(ROOT / "examples" / "session-confirm" / "run-once.mjs"), json.dumps(payload)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        print("base44 function:", run.stdout.strip() or run.stderr.strip())
        if run.returncode:
            return 1
        print("text to the client:", twilio.messages[0]["body"])
        print("email subject:", google.sent[0]["Subject"])

        form = {"From": PHONE, "Body": "yes", "MessageSid": "SM" + "1" * 32}
        headers = {"X-Twilio-Signature": twilio_signature(TOKEN, base + INBOUND_PATH, form)}
        for label in ("inbound yes", "same webhook again"):
            request = urllib.request.Request(base + INBOUND_PATH, data=urllib.parse.urlencode(form).encode(), headers=headers)
            with urllib.request.urlopen(request, timeout=10) as response:
                print(f"{label}: HTTP {response.status}, session {service.get('s-1001')['status']}, texts sent {len(twilio.messages)}")
        print("automated reply:", twilio.messages[-1]["body"])
        return 0 if service.get("s-1001")["status"] == "confirmed" and len(twilio.messages) == 2 else 1
    finally:
        server.shutdown()
        server.server_close()
        twilio.stop()
        google.stop()


if __name__ == "__main__":
    sys.exit(main())
