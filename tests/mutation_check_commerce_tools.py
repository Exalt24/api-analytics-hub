# LIFESPAN: permanent (the repo's own mutation check for the Klaviyo, ClickUp, 17TRACK and Meta write clients and the order shipped flow in app/orchestration)
"""Mutation control for the Klaviyo, ClickUp, 17TRACK and Meta Marketing API write clients and the order shipped flow.

It follows tests/mutation_check_orchestration.py: break one guard at a time and require a test it NAMES to go red, so a guard is not "covered" by an unrelated test that happens to break. It needs no
database and no network beyond loopback (the stand-in servers). It runs the suite listed for each guard with `-x`, so a killed mutant stops at its first red test.

THIS EDITS app/orchestration/*.py IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the repository, never in a tree a sync
might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and SIGTERM all restore the files first.

    python tests/mutation_check_commerce_tools.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_commerce_tools.py --match klaviyo,flow  only the guards whose name holds a word
    python tests/mutation_check_commerce_tools.py                      every guard

An argument it does not know is refused with exit 2, and nothing is edited. NOT mutated, because the change is invisible to any test (an equivalent mutant): the constant time compare of a signature
(`hmac.compare_digest` against `==` gives the same answers, only the timing differs), the key `ensure_task` uses to return early when the local state already holds the task id (the same task is found
by its tag on the next line), and the body size caps of the receivers, which a test pins at one byte past the cap and which a mutation to 1 MiB + 2 would also pass in the same way.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
O = ROOT / "app" / "orchestration"
HTTP, KL, CU, T17, META, FLOW = O / "http.py", O / "klaviyo.py", O / "clickup.py", O / "track17.py", O / "meta_ads_write.py", O / "ship_flow.py"
KLT, CUT, T17T, METAT, FLOWT = ("tests/test_klaviyo_client.py", "tests/test_clickup_client.py", "tests/test_track17_client.py", "tests/test_meta_ads_write.py", "tests/test_ship_flow.py")
BASELINE_TIMEOUT_SECONDS = 400
MUTANT_TIMEOUT_SECONDS = 300


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (name, file, old text, new text, suites, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # -- the shared request loop's new parts
    ("http: a named wait is ignored", HTTP, 'named = wait_from(response) if wait_from is not None and "Retry-After" not in response.headers else None', "named = None", [CUT, METAT],
     ["429_waits_until_the_reset", "waits_the_minutes", "documented_throttle_code"], "ClickUp's and Meta's waits would be guessed"),
    ("http: Klaviyo detail and title are not read", HTTP, 'for key in ("message", "detail", "title"):', 'for key in ("message",):', [KLT], ["wrong_key", "carries_the_vendors_detail"], "a Klaviyo error would read as a dict dump"),
    ("http: ClickUp err is not read", HTTP, 'if isinstance(body.get("err"), str):', "if False:", [CUT], ["bearer_word", "carries_the_vendors_err"], "a ClickUp error would have no message"),
    ("http: a Graph error message is not read", HTTP, 'if isinstance(graph, dict) and isinstance(graph.get("message"), str):', "if False:", [METAT], ["bad_token", "invalid_parameter"], "a Meta error would have no message"),
    # -- Klaviyo
    ("klaviyo: key not sent as Klaviyo-API-Key", KL, '"Authorization": "Klaviyo-API-Key " + api_key', '"Authorization": api_key', [KLT], ["every_call_carries"], "every call would be refused"),
    ("klaviyo: revision header dropped", KL, '"revision": revision, ', "", [KLT], ["every_call_carries", "revision_is_sent"], "the vendor requires a revision on every call"),
    ("klaviyo: JSON:API content type dropped", KL, '"accept": JSON_API, "content-type": JSON_API', '"accept": JSON_API', [KLT], ["every_call_carries"], "the vendor answers 415"),
    ("klaviyo: an event with an id is not retried", KL, "idempotent=bool(unique_id))", "idempotent=False)", [KLT], ["unique_id_is_retried", "unique_id_whose_answer"], "a 5xx would lose an event"),
    ("klaviyo: an event with no id is retried", KL, "idempotent=bool(unique_id))", "idempotent=True)", [KLT], ["without_a_unique_id"], "a lost answer would record an event twice"),
    ("klaviyo: the unique id is not sent", KL, 'if unique_id:\n            attributes["unique_id"] = unique_id', 'if False:\n            attributes["unique_id"] = unique_id', [KLT], ["unique_id"], "the vendor could not drop a repeat"),
    ("klaviyo: backfill flag not sent", KL, 'if backfill:\n            attributes["backfill"] = True', 'if False:\n            attributes["backfill"] = True', [KLT], ["backfill_event"], "history would trigger live flows"),
    ("klaviyo: list chunk too big", KL, "MAX_LIST_ADD = 1000", "MAX_LIST_ADD = 100000", [KLT], ["chunks_of_1000"], "the vendor refuses more than 1000 a call"),
    ("klaviyo: repeated ids are sent", KL, "ids = list(dict.fromkeys(profile_ids))", "ids = list(profile_ids)", [KLT], ["chunks_of_1000"], "a repeat wastes quota and breaks the count"),
    ("klaviyo: created is read from the wrong status", KL, "response.status_code == 201", "response.status_code == 200", [KLT], ["profile_import_answers"], "a new profile would look like an update"),
    ("klaviyo: an event with no metric is sent", KL, 'if not metric:\n            raise ValueError("an event needs a metric name")', 'if False:\n            raise ValueError("an event needs a metric name")', [KLT], ["cannot_be_valid"], "the vendor would answer 400 after a round trip"),
    ("klaviyo: the property limit is not checked", KL, "if len(props) > MAX_EVENT_PROPERTIES:", "if False:", [KLT], ["cannot_be_valid"], "the vendor would answer 400 after a round trip"),
    ("klaviyo: a profile with no identifier is sent", KL, 'if not any(profile.get(k) for k in ("id", "email", "phone_number", "external_id")):', "if False:", [KLT], ["cannot_be_valid"], "the vendor would answer 400 after a round trip"),
    ("klaviyo: an import with no identifier is sent", KL, 'if not any(attributes.get(k) for k in ("email", "phone_number", "external_id")):', "if False:", [KLT], ["profile_import_answers"], "the vendor would answer 400 after a round trip"),
    # -- ClickUp
    ("clickup: token sent as a bearer", CU, '"Authorization": token, "Accept"', '"Authorization": "Bearer " + token, "Accept"', [CUT], ["token_is_sent_as_it_is"], "ClickUp refuses a personal token with a Bearer word"),
    ("clickup: the reset header is ignored", CU, "return max(0.0, float(reset) - self._now()) if reset else None", "return None", [CUT], ["429_waits_until_the_reset", "wait_longer_than_the_cap"], "a limited client would retry too early"),
    ("clickup: a create is resent after a 5xx", CU, "wait_from=self._wait_until_reset, **kwargs)", "wait_from=self._wait_until_reset, idempotent=True, **kwargs)", [CUT], ["never_resends_a_create"], "a lost answer would make a second task"),
    ("clickup: ensure_task does not look first", CU, "found = self.find_task_by_tag(list_id, tag)", "found = None", [CUT], ["never_resends_a_create", "ensure_task_makes_one"], "a repeat would make a second task"),
    ("clickup: the tag is not put on a new task", CU, "if tag not in tags:\n            tags.append(tag)", "if False:\n            tags.append(tag)", [CUT], ["ensure_task_makes_one", "never_resends_a_create"], "the task could not be found again"),
    ("clickup: closed tasks are not searched", CU, '"include_closed": "true" if include_closed else "false"', '"include_closed": "false"', [CUT], ["closed_task_is_still_found"], "a completed order would get a second task"),
    ("clickup: paging starts at page 1", CU, "for page in range(MAX_PAGES):", "for page in range(1, MAX_PAGES):", [CUT], ["paged_from_zero", "never_resends_a_create", "ensure_task"], "the first 100 tasks would be skipped"),
    ("clickup: a short page does not end the listing", CU, "if len(tasks) < PAGE_SIZE:", "if False:", [CUT], ["paged_from_zero", "closed_task_is_still_found", "never_resends_a_create", "ensure_task"], "a listing would run to the page guard every time"),
    ("clickup: the page guard is removed", CU, "MAX_PAGES = 50\n", "MAX_PAGES = 5000\n", [CUT], ["never_ends"], "a listing that never ends would loop for ever"),
    ("clickup: a signature is always accepted", CU, 'return bool(header) and hmac.compare_digest(sign(secret, body), header.strip().lower())', "return True", [CUT], ["signature_is_the_hex", "forged"], "a forged delivery would reach the handler"),
    ("clickup: no idempotency key from the history items", CU, 'keys = ["%s:%s" % (webhook, item.get("id")) for item in items if isinstance(item, dict) and item.get("id")]', "keys = []", [CUT], ["idempotency_key_is"], "a repeat could not be recognised"),
    ("clickup: the receiver does not check the signature", CU, 'if not verify_signature(self.secret, body, h.get("x-signature")):', "if False:", [CUT], ["refuses_a_forged"], "a forged delivery would be handled"),
    ("clickup: a handled item is not remembered", CU, "self.handled.update(keys)\n        return Reply(200)", "return Reply(200)", [CUT], ["handled_once"], "ClickUp's repeat would be handled again"),
    ("clickup: a failing handler is answered 200", CU, "except Exception:  # noqa: BLE001 - any handler failure asks ClickUp to deliver again\n            return Reply(500)", "except Exception:  # noqa: BLE001\n            return Reply(200)", [CUT], ["handled_once"], "ClickUp would not deliver an event that failed"),
    ("clickup: one handled item hides new ones", CU, "if all(k in self.handled for k in keys):", "if any(k in self.handled for k in keys):", [CUT], ["handled_once"], "a delivery with a new item would be dropped"),
    ("clickup: an unknown hook is handled", CU, 'if hook_id != self.hook_id:\n            self.refused.append("unknown_hook")', 'if False:\n            self.refused.append("unknown_hook")', [CUT], ["refuses_a_forged"], "any path would reach the handler"),
    # -- 17TRACK
    ("17track: key sent in the wrong header", T17, '{"17token": key, ', '{"X-17token": key, ', [T17T], ["17token_header"], "every call would be refused"),
    ("17track: already registered is a rejection", T17, "if kind == ALREADY:\n                    result.already.append(str(rej.get(\"number\")))", "if False:\n                    result.already.append(str(rej.get(\"number\")))", [T17T],
     ["sorts_accepted", "retried_after_a_5xx", "seeded_random"], "a repeat after a lost answer would look like a failure"),
    ("17track: chunk of 400", T17, "MAX_REGISTER = 40", "MAX_REGISTER = 400", [T17T], ["cut_into_requests_of_forty"], "the vendor refuses more than 40 a call"),
    ("17track: a repeated number is sent twice", T17, 'if item["number"] in seen:\n                continue', 'if False:\n                continue', [T17T], ["cut_into_requests_of_forty"], "a repeat would be answered already registered"),
    ("17track: a register is not retried", T17, "idempotent=True, json=items", "idempotent=False, json=items", [T17T], ["retried_after_a_5xx_and_a_lost_answer", "post_that_got_no_answer"], "a lost answer would leave a number unregistered"),
    ("17track: the quota codes are not classed", T17, "-18019907: QUOTA, -18019908: QUOTA,", "", [T17T], ["classes_are_by_error_code", "spent_quota"], "a spent quota would look like a bad number"),
    ("17track: the carrier code is not classed", T17, "-18019903: NEEDS_CARRIER,", "", [T17T], ["classes_are_by_error_code", "carrier_the_vendor_cannot_detect"], "a number that needs a carrier would look like a bad one"),
    ("17track: a spent quota is not raised", T17, "elif kind == QUOTA:\n                    raise QuotaExhausted", "elif False:\n                    raise QuotaExhausted", [T17T], ["spent_quota"], "every later order would be told its number is bad"),
    ("17track: signature without the slash", T17, 'return hashlib.sha256(body + b"/" + key.encode("utf-8")).hexdigest()', 'return hashlib.sha256(body + key.encode("utf-8")).hexdigest()', [T17T], ["signature_is_sha256"], "a real push would not verify"),
    ("17track: a signature is always accepted", T17, 'return bool(header) and hmac.compare_digest(sign(body, key), header.strip().lower())', "return True", [T17T], ["signature_is_sha256", "refuses_forged"], "a forged push would reach the handler"),
    ("17track: the receiver does not check the signature", T17, 'if not verify_signature(body, self.key, h.get("sign")):', "if False:", [T17T], ["refuses_forged"], "a forged push would be handled"),
    ("17track: a repeat push is handled again", T17, "if key in self.handled:\n            return Reply(200)", "if False:\n            return Reply(200)", [T17T], ["refuses_forged", "retried_by_the_vendor"], "17TRACK's retry would repeat the effect"),
    ("17track: a failing handler is answered 200", T17, "self.failures[key] = self.failures.get(key, 0) + 1\n            return Reply(500)", "self.failures[key] = self.failures.get(key, 0) + 1\n            return Reply(200)", [T17T],
     ["failing_handler", "retried_by_the_vendor"], "17TRACK would not push an update that failed"),
    ("17track: a top level failure is read as success", T17, 'if body["code"] != 0:', "if False:", [T17T], ["top_level_failure"], "a refused key would look like an empty result"),
    ("17track: a refused key is not an auth error", T17, 'if classify(body["code"]) == AUTH:', "if False:", [T17T], ["top_level_failure"], "a revoked key would be retried"),
    ("17track: the wrong status is read", T17, 'out[str(row.get("number"))] = {"status": latest.get("status"),', 'out[str(row.get("number"))] = {"status": latest.get("sub_status"),', [T17T], ["get_track_info"], "a delivered parcel would read as a sub status"),
    ("17track: any body is a notification", T17, 'if event not in EVENTS or not isinstance(data, dict) or not data.get("number"):', "if False:", [T17T], ["parse_event"], "a stray body would be handled as a status"),
    ("17track: an unknown hook is handled", T17, 'if hook_id != self.hook_id:\n            self.refused.append("unknown_hook")', 'if False:\n            self.refused.append("unknown_hook")', [T17T], ["refuses_forged"], "any path would reach the handler"),
    # -- Meta Marketing API writes
    ("meta: a campaign is created active", META, '"status": "ACTIVE" if activate else "PAUSED"', '"status": "ACTIVE"', [METAT], ["paused_with_its_cap"], "a campaign would spend before anyone looked at it"),
    ("meta: a create without a cap is sent", META, 'if not isinstance(spend_cap, int) or isinstance(spend_cap, bool) or spend_cap <= 0 or spend_cap == NO_SPEND_CAP:\n            raise GuardRefused("a campaign is created',
     'if False:\n            raise GuardRefused("a campaign is created', [METAT], ["without_a_real_spend_cap"], "a campaign could spend without a limit"),
    ("meta: special ad categories not sent", META, '"special_ad_categories": json.dumps(special_ad_categories or [])', '"special_ad_categories": ""', [METAT], ["paused_with_its_cap"], "the vendor requires the field"),
    ("meta: the next page is not asked for", META, 'params = {**params, "after": after}', "params = {**params}", [METAT], ["ensure_campaign_makes_one"], "a campaign past the first page would be made twice"),
    ("meta: any campaign matches the name", META, 'if campaign.get("name") == name:', "if True:", [METAT], ["ensure_campaign_makes_one", "never_resent"], "a different campaign would be reused"),
    ("meta: a create is resent after a 5xx", META, "wait_from=self._wait_for, **kwargs)", "wait_from=self._wait_for, idempotent=True, **kwargs)", [METAT], ["never_resent_after_a_5xx"], "a lost answer would make a second campaign"),
    ("meta: only code 17 is a throttle", META, "THROTTLE_CODES = {4, 17, 32, 613}", "THROTTLE_CODES = {17}", [METAT], ["documented_throttle_code"], "an app level throttle would be treated as a bad request"),
    ("meta: the regain minutes are not read", META, "return minutes * 60.0 if minutes else None", "return None", [METAT], ["waits_the_minutes", "documented_throttle_code"], "a throttled client would retry at once and extend the block"),
    ("meta: minutes are read as seconds", META, "return minutes * 60.0 if minutes else None", "return minutes * 1.0 if minutes else None", [METAT], ["waits_the_minutes", "documented_throttle_code"], "a throttled client would retry far too early"),
    ("meta: a bad token is not an auth error", META, "AUTH_CODES = {190, 102, 200, 10}", "AUTH_CODES = {102, 200, 10}", [METAT], ["bad_token_is_an_auth_error"], "a revoked token would look like a bad request"),
    ("meta: an unconfirmed update is a success", META, 'if body.get("success") is not True:', "if False:", [METAT], ["success_true"], "a pause that did not happen would be reported as done"),
    ("meta: any spend cap is accepted", META, "if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0 or amount == NO_SPEND_CAP:", "if False:", [METAT], ["set_and_remove_a_spend_cap"], "a cap of zero would be sent"),
    ("meta: the no-cap value is wrong", META, "NO_SPEND_CAP = 922337203685478", "NO_SPEND_CAP = 922337203685477", [METAT], ["set_and_remove_a_spend_cap", "without_a_real_spend_cap"], "the cap would not be lifted"),
    ("meta: the token is not sent", META, 'kwargs["data"] = {**(form or {}), "access_token": self._token}', 'kwargs["data"] = {**(form or {})}', [METAT], ["paused_with_its_cap", "bad_token"], "every write would be refused"),
    ("meta: the token is in the repr", META, '"MetaAdsWriter(base=%s)" % self._client.base_url', '"MetaAdsWriter(token=%s)" % self._token', [METAT], ["never_in_the_repr"], "a log line would hold the token"),
    ("meta: no ceiling on a scaled budget", META, "return min(int(current * (1 + percent)), ceiling)", "return int(current * (1 + percent))", [METAT], ["scaled_budget_examples", "random_budgets"], "a winner could be scaled past the limit"),
    ("meta: a scaled budget rounds up", META, "return min(int(current * (1 + percent)), ceiling)", "return min(round(current * (1 + percent)), ceiling)", [METAT], ["scaled_budget_examples", "random_budgets"], "the budget could pass the step"),
    ("meta: the step guard is removed", META, "or percent > max_step + 1e-12", "", [METAT], ["scaled_budget_examples", "random_budgets"], "a budget could be doubled in one move"),
    ("meta: a ceiling below the budget is accepted", META, "if ceiling < current:", "if False:", [METAT], ["scaled_budget_examples", "random_budgets"], "the budget would be cut instead of refused"),
    ("meta: a scale that changes nothing still writes", META, "if new != current:", "if True:", [METAT], ["writes_the_new_amount"], "a pointless write per check"),
    # -- the order shipped flow
    ("flow: a registered order is registered again", FLOW, 'if st.get("registered") or st.get("problem"):', "if False:", [FLOWT], ["second_run_of_the_same_order", "stops_after_the_registration"], "every repeat would spend quota"),
    ("flow: the customer event is sent again", FLOW, 'if st.get("klaviyo_sent"):\n            result.klaviyo_sent = True\n            return', 'if False:\n            result.klaviyo_sent = True\n            return', [FLOWT], ["second_run_of_the_same_order"], "a repeat would send another event"),
    ("flow: the event has no unique id", FLOW, 'unique_id="shipped:%s" % s.order_id)', "unique_id=None)", [FLOWT], ["one_run_registers", "state_that_is_lost"], "a lost answer would send the customer two emails"),
    ("flow: a refused number is mailed", FLOW, 'if st.get("problem"):\n            result.skipped.append("klaviyo', 'if False:\n            result.skipped.append("klaviyo', [FLOWT], ["is_not_mailed"], "a customer would be sent a bad tracking number"),
    ("flow: an order with no email is sent", FLOW, "if not s.email:", "if False:", [FLOWT], ["no_email"], "the vendor would refuse the event"),
    ("flow: the task is created without looking", FLOW, "task, created = self.clickup.ensure_task(self.list_id, self.task_tag(s.order_id), name, **extra)", "task = self.clickup.create_task(self.list_id, name, **extra)\n        created = True", [FLOWT],
     ["state_that_is_lost", "seeded_random", "one_run_registers"], "a lost state would make a second task"),
    ("flow: a corrected number is not noticed", FLOW, 'corrected = st.get("tracking_number") not in (None, shipment.tracking_number)', "corrected = False", [FLOWT], ["corrected_number_starts_again"], "a fixed order would stay stuck"),
    ("flow: a transient rejection is a problem for a person", FLOW, 'if reason["class"] in FIXABLE:', "if True:", [FLOWT], ["transient_rejection"], "a throttle would permanently block an order"),
    ("flow: a missing carrier is not a person's problem", FLOW, "FIXABLE = {track17.INVALID, track17.NEEDS_CARRIER, track17.NEEDS_EXTRA}", "FIXABLE = {track17.INVALID}", [FLOWT], ["carrier_that_cannot_be_detected"], "the order would retry for ever"),
    ("flow: a delivered order is mailed again", FLOW, 'if email and not st.get("delivered_sent"):', "if email:", [FLOWT], ["delivered_push_over_real_http"], "a customer would get a delivered email per push"),
    ("flow: a repeated status is acted on", FLOW, 'if marker in seen:\n            return "duplicate"', 'if False:\n            return "duplicate"', [FLOWT], ["exception_raises_the_priority"], "a repeat push would comment again"),
    ("flow: a status is marked before its work is done", FLOW, 'if marker in seen:\n            return "duplicate"', 'if marker in seen:\n            return "duplicate"\n        seen.append(marker)', [FLOWT], ["is_not_marked_handled"], "a failed push would never be redone"),
    ("flow: a delivered task is not completed", FLOW, 'self.clickup.update_task(task_id, status="complete")', "pass", [FLOWT], ["delivered_push_over_real_http"], "the task would stay open"),
    ("flow: an exception does not raise the priority", FLOW, "self.clickup.update_task(task_id, priority=URGENT)", "pass", [FLOWT], ["exception_raises_the_priority"], "a failed delivery would sit unseen"),
    ("flow: an order is found by tag only", FLOW, 'return next((oid for oid, st in self.state.orders.items() if st.get("tracking_number") == number), None)', "return None", [FLOWT], ["tag_is_not_needed"], "a push without a tag would be lost"),
    ("flow: the state is not written", FLOW, "if self.path:\n            self.path.write_text", "if False:\n            self.path.write_text", [FLOWT], ["state_file_survives"], "a restart would forget every order"),
]


def run_suites(suites: list[str], timeout: int = MUTANT_TIMEOUT_SECONDS):
    """(True when green, False when red, None when hung), and the names of the failed tests. A run that skipped tests is red: a mutant must not hide behind a missing piece."""
    # A compiled copy is reused when the source file's size and its modification time (to the second) are unchanged, and a fast machine writes one mutant over the previous one inside a second, so no
    # compiled copy of the code under test is ever kept.
    for cache in (ROOT / "app").rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        proc = subprocess.run([str(PY), "-m", "pytest", *suites, "-q", "-x", "-p", "no:cacheprovider", "--tb=no", "-rfEs"], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, []
    out = proc.stdout + proc.stderr
    failed = [line.split(" ", 1)[1].split(" - ")[0] for line in out.splitlines() if line.startswith(("FAILED ", "ERROR "))]
    run_suites.last_lines = [line[:300] for line in out.splitlines() if line.startswith(("FAILED ", "ERROR "))]
    last = out.strip().splitlines()[-1] if out.strip() else ""
    return (proc.returncode == 0 and " skipped" not in last), failed


def normalised(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def missing_targets() -> list[str]:
    return ["%s: not found in %s" % (name, path.name) for name, path, old, _new, _suites, _exp, _why in MUTATIONS if old not in normalised(path)]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check-targets", action="store_true", help="only confirm every guard finds its text")
    parser.add_argument("--match", default="", help="comma separated words; run only the guards whose name holds one")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    problems = missing_targets()
    if problems:
        print("update this file before mutating:\n  " + "\n  ".join(problems))
        return 2
    if args.check_targets:
        print("all %d guards find their text" % len(MUTATIONS))
        return 0
    words = [w.strip().lower() for w in args.match.split(",") if w.strip()]
    chosen = [m for m in MUTATIONS if not words or any(w in m[0].lower() for w in words)]
    originals = {path: path.read_bytes() for path in {m[1] for m in MUTATIONS}}

    def restore(*_a) -> None:
        for path, data in originals.items():
            path.write_bytes(data)

    def die(signum, _frame) -> None:
        restore()
        sys.exit(130)

    signal.signal(signal.SIGTERM, die)
    survivors, wrong, killed, hung = [], [], 0, []
    try:
        suites_all = sorted({s for m in chosen for s in m[4]})
        green, failed = run_suites(suites_all, BASELINE_TIMEOUT_SECONDS)
        print("baseline: %s" % ("green" if green else "RED %s" % failed[:3]))
        if not green:
            return 2
        for name, path, old, new, suites, expected, why in chosen:
            text = normalised(path)
            crlf = b"\r\n" in originals[path]
            mutated = text.replace(old, new)
            path.write_bytes((mutated.replace("\n", "\r\n") if crlf else mutated).encode("utf-8"))
            ok, failed = run_suites(suites)
            path.write_bytes(originals[path])
            if ok is None:
                hung.append(name)
                print("[HUNG] %s" % name)
            elif ok:
                survivors.append(name)
                print("[SURVIVED] %s: no test went red (%s)" % (name, why))
            elif not any(frag in f for f in failed for frag in expected):
                wrong.append(name)
                print("[WRONG TEST] %s: red in %s, expected one of %s" % (name, [f.split("::")[-1][:60] for f in failed[:2]], expected))
                print("             %s" % run_suites.last_lines[:2])
            else:
                killed += 1
                hit = next(f for f in failed if any(frag in f for frag in expected))
                print("[ok]   %s: went red in the expected test (%s)" % (name, hit.split("::")[-1][:60]))
    finally:
        restore()
    green, _ = run_suites(sorted({s for m in chosen for s in m[4]}), BASELINE_TIMEOUT_SECONDS)
    print("source restored, suite %s" % ("green again" if green else "NOT GREEN"))
    print("mutants run %d: killed %d, survived %d, killed by the wrong test %d, hung %d" % (len(chosen), killed, len(survivors), len(wrong), len(hung)))
    passed = not survivors and not wrong and not hung and bool(green)
    print("mutation control: %s" % ("PASS" if passed else "FAIL"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
