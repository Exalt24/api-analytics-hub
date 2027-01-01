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
PC, AR, SR, DB, GD = O / "meta_page_comments.py", O / "meta_ad_rank.py", O / "shopify_risk.py", O / "dropbox.py", O / "google_docs.py"
DD, DDT = O / "dispute_desk.py", "tests/test_dispute_desk.py"
KLT, CUT, T17T, METAT, FLOWT = ("tests/test_klaviyo_client.py", "tests/test_clickup_client.py", "tests/test_track17_client.py", "tests/test_meta_ads_write.py", "tests/test_ship_flow.py")
PCT, ART, SRT, DBT, GDT = ("tests/test_meta_page_comments.py", "tests/test_meta_ad_rank.py", "tests/test_shopify_risk.py", "tests/test_dropbox_client.py", "tests/test_google_docs.py")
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
    ("meta: no ceiling on a scaled budget", META, "return min(int(current * (1 + step)), ceiling)", "return int(current * (1 + step))", [METAT], ["scaled_budget_examples", "random_budgets"], "a winner could be scaled past the limit"),
    ("meta: a scaled budget rounds up", META, "return min(int(current * (1 + step)), ceiling)", "return min(round(current * (1 + step)), ceiling)", [METAT], ["scaled_budget_examples", "random_budgets"], "the budget could pass the step"),
    ("meta: the step guard is removed", META, " or step > limit:", ":", [METAT], ["scaled_budget_examples", "random_budgets"], "a budget could be doubled in one move"),
    ("meta: a step is computed in floats", META, "step, limit = Fraction(str(percent)), Fraction(str(max_step))", "step, limit = percent, max_step", [METAT], ["exact_in_integers"], "100 raised by 15 percent would be 114, a unit short"),
    ("meta: a ceiling below the budget is accepted", META, "if ceiling < current:", "if False:", [METAT], ["scaled_budget_examples", "random_budgets"], "the budget would be cut instead of refused"),
    ("meta: a scale that changes nothing still writes", META, "if new != current:", "if True:", [METAT], ["writes_the_new_amount"], "a pointless write per check"),
    # -- the order shipped flow
    ("flow: a registered order is registered again", FLOW, 'if st.get("registered") or st.get("problem"):', "if False:", [FLOWT], ["second_run_of_the_same_order", "stops_after_the_registration"], "every repeat would spend quota"),
    ("flow: the customer event is sent again", FLOW, 'if st.get("klaviyo_sent") and st.get("told_number") == s.tracking_number and (not s.email or st.get("told_email") == s.email):\n            result.klaviyo_sent = True\n            return', 'if False:\n            result.klaviyo_sent = True\n            return', [FLOWT], ["second_run_of_the_same_order"], "a repeat would send another event"),
    ("flow: the event has no unique id", FLOW, 'unique_id="shipped:%s:%d" % (s.order_id, sends) if sends else "shipped:%s" % s.order_id)', "unique_id=None)", [FLOWT], ["one_run_registers", "state_that_is_lost"], "a lost answer would send the customer two emails"),
    ("flow: a refused number is mailed", FLOW, 'if st.get("problem"):\n            result.skipped.append("klaviyo', 'if False:\n            result.skipped.append("klaviyo', [FLOWT], ["is_not_mailed"], "a customer would be sent a bad tracking number"),
    ("flow: an order with no email is sent", FLOW, "if not s.email:", "if False:", [FLOWT], ["no_email"], "the vendor would refuse the event"),
    ("flow: the task is created without looking", FLOW, 'task, created = self.clickup.ensure_task(self.list_id, self.task_tag(s.order_id), self._task_name(s, st.get("problem")), **extra)', 'task = self.clickup.create_task(self.list_id, self._task_name(s, st.get("problem")), **extra)\n        created = True', [FLOWT],
     ["state_that_is_lost", "seeded_random", "one_run_registers"], "a lost state would make a second task"),
    ("flow: a corrected number is not noticed", FLOW, 'corrected = st.get("tracking_number") not in (None, shipment.tracking_number)', "corrected = False", [FLOWT], ["corrected_number_starts_again"], "a fixed order would stay stuck"),
    ("flow: a transient rejection is a problem for a person", FLOW, 'if reason["class"] in FIXABLE:', "if True:", [FLOWT], ["transient_rejection"], "a throttle would permanently block an order"),
    ("flow: a missing carrier is not a person's problem", FLOW, "FIXABLE = {track17.INVALID, track17.NEEDS_CARRIER, track17.NEEDS_EXTRA}", "FIXABLE = {track17.INVALID}", [FLOWT], ["carrier_that_cannot_be_detected"], "the order would retry for ever"),
    ("flow: a delivered order is mailed again", FLOW, 'if not st.get("delivered_sent"):\n                self._tell_delivered', "if True:\n                self._tell_delivered", [FLOWT], ["is_not_sent_to_the_customer_again", "is_not_marked_handled"], "a customer would get a delivered email per push"),
    ("flow: a repeated status is acted on", FLOW, 'if repeat:\n            return "duplicate"', 'if False:\n            return "duplicate"', [FLOWT], ["exception_raises_the_priority"], "a repeat push would comment again"),
    ("flow: a status is marked before its work is done", FLOW, 'if repeat:\n            return "duplicate"', 'if repeat:\n            return "duplicate"\n        seen.append(marker)', [FLOWT], ["is_not_marked_handled"], "a failed push would never be redone"),
    ("flow: news seen once is a repeat for ever", FLOW, "repeat = told[-1:] == [state]", "repeat = state in told", [FLOWT], ["without_a_carrier_time"], "a second missed delivery would reach nobody"),
    ("flow: the carrier's time is left out of the news", FLOW, 'marker = "%s@%s" % (state, at) if at else state', "marker = state", [FLOWT], ["two_missed_deliveries_in_a_row", "second_missed_delivery_after_other_news"], "the second of two missed deliveries in a row would reach nobody"),
    ("flow: an arrival is told again for a later line", FLOW, 'if status == "Delivered":\n            repeat', "if False:\n            repeat", [FLOWT], ["an_arrival_is_told_once"], "the task would be closed and commented again"),
    ("flow: a late older push takes the parcel back", FLOW, 'if late and status not in ("Delivered", *PROBLEM_STATUSES):', "if False:", [FLOWT], ["older_push_that_arrives_late"], "the row would show an old status"),
    ("flow: a missed delivery that comes late is dropped", FLOW, 'if late and status not in ("Delivered", *PROBLEM_STATUSES):', "if late:", [FLOWT], ["seeded_tracking_histories"], "a failed push of a missed delivery would be lost for good"),
    ("flow: an arrival that comes late is dropped", FLOW, 'if late and status not in ("Delivered", *PROBLEM_STATUSES):', "if late and status not in PROBLEM_STATUSES:", [FLOWT], ["seeded_tracking_histories"], "a failed push of an arrival would be lost for good"),
    ("flow: an arrival is told again for other words", FLOW, 'repeat = any(m.startswith("Delivered/") for m in told)', "repeat = state in told", [FLOWT], ["seeded_tracking_histories"], "the task would be commented twice"),
    ("17track: the carrier's time is not read", T17, 'return (((row.get("track_info") or {}).get("latest_event")) or {}).get("time_utc") or None', "return None", [T17T], ["get_track_info", "parse_event"], "a second missed delivery would read as the first one again"),
    ("flow: a delivered task is not completed", FLOW, 'self.clickup.update_task(st["task_id"], status=closed)', "pass", [FLOWT], ["delivered_push_over_real_http", "moved_to_the_closed_one"], "the task would stay open"),
    ("flow: an exception does not raise the priority", FLOW, "self.clickup.update_task(task_id, priority=URGENT)", "pass", [FLOWT], ["exception_raises_the_priority"], "a failed delivery would sit unseen"),
    ("flow: an order is found by tag only", FLOW, 'return next((oid for oid, st in self.state.orders.items() if st.get("tracking_number") == number), None)', "return None", [FLOWT], ["tag_is_not_needed"], "a push without a tag would be lost"),
    ("flow: the state is not written", FLOW, "if self.path:\n            self.path.write_text", "if False:\n            self.path.write_text", [FLOWT], ["state_file_survives"], "a restart would forget every order"),
    # -- Page comments (meta_page_comments.py)
    ("page: the token is not sent on a read", PC, 'kwargs["params"] = {**(params or {}), "access_token": self._token}', 'kwargs["params"] = {**(params or {})}', [PCT], ["feed_and_the_comments", "bad_token"], "every read would be refused"),
    ("page: the token is not sent on a write", PC, 'kwargs["data"] = {**(form or {}), "access_token": self._token}', 'kwargs["data"] = {**(form or {})}', [PCT], ["reply_is_posted"], "every write would be refused"),
    ("page: the token is in the repr", PC, '"MetaPageClient(page=%s)" % self.page_id', '"MetaPageClient(token=%s)" % self._token', [PCT], ["never_shows_the_token", "repr"], "a log line would leak the token"),
    ("page: the throttle codes are not recognised", PC, "return code in PAGE_THROTTLE_CODES", "return False", [PCT], ["documented_throttle_code"], "a throttle would be treated as a failure"),
    ("page: the named wait is ignored", PC, "return minutes * 60.0 if minutes else None", "return None", [PCT], ["documented_throttle_code"], "the wait would be a guess"),
    ("page: usage at the ceiling does not pause", PC, "if level is None or level < self._ceiling:", "if True:", [PCT], ["usage_at_the_ceiling"], "the account would be driven into the limit"),
    ("page: usage just under the ceiling pauses", PC, "if level is None or level < self._ceiling:", "if level is None or level < self._ceiling - 1:", [PCT], ["usage_just_under_the_ceiling"], "calls would pause for nothing"),
    ("page: a long wait is slept instead of handed back", PC, "if wait > self._max_wait:\n            raise RateLimitedError(wait", "if False:\n            raise RateLimitedError(wait", [PCT], ["usage_below_the_ceiling", "usage_at_the_ceiling"], "a worker would sleep for hours"),
    ("page: a permissions error is not an auth error", PC, "if code in AUTH_CODES:", "if False:", [PCT], ["permissions_error", "bad_token"], "a missing permission would read as a transient failure"),
    ("page: paging stops at the first page", PC, 'after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None', "after = None", [PCT], ["to_the_last_page"], "comments past the first page would be missed"),
    ("page: stream is not asked for", PC, '"filter": "stream" if all_levels else "toplevel"', '"filter": "toplevel"', [PCT], ["stream_reaches"], "replies to replies would be missed"),
    ("page: a hide without success is accepted", PC, 'if body.get("success") is not True:\n            raise ApiError(200, ["hiding', 'if False:\n            raise ApiError(200, ["hiding', [PCT], ["hide_and_unhide"], "a hide that did not happen would be recorded as done"),
    ("page: a delete without success is accepted", PC, 'if body.get("success") is not True:\n            raise ApiError(200, ["deleting', 'if False:\n            raise ApiError(200, ["deleting', [PCT], ["delete_removes"], "a delete that did not happen would be recorded as done"),
    ("page: a resent delete that finds it gone is an error", PC, 'if getattr(again, "code", None) == 100:\n                    return', 'if False:\n                    return', [PCT], ["delete_whose_answer_was_lost"], "a delete that worked would be reported as failed"),
    ("page: a delete that failed on a live comment is masked", PC, "                raise\n            raise\n        if body.get", "                raise\n            return\n        if body.get", [PCT], ["exists_but_answered_100"], "a delete that did not happen would be reported as done"),
    ("page: a zero width character no longer hides a word", PC, 'if unicodedata.category(ch) != "Cf")', "if True)", [PCT], ["zero_width"], "a keyword could be dodged by an invisible character"),
    ("page: a keyword matches inside a word", PC, 'r"(?<!\\w)%s(?!\\w)"', 'r"%s"', [PCT], ["rule_layer"], "a part of a word would trigger a rule"),
    ("page: the Page's own comment is judged", PC, "if comment.from_id == page_id:", "if False:", [PCT], ["rule_layer", "random_worlds"], "the bot could answer itself"),
    ("page: an already hidden comment is judged", PC, "if comment.is_hidden:", "if False:", [PCT], ["rule_layer", "random_worlds"], "a hidden comment would be hidden again"),
    ("page: a hide rule beats a review topic", PC, "if bad and risky:", "if False:", [PCT], ["rule_layer"], "a refund threat with a link would be hidden unseen"),
    ("page: two intents are answered by the first", PC, "if len(matched) > 1:", "if False:", [PCT], ["rule_layer"], "a mixed question would get one canned answer"),
    ("page: an intent in a reply thread is answered", PC, "nested = comment.parent_id is not None and comment.parent_id != comment.post_id", "nested = False", [PCT], ["rule_layer"], "the bot would join a conversation between customers"),
    ("page: a question no rule covers is left", PC, 'if "?" in comment.message:', "if False:", [PCT], ["rule_layer"], "a customer question would go unseen"),
    ("page: links are hidden even when the rule is off", PC, '"a link" if rules.hide_links and _LINK.search(text)', '"a link" if _LINK.search(text)', [PCT], ["hide_rule_off_for_links"], "the setting would not work"),
    ("page: a comment can be taken twice", PC, "if key in self._rows:\n            return False", "if False:\n            return False", [PCT], ["second_sweep_repeats_nothing", "restarted_bot", "random_worlds", "failed_hide_is_recorded"], "a customer would get two replies"),
    ("page: the ledger is not saved", PC, 'if self._path:\n            tmp = self._path.with_suffix(".tmp")\n            tmp.write_text(json.dumps(self._rows', 'if False:\n            tmp = self._path.with_suffix(".tmp")\n            tmp.write_text(json.dumps(self._rows', [PCT], ["restarted_bot"], "a restart would answer every comment again"),
    ("page: the review queue takes a comment twice", PC, "if comment.id in self.items:\n            return False", "if False:\n            return False", [PCT], ["second_sweep_repeats_nothing", "sweep_replies_hides"], "a person would see one comment twice"),
    ("page: a dry run replies", PC, 'if self.dry_run:\n            return Outcome(comment.id, REPLY, "PLANNED"', 'if False:\n            return Outcome(comment.id, REPLY, "PLANNED"', [PCT], ["dry_run"], "a dry run would post"),
    ("page: a reply already there is not adopted", PC, 'if existing is not None:\n            self.ledger.finish(comment.id, REPLY, reply_id=existing.id, adopted=True)\n            return Outcome(comment.id, REPLY, "ADOPTED", "a reply from this Page', 'if False:\n            self.ledger.finish(comment.id, REPLY, reply_id=existing.id, adopted=True)\n            return Outcome(comment.id, REPLY, "ADOPTED", "a reply from this Page', [PCT], ["earlier_run_with_no_ledger"], "a customer would get two replies after a lost ledger"),
    ("page: an earlier attempt with no visible reply is resent", PC, "if taken is not None:  # a pending or unknown row", "if False:  # a pending or unknown row", [PCT], ["never_arrived_is_not_resent", "restarted"], "a reply that may have been posted would be posted again"),
    ("page: a lost answer is not checked by reading", PC, "            try:\n                existing = self.client.own_reply(comment.id)\n            except OrchestrationError:\n                existing = None", "            existing = None", [PCT], ["answer_was_lost_is_found"], "a posted reply would be sent to a person as unknown"),
    ("page: a throttled reply keeps its claim", PC, "self.ledger.release(comment.id, REPLY)  # throttled, so not applied", "pass  # throttled, so not applied", [PCT], ["throttled_reply_keeps_claim"], "a throttled comment would never be answered"),
    ("page: an answered comment is answered again", PC, 'if taken is not None and taken.get("state") not in ("pending", "unknown"):', "if False:", [PCT], ["second_sweep_repeats_nothing", "restarted_bot", "random_worlds"], "a customer would get two replies"),
    ("page: a failed hide is retried forever", PC, 'self.ledger.finish(comment.id, HIDE, "failed", error=str(err))', "self.ledger.release(comment.id, HIDE)", [PCT], ["failed_hide_is_recorded"], "a comment Meta refuses to hide would be hit every sweep"),
    ("page: a decided review stays open when it failed", PC, 'if out.status not in ("DEFERRED", "FAILED") and not unsent:', "if True:", [PCT], ["failed_review_stays_open"], "a failed answer would be dropped from the queue"),
    ("page: a rate limit does not end the sweep", PC, "except RateLimitedError as err:\n            result.stopped_by = str(err)", "except RateLimitedError as err:\n            result.stopped_by = None", [PCT], ["throttle", "random_worlds"], "the sweep would not say it stopped early"),
    ("page: the webhook signature is not checked", PC, 'if not verify_signature(body, self.app_secret, h.get("x-hub-signature-256")):', "if False:", [PCT], ["signature_is_checked"], "anyone could post a comment event"),
    ("page: an empty app secret verifies", PC, 'if not header or not header.startswith("sha256=") or not app_secret:', 'if not header or not header.startswith("sha256="):', [PCT], ["signature_is_checked", "empty_secret"], "an unconfigured receiver would accept a signature made with an empty key"),
    ("page: the verification token is not checked", PC, "hmac.compare_digest(token, self.verify_token)", "True", [PCT], ["verification_request"], "anyone could subscribe a URL"),
    ("page: a repeated comment is handled again", PC, "if comment is None or comment.id in self.claimed:", "if comment is None:", [PCT], ["repeated_comment", "reaches_the_handler_once"], "a retried delivery would answer twice"),
    ("page: a failed handler keeps its claim", PC, "self.claimed.discard(comment.id)", "pass", [PCT], ["handler_that_fails"], "a failed comment would never be retried"),
    ("page: a failed handler is acknowledged", PC, "return Reply(500 if failed else 200)", "return Reply(200)", [PCT], ["handler_that_fails"], "Meta would not send the batch again"),
    ("page: an edit is read as a new comment", PC, 'or value.get("verb") != "add" or not value.get("comment_id"):', 'or not value.get("comment_id"):', [PCT], ["edits_are_ignored"], "an edited comment would be answered again"),
    # -- ad ranking (meta_ad_rank.py)
    ("rank: dead at the spend, not over it", AR, "if tail_spend >= policy.dead_spend and", "if tail_spend > policy.dead_spend and", [ART], ["one_unit_under", "dead_is_spend"], "a dead ad would run one more day"),
    ("rank: a purchase in the window does not save an ad", AR, "and tail_purchases == 0 and not tail_unreported", "and not tail_unreported", [ART], ["purchase_on_the_oldest_day", "dead_is_spend", "low_spend_ad_with_a_huge_roas"], "a selling ad would be paused"),
    ("rank: a missing purchase list is zero purchases", AR, "tail_purchases == 0 and not tail_unreported and old_enough:", "tail_purchases == 0 and old_enough:", [ART], ["missing_purchase_list"], "an ad Meta did not report on would be paused"),
    ("rank: a young ad can be dead", AR, "and not tail_unreported and old_enough:", "and not tail_unreported:", [ART], ["younger_than_the_window"], "a new ad would be paused before it had a chance"),
    ("rank: the window is one day too long", AR, "tail_from = until - timedelta(days=policy.dead_days - 1)", "tail_from = until - timedelta(days=policy.dead_days)", [ART], ["oldest_day_of_the_tail", "window_ending", "one_unit_under_the_dead_spend"], "an old purchase would save a dead ad"),
    ("rank: an ad exactly as old as the window is young", AR, "old_enough = first <= tail_from", "old_enough = first < tail_from", [ART], ["first_day_is_the_first_day_of_the_window_is_old_enough", "first_day_is_the_window_start"], "an ad would escape the dead test a day longer"),
    ("rank: spend at the minimum is learning", AR, "elif spend < policy.min_spend:", "elif spend <= policy.min_spend:", [ART], ["edge_of_the_evidence"], "an ad with enough spend would stay unranked"),
    ("rank: purchases at the minimum are learning", AR, "elif purchases < policy.min_purchases:", "elif purchases <= policy.min_purchases:", [ART], ["edge_of_the_evidence"], "an ad with enough sales would stay unranked"),
    ("rank: impressions at the minimum are learning", AR, "elif impressions < policy.min_impressions:", "elif impressions <= policy.min_impressions:", [ART], ["edge_of_the_evidence"], "an ad with enough reach would stay unranked"),
    ("rank: unreported purchases are ignored", AR, "        elif unreported:\n", "        elif False:\n", [ART], ["unreported_day"], "an ad with unreported sales would be called a winner"),
    ("rank: a winner needs more than the bar", AR, "elif value * 100 >= policy.winner_roas_pct * spend:", "elif value * 100 > policy.winner_roas_pct * spend:", [ART], ["winner_bar_is_roas"], "an ad exactly at the bar would be held"),
    ("rank: a learning ad is ranked", AR, " and impressions >= policy.min_impressions and not unreported", " and not unreported", [ART], ["never_ranked_above", "random_worlds"], "a lucky small ad would outrank a proven one"),
    ("rank: ties are broken by id before spend", AR, "key=lambda r: (-r[1], -r[0].spend, r[0].ad_id)", "key=lambda r: (-r[1], r[0].ad_id)", [ART], ["ranking_is_by_roas_then_spend"], "equal ROAS would rank the smaller spend first"),
    ("rank: ROAS in basis points is off by a hundred", AR, "return self.value * 10000 // self.spend if self.spend else None", "return self.value * 100 // self.spend if self.spend else None", [ART], ["basis_points"], "a shown ROAS would be wrong"),
    ("rank: two rows for one day are summed", AR, "if len({d.day for d in ds}) != len(ds):", "if False:", [ART], ["two_currencies_or_two_rows"], "a repeated row would double an ad's spend"),
    ("rank: two currencies are summed", AR, "if len(currencies) > 1:", "if False:", [ART], ["two_currencies_or_two_rows"], "units of two currencies would be added"),
    ("rank: a paused dead ad is planned for a pause", AR, 'elif status != "ACTIVE":', "elif False:", [ART], ["already_paused_is_not_planned"], "a pause would be sent to an ad that is already paused"),
    ("rank: an unread status plans a pause", AR, "if status is None:", "if False:", [ART], ["unread_status_note"], "a pause would be planned on a guess"),
    ("rank: a budget at the ceiling is stepped", AR, "if new == current:", "if False:", [ART], ["never_above_the_ceiling", "step_is_exact"], "a no-change write would be planned"),
    ("rank: a settled key is applied again", AR, "if audit.settled(a.key):", "if False:", [ART], ["second_apply", "audit_file_carries"], "a second run would step the budget twice"),
    ("rank: an ad already in place is not settled", AR, 'last.outcome in ("APPLIED", "ALREADY")', 'last.outcome in ("APPLIED",)', [ART], ["already_is_settled"], "an ad found paused would be re-checked and written each run"),
    ("rank: an ad paused by hand is paused again", AR, 'if status == "PAUSED":', "if False:", [ART], ["paused_by_hand"], "a pause would be sent to a paused ad"),
    ("rank: a budget that moved is stepped anyway", AR, "elif current != int(a.before):", "elif False:", [ART], ["moved_since_the_plan"], "someone's change to a budget would be overwritten"),
    ("rank: a budget already at the target is stepped again", AR, "elif current == int(a.after):", "elif False:", [ART], ["lost_is_settled_by_reading", "step_whose_answer_was_lost"], "a lost answer would step the budget twice"),
    ("rank: a throttle does not stop the run", AR, "result.stopped_by = str(err)\n            break", "result.stopped_by = str(err)", [ART], ["throttle_stops_the_run"], "the run would hammer a limited API"),
    ("rank: an unknown outcome is called applied", AR, 'record(a, "UNKNOWN", str(err))', 'record(a, "APPLIED", str(err))', [ART], ["step_whose_answer_was_lost"], "a write that may not have happened would be settled"),
    ("rank: the audit file is not written", AR, "if self._path:\n            with self._path.open", "if False:\n            with self._path.open", [ART], ["audit_file_carries"], "a restart would apply the plan again"),
    ("rank: the key does not hold the day", AR, 'Action("%s:%s:%s" % (until, SCALE_ADSET, adset_id)', 'Action("%s:%s:%s" % ("d", SCALE_ADSET, adset_id)', [ART], ["next_day_new_key"], "a winner could be stepped once, ever, or twice a day"),
    # -- Shopify customer profile and disputes (shopify_risk.py)
    ("risk: any dispute is a chargeback", SR, 'return self.type.upper() == "CHARGEBACK"', "return True", [SRT], ["chargeback_is_counted", "risk_flag_from_a_dispute", "profile_holds_exact"], "an inquiry would flag a customer as a chargeback"),
    ("risk: every dispute is open", SR, "return self.finalized_on is None", "return True", [SRT], ["resolved_dispute"], "a won dispute would stay on the open list"),
    ("risk: a chargeback is only a review", SR, "if chargebacks:\n        level = HIGH", "if chargebacks:\n        level = REVIEW", [SRT], ["risk_flag_from_a_dispute"], "a chargeback would not be urgent"),
    ("risk: a cancel recommendation is only a review", SR, "if cancel:\n        level = HIGH", "if cancel:\n        level = REVIEW", [SRT], ["risk_flag_from_orders"], "Shopify's cancel advice would be softened"),
    ("risk: an inquiry is flagged when a chargeback exists", SR, "if disputes and not chargebacks:", "if disputes:", [SRT], ["one_reason_and_an_inquiry"], "the reasons would name the same dispute twice"),
    ("risk: an investigate order is counted with the cancel ones", SR, "if risky - cancel:", "if risky:", [SRT], ["named_apart_exact_reasons"], "reasons would double count"),
    ("risk: the refund rate flags only above the percent", SR, "refunded_orders * 100 >= policy.refund_rate_pct * len(orders)", "refunded_orders * 100 > policy.refund_rate_pct * len(orders)", [SRT], ["stricter_rate", "risk_flag_from_orders"], "a customer exactly at the rate would not be looked at"),
    ("risk: the rate needs one order more", SR, "len(orders) >= policy.min_orders_for_rate and", "len(orders) > policy.min_orders_for_rate and", [SRT], ["stricter_rate", "risk_flag_from_orders"], "a small history would be judged too late"),
    ("risk: a higher flag can be lowered", SR, "level = level if level == HIGH else REVIEW", "level = REVIEW", [SRT], ["never_lower_a_flag", "risk_flag"], "a later rule would lower a high flag"),
    ("risk: every order counts as refunded", SR, "refunded_orders += 1 if back > 0 else 0", "refunded_orders += 1", [SRT], ["profile_holds_exact", "stricter_rate"], "refund counts would be wrong"),
    ("risk: only cancel is risky", SR, 'if rec in ("INVESTIGATE", "CANCEL") else 0', 'if rec in ("CANCEL",) else 0', [SRT], ["risk_flag_from_orders", "profile_holds_exact", "named_apart"], "an investigate recommendation would be lost"),
    ("risk: a negative amount is accepted", SR, "if amount < 0:", "if False:", [SRT], ["malformed_dispute"], "a bad amount would lower a total"),
    ("risk: a cursor that does not advance is followed", SR, "if not after or after in seen:", "if not after:", [SRT], ["cursor_that_does_not_advance"], "a broken cursor would loop to the page cap"),
    ("risk: reading stops at the first page", SR, 'if not info.get("hasNextPage"):\n            return', "if True:\n            return", [SRT], ["to_the_last_page", "limit_stops_the_read"], "most customers and disputes would be missed"),
    ("risk: a throttle is retried forever", SR, "if attempt >= retries:\n                raise", "if False:\n                raise", [SRT], ["throttle_is_retried"], "a limited shop would be hammered"),
    ("risk: a throttle is not waited for", SR, "await sleep(err.retry_after_seconds if err.retry_after_seconds is not None else 1.0 * (attempt + 1))", "await sleep(0)", [SRT], ["throttle_is_retried"], "the shop's named wait would be ignored"),
    ("risk: a dispute is attributed twice", SR, "if d.id not in attributed:\n                    attributed.add(d.id)", "if True:\n                    attributed.add(d.id)", [SRT], ["dispute_attributed_once"], "a chargeback would count against two customers"),
    ("risk: unattributed disputes are dropped", SR, "result.unattributed = [d for d in disputes if d.id not in attributed]", "result.unattributed = []", [SRT], ["every_dispute_is_attributed_once", "old_order_beyond", "random_worlds"], "a chargeback on an old order would vanish"),
    ("risk: the limit is ignored", SR, "if limit is not None and len(result.profiles) >= limit:", "if False:", [SRT], ["limit_stops_the_read"], "a small run would read the whole customer list"),
    ("risk: a cut order list is not marked", SR, 'orders_truncated=bool((orders_block.get("pageInfo") or {}).get("hasNextPage"))', "orders_truncated=False", [SRT], ["old_order_beyond"], "a profile built on 50 of 80 orders would look complete"),
    ("risk: orders in two currencies are summed", SR, "if {cur, cur2} - {currency} and orders:", "if False:", [SRT], ["two_currencies"], "two currencies would be added"),
    ("risk: the customer query asks for the email", SR, "      id\n      numberOfOrders", "      id\n      email\n      numberOfOrders", [SRT], ["no_personal_field"], "personal data would be read that no rule needs"),
    # -- Dropbox (dropbox.py)
    ("dropbox: the token is not sent", DB, 'headers={"Authorization": "Bearer " + bearer, **(headers or {})}', "headers={**(headers or {})}", [DBT], ["one_request_with_the_argument", "bad_token"], "every call would be refused"),
    ("dropbox: an access token is never renewed", DB, "(self._access is None or self._clock() >= self._ends)", "(self._access is None)", [DBT], ["renewed_before_it_ends"], "a long lived client would stop after four hours"),
    ("dropbox: a refused access token is not renewed", DB, "if self._refresh is None or renewed or err.status != 401:", "if True:", [DBT], ["refused_access_token_is_renewed"], "one early expiry would be said as a bad key"),
    ("dropbox: a refused access token is renewed for ever", DB, "if self._refresh is None or renewed or err.status != 401:", "if self._refresh is None or err.status != 401:", [DBT], ["refused_access_token_is_renewed"], "a revoked grant would loop"),
    ("dropbox: a code is traded twice after a lost answer", DB, "repeatable=False, sleep=sleep, max_retries=1, max_wait=10.0)", "repeatable=True, sleep=sleep, max_retries=1, max_wait=10.0)", [DBT], ["code_is_traded_once"], "the second try would be refused and the first lost"),
    ("dropbox: the argument header carries raw characters", DB, 'separators=(",", ":"), ensure_ascii=True)', 'separators=(",", ":"), ensure_ascii=False)', [DBT], ["argument_header_is_ascii", "one_request_with_the_argument"], "a path with an accent would break the header"),
    ("dropbox: the hash block is 8 MiB", DB, "BLOCK = 4 * 1024 * 1024", "BLOCK = 8 * 1024 * 1024", [DBT], ["block_edge", "empty_file_hashes", "does_not_depend"], "the check would fail every large file or pass a wrong one"),
    ("dropbox: an exact block adds an empty block", DB, "        if self._filled:\n            blocks.update", "        if True:\n            blocks.update", [DBT], ["block_edge", "empty_file_hashes"], "the empty file and exact multiples would hash wrong"),
    ("dropbox: the last partial block is dropped", DB, "        if self._filled:\n            blocks.update", "        if False:\n            blocks.update", [DBT], ["block_edge", "does_not_depend", "empty_file_hashes"], "a file's tail would not be in its hash"),
    ("dropbox: a file at the limit goes in a session", DB, "if size <= self.single_max:", "if size < self.single_max:", [DBT], ["every_size_around_the_edges"], "the threshold would be off by one"),
    ("dropbox: the session is closed at the start", DB, '"files/upload_session/start", {"close": False}', '"files/upload_session/start", {"close": True}', [DBT], ["session_sends_start"], "the vendor would refuse the appends"),
    ("dropbox: the offset after the start is zero", DB, "offset = len(first)", "offset = 0", [DBT], ["session_sends_start", "every_size_around_the_edges"], "every append would be at the wrong offset"),
    ("dropbox: the last chunk is appended, not finished", DB, "if following is None:\n                break", "if False:\n                break", [DBT], ["session_sends_start"], "the finish would carry no data"),
    ("dropbox: an append is tried once", DB, "for _ in range(3):\n            try:\n                self._content_call", "for _ in range(1):\n            try:\n                self._content_call", [DBT], ["append_whose_answer_was_lost", "landed_only_in_part"], "one lost answer would fail the upload"),
    ("dropbox: a landed append is appended again", DB, "if held == offset + len(chunk):\n                    return  # it landed", "if False:\n                    return  # it landed", [DBT], ["append_whose_answer_was_lost"], "a chunk would be written twice"),
    ("dropbox: a part landed append restarts from the offset", DB, "if offset < held < offset + len(chunk):", "if False:", [DBT], ["landed_only_in_part"], "an upload would fail instead of continuing"),
    ("dropbox: a lost single upload does not look for the file", DB, '"add" never overwrites, so a resend could not duplicate it, but looking first shows whether it landed\n            if found is not None and found.get("content_hash") == want:', '"add" never overwrites, so a resend could not duplicate it, but looking first shows whether it landed\n            if False:', [DBT], ["single_upload_whose_answer_was_lost"], "the file would be uploaded twice"),
    ("dropbox: a different file at the path is accepted", DB, 'if found is not None and commit["mode"] == "add" and not commit["autorename"]:', "if False:", [DBT], ["different_file_now_at_the_path"], "someone else's file would be reported as ours"),
    ("dropbox: a lost finish does not look for the file", DB, '            found = self.find_file(commit["path"])\n            if found is not None and found.get("content_hash") == want:\n                return found\n            return self._content_call("files/upload_session/finish"', '            found = self.find_file(commit["path"])\n            if False:\n                return found\n            return self._content_call("files/upload_session/finish"', [DBT], ["finish_whose_answer_was_lost"], "the finish would be sent twice"),
    ("dropbox: a different hash is accepted", DB, "if got != want:", "if False:", [DBT], ["stored_file_whose_hash"], "a corrupted upload would be called verified"),
    ("dropbox: a wrong size is accepted", DB, 'if meta.get("size") != size:', "if False:", [DBT], ["without_a_hash_the_size"], "a short file would be called verified"),
    ("dropbox: autorename is not sent", DB, 'commit = {"path": path, "mode": mode, "autorename": autorename}', 'commit = {"path": path, "mode": mode, "autorename": False}', [DBT], ["autorename_makes_a_second_file"], "a conflicting name would fail instead of renaming"),
    ("dropbox: an existing link is not reused", DB, 'if err.tag != "shared_link_already_exists":\n                raise', "if False:\n                raise", [DBT], ["link_for_a_missing_file", "existing_one_is_reused"], "a second share would fail"),
    ("dropbox: the link lookup is not direct", DB, '"direct_only": True', '"direct_only": False', [DBT], ["existing_one_is_reused"], "a link to a parent folder could be returned for the file"),
    ("dropbox: a folder listing stops at the first page", DB, 'if not body.get("has_more"):\n                return out', "if True:\n                return out", [DBT], ["last_page_with_the_cursor"], "a big folder would be cut off"),
    ("dropbox: a folder cursor that does not advance is followed", DB, "if not out.cursor or out.cursor in seen:", "if not out.cursor:", [DBT], ["cursor_that_does_not_advance"], "a broken cursor would loop"),
    ("dropbox: the folder limit is not checked", DB, "if not 1 <= limit <= 2000:", "if False:", [DBT], ["last_page_with_the_cursor"], "the vendor would answer 400"),
    ("dropbox: a reset cursor is passed on", DB, 'if err.tag == "reset":', "if False:", [DBT], ["reset_cursor_is_refused", "watcher_moves"], "a reset would read as a plain error"),
    ("dropbox: the watcher commits without being told", DB, "if listing.cursor:\n            self.cursor = listing.cursor", "if False:\n            self.cursor = listing.cursor", [DBT], ["watcher_moves_its_cursor", "delivered_twice"], "a poll would be asked again for ever"),
    ("dropbox: a conflict is not typed", DB, "if err.status == 409:", "if False:", [DBT], ["add_never_overwrites", "link_for_a_missing_file"], "a conflict would read as a generic error"),
    ("dropbox: the conflict tag is the whole summary", DB, 'tag = summary.split("/")[0].rstrip(".") if summary', "tag = summary if summary", [DBT], ["add_never_overwrites", "reset_cursor_is_refused"], "prefix matching would not work"),
    ("dropbox: the error summary is not read", HTTP, 'if isinstance(body.get("error_summary"), str):', "if False:", [DBT], ["add_never_overwrites"], "a Dropbox error would carry no message"),
    ("dropbox: the challenge headers are dropped", DB, '{"Content-Type": "text/plain", "X-Content-Type-Options": "nosniff"}', "{}", [DBT], ["challenge_is_echoed"], "the challenge would be open to reflected script"),
    ("dropbox: a challenge without a value is echoed", DB, "if value is None:", "if False:", [DBT], ["challenge_is_echoed"], "an empty probe would crash the receiver"),
    ("dropbox: the webhook signature is not checked", DB, "if not given or not hmac.compare_digest(sign(self.app_secret, body), given):", "if False:", [DBT], ["signature_is_checked"], "anyone could trigger a folder read"),
    ("dropbox: an account named twice is handled twice", DB, "for account in dict.fromkeys(accounts):", "for account in accounts:", [DBT], ["each_distinct_account"], "one notice would do the work twice"),
    ("dropbox: a failed handler is acknowledged", DB, "return Reply(500 if failed else 200)", "return Reply(200)", [DBT], ["each_distinct_account"], "Dropbox would not send the notification again"),
    # -- Google Docs (google_docs.py)
    ("docs: an index counts characters, not UTF-16 units", GD, 'return len(text.encode("utf-16-le")) // 2', "return len(text)", [GDT], ["length_is_in_utf16", "empty_document_gets", "after_an_emoji", "random_appends"], "every range after an emoji would be wrong"),
    ("docs: the text goes in after the final newline", GD, "at = end - 1", "at = end", [GDT], ["empty_document_gets", "append_then_read_back"], "the vendor refuses the index"),
    ("docs: a half written paragraph is not closed", GD, 'prefix = "\\n" if paras and paras[-1][1] != "" else ""', 'prefix = ""', [GDT], ["half_written_last_paragraph", "random_appends"], "the heading would run onto the text before it"),
    ("docs: a style range is one unit short", GD, "length = u16len(text) + 1", "length = u16len(text)", [GDT], ["empty_document_gets", "append_then_read_back", "after_an_emoji"], "the newline would keep the old style"),
    ("docs: the trailing paragraph keeps the heading style", GD, '"endIndex": cursor + 1}, "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}', '"endIndex": cursor + 1}, "paragraphStyle": {"namedStyleType": "HEADING_1"}', [GDT], ["append_then_read_back", "random_appends"], "an empty heading would sit at the end"),
    ("docs: every block is normal text", GD, '"paragraphStyle": {"namedStyleType": _style(block)}', '"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}', [GDT], ["append_then_read_back", "empty_document_gets", "random_appends"], "headings would not be headings"),
    ("docs: inserts go lowest first", GD, "key=lambda p: (p[1][0], p[0]), reverse=True)", "key=lambda p: (p[1][0], p[0]), reverse=False)", [GDT], ["several_inserts_go_highest_first", "insert_many_writes"], "each insertion would move the next index"),
    ("docs: two inserts at one index swap", GD, "key=lambda p: (p[1][0], p[0]), reverse=True)", "key=lambda p: (p[1][0], -p[0]), reverse=True)", [GDT], ["two_inserts_at_one_index"], "text at one index would come out reversed"),
    ("docs: the write is not guarded by the revision", GD, 'if revision:\n            payload["writeControl"]', 'if False:\n            payload["writeControl"]', [GDT], ["carries_the_revision", "collaborator_who_wrote", "random_appends", "insert_many_writes"], "a collaborator's text could be overwritten"),
    ("docs: a lost answer is not settled by reading", GD, "if full_text(after) == expected and [p for p in paragraphs(after)][-len(blocks) - 1:-1] == [(_style(b), b.text) for b in blocks]:", "if False:", [GDT], ["lost_answer_is_settled_by_reading", "random_appends"], "the text would be appended twice"),
    ("docs: a refused write on an unchanged document is retried", GD, 'if str(after.get("revisionId") or "") == revision and not isinstance(err, OutcomeUnknown):\n                    raise', 'if False:\n                    raise', [GDT], ["refused_write_on_an_unchanged"], "a real error would be hidden by retries"),
    ("docs: the attempts are not bounded", GD, "for attempt in range(1, max_attempts + 1):", "for attempt in range(1, max_attempts + 2):", [GDT], ["keeps_changing"], "a busy document would loop on"),
    ("docs: the export is not checked to be a PDF", GD, 'if not data.startswith(b"%PDF-"):', "if False:", [GDT], ["pdf_export_asks"], "a sign-in page would be saved as the PDF"),
    ("docs: the export size is not checked", GD, "if len(data) > EXPORT_LIMIT:", "if False:", [GDT], ["export_over_the_limit"], "an oversized export would pass"),
    ("docs: every export refusal is a size error", GD, 'if "too large" in " ".join(err.messages).lower():', "if True:", [GDT], ["export_over_the_limit"], "a permission error would read as a size error"),
    ("docs: a trash that did not take is reported as done", GD, 'return state.get("trashed") is True', "return True", [GDT], ["trash_moves_the_file"], "a document would be called trashed that is not"),
    ("docs: the trash request sends false", GD, 'json={"trashed": True}', 'json={"trashed": False}', [GDT], ["trash_moves_the_file"], "nothing would be trashed"),
    ("docs: the export asks for another format", GD, 'params={"mimeType": PDF}', 'params={"mimeType": "text/plain"}', [GDT], ["pdf_export_asks"], "the vendor would send text, not a PDF"),
    ("docs: a block may hold a newline", GD, 'if "\\n" in text or "\\r" in text or "\\x0b" in text:', "if False:", [GDT], ["empty_or_holds_a_newline"], "one block would become two paragraphs and break every range"),
    ("docs: a heading level of 9 is sent", GD, "if not 1 <= block.level <= 6:", "if False:", [GDT], ["heading_level_outside"], "the vendor would refuse the batch"),
    ("docs: a document with no title is created", GD, "if not title.strip():", "if False:", [GDT], ["create_needs_a_title"], "an untitled document would be made"),
    # -- the dispute desk
    ("desk: a dispute under review is queued", DD, "if d.status.upper() != NEEDS_RESPONSE:", "if False:", [DDT], ["only_disputes_that_need_a_response", "random_worlds"], "evidence would be asked for on a dispute that needs none"),
    ("desk: a late deadline is not overdue", DD, "bucket = OVERDUE if seconds < 0 else", "bucket = OVERDUE if seconds < -3600 else", [DDT], ["each_edge_of_the_hours", "only_disputes_that_need_a_response"], "a dispute an hour late would still read as due soon"),
    ("desk: the soon window includes its limit", DD, "DUE_SOON if hours < soon_hours else ON_TRACK", "DUE_SOON if hours <= soon_hours else ON_TRACK", [DDT], ["each_edge_of_the_hours", "random_worlds"], "a dispute 72 hours away would be flagged early"),
    ("desk: hours round up instead of down", DD, "hours = int(seconds // 3600)", "hours = -int(-seconds // 3600)", [DDT], ["each_edge_of_the_hours", "only_disputes_that_need_a_response"], "59 minutes left would read as one whole hour"),
    ("desk: an unreadable deadline goes last", DD, "_BUCKET_RANK = {BAD_DEADLINE: 0,", "_BUCKET_RANK = {BAD_DEADLINE: 9,", [DDT], ["only_disputes_that_need_a_response", "random_worlds"], "a deadline that does not parse could hide an urgent dispute"),
    ("desk: a naive clock is accepted", DD, "if now.tzinfo is None:\n        raise ValueError", "if False:\n        raise ValueError", [DDT], ["naive_clock"], "a deadline would be read against a clock in another zone"),
    ("desk: a date with no offset is refused", DD, "return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)", "return moment", [DDT], ["no_offset_is_read_as_utc", "random_worlds"], "comparing a naive and an aware moment would crash the queue"),
    ("desk: an order date counts as the order confirmation", DD, 'if key in ("order_confirmation", "refund_record", "customer_messages"):\n            return False', 'if key in ("order_confirmation", "refund_record", "customer_messages"):\n            return bool(self.ordered_at)', [DDT], ["held_only_when_the_thing_itself"], "a person would send no confirmation, being told it is held"),
    ("desk: a typed delivery date counts as proof", DD, "return bool(self.delivery_reported)", "return bool(self.delivery_reported or self.delivered_at)", [DDT], ["held_only_when_the_thing_itself", "typed_date_is_only_noted"], "a date typed from memory would read as the carrier's scan"),
    ("desk: a noted item is not said", DD, "tuple(k for k in missing if facts.noted(k))", "()", [DDT], ["held_only_when_the_thing_itself", "typed_date_is_only_noted"], "a typed fact would seem to have been lost"),
    ("desk: an unknown reason is called known", DD, "return Checklist(name or \"UNSPECIFIED\", False, _GENERAL, True)", "return Checklist(name or \"UNSPECIFIED\", True, _GENERAL, True)", [DDT], ["unknown_or_missing_reason"], "a new Shopify reason would pass as one we planned for"),
    ("desk: a fraud claim does not ask for the AVS and CVV check", DD, '"FRAUDULENT": ("order_confirmation", "avs_cvv", "customer_ip",', '"FRAUDULENT": ("order_confirmation", "customer_ip",', [DDT], ["held_only_when_the_thing_itself", "packet_splits", "never_loses_or_repeats", "every_documented_reason"], "the strongest piece of evidence against a fraud claim would be left off the list"),
    ("desk: the AVS check needs only one of the two", DD, "return bool(self.avs_result) and bool(self.cvv_result)", "return bool(self.avs_result) or bool(self.cvv_result)", [DDT], ["packet_splits"], "half a card check would count as the whole"),
    ("desk: an accepted dispute is not a loss", DD, "CONCEDED = frozenset({LOST, ACCEPTED})", "CONCEDED = frozenset({LOST})", [DDT], ["stats_count_exactly", "random_worlds"], "a dispute the merchant gave up would be left out of the win rate"),
    ("desk: the win rate rounds up", DD, "(by_status.get(WON, 0) * 100) // decided if decided else None", "-(-(by_status.get(WON, 0) * 100) // decided) if decided else None", [DDT], ["win_rate_rounds_down", "random_worlds"], "33.3 percent would be reported as 34"),
    ("desk: money is pooled across currencies", DD, "bucket[d.currency] = bucket.get(d.currency, 0) + d.amount", 'bucket["ANY"] = bucket.get("ANY", 0) + d.amount', [DDT], ["never_mix_currencies", "random_worlds"], "euros and dollars would be added into one figure"),
    ("desk: a tie in the root causes is not broken by name", DD, "key=lambda kv: (-kv[1], kv[0])", "key=lambda kv: -kv[1]", [DDT], ["tie_in_the_root_causes"], "two reasons with the same count could swap places between runs"),
    ("desk: a status the page does not list is counted as handled", DD, "[d for d in items if d.status.upper() not in KNOWN_STATUSES]", "[]", [DDT], ["random_worlds", "returns_a_status_it_does_not_know"], "a new Shopify status would vanish from the desk"),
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
