"""Start the Australia Post stand-in with one made-up parcel and print the variables the two examples in examples/auspost/ read. Stops on Ctrl-C.

    python scripts/auspost_standin.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.connectors.auspost_fake import FakeAusPost  # noqa: E402


def main() -> None:
    with FakeAusPost() as server:
        server.add_parcel("7XX1000634011427", [("Delivered", "ALEXANDRIA NSW", "2014-05-30T14:43:09+10:00"),
                                               ("With Australia Post for delivery today", "ALEXANDRIA NSW", "2014-05-30T06:08:51+10:00")])
        for name, value in (("AUSPOST_BASE_URL", server.url), ("AUSPOST_PAC_KEY", server.pac_key), ("AUSPOST_API_KEY", server.api_key),
                            ("AUSPOST_PASSWORD", server.password), ("AUSPOST_ACCOUNT_NUMBER", server.account_number)):
            print("%s=%s" % (name, value))
        print("ready", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
