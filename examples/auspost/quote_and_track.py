"""Price a domestic parcel and track one with the client in app/orchestration/auspost.py. Run it against scripts/auspost_standin.py:

    python examples/auspost/quote_and_track.py 7XX1000634011427

Reads AUSPOST_BASE_URL, AUSPOST_PAC_KEY, AUSPOST_API_KEY, AUSPOST_PASSWORD and AUSPOST_ACCOUNT_NUMBER.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.orchestration.auspost import Parcel, PostageClient, TrackingClient  # noqa: E402
from app.orchestration.errors import OrchestrationError  # noqa: E402


def main(tracking_id: str) -> int:
    env = os.environ
    postage = PostageClient(env["AUSPOST_PAC_KEY"], base_url=env["AUSPOST_BASE_URL"])
    tracking = TrackingClient(env["AUSPOST_API_KEY"], env["AUSPOST_PASSWORD"], env["AUSPOST_ACCOUNT_NUMBER"], base_url=env["AUSPOST_BASE_URL"])
    try:
        quote = postage.calculate(Parcel("2000", "3000", 22, 16, 7.7, 1.5), "AUS_PARCEL_REGULAR")
        print("%s: $%d.%02d" % (quote.service, *divmod(quote.total_cents, 100)))
        for result in tracking.track([tracking_id]):
            print("%s: %s" % (result.tracking_id, ", ".join(name for _, name in result.errors) if result.errors else result.status))
    except OrchestrationError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python quote_and_track.py <tracking id>")
    sys.exit(main(sys.argv[1]))
