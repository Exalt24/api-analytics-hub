# LIFESPAN: permanent (the repo's own mutation check for app/orchestration: the Asana and Azure DevOps clients, the webhook receiver, failure to ticket, the spend throttle and the gates)
"""Mutation control for app/orchestration/.

It follows tests/mutation_check_fulfillment.py: break one guard at a time and require a test it NAMES to go red, so a guard is not "covered" by an unrelated test that happens to break.
It needs no database and no network beyond loopback (the stand-in servers). It runs the suite(s) listed for each guard with `-x`, so a killed mutant stops at its first red test.

THIS EDITS app/orchestration/*.py IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the repository, never in a
tree a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and SIGTERM all restore the files first.

    python tests/mutation_check_orchestration.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_orchestration.py --match spend,gate   only the guards whose name holds a word
    python tests/mutation_check_orchestration.py                      every guard

An argument it does not know is refused with exit 2, and nothing is edited. NOT mutated, because the change is invisible to any test (an equivalent mutant): the constant time compare of the
signature (`hmac.compare_digest` against `==` gives the same answers, only the timing differs) the key order of an event's canonical JSON (the tests only build events in one order) and the Azure DevOps closed state read when a ticket is adopted (`is_closed` reads the same fact again on the repeat path, so the answer cannot differ).
"""
from __future__ import annotations

import argparse
import os
import signal
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
O = ROOT / "app" / "orchestration"
HTTP, ASANA, ADO, LEDGER, WEBHOOK = O / "http.py", O / "asana.py", O / "ado.py", O / "ledger.py", O / "webhook.py"
FLOW, SPEND, GATES, REPORT, RESOLUTION = O / "failure_ticket.py", O / "spend.py", O / "gates.py", O / "pipeline_report.py", O / "resolution.py"
LINEAR, LWEB = O / "linear.py", O / "linear_webhook.py"
JIRA, JWEB = O / "jira.py", O / "jira_webhook.py"
T = "tests/test_orch_"
CLIENT, HOOK, TICKET, SPENDT, ADOT, SCRIPTS = (T + "asana_client.py", T + "webhook.py", T + "failure_ticket.py", T + "spend.py", T + "ado_client.py", T + "scripts.py")
LCLIENT, LHOOK, LFLOW = T + "linear_client.py", T + "linear_webhook.py", T + "linear_flow.py"
JCLIENT, JHOOK, JFLOW = T + "jira_client.py", T + "jira_webhook.py", T + "jira_flow.py"
BASELINE_TIMEOUT_SECONDS = 400
MUTANT_TIMEOUT_SECONDS = 300


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (name, file, old text, new text, suites, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # -- one failure, one ticket
    ("a GUID stays in the fingerprint", FLOW, '[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}', '[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{99}', [TICKET], ["changes_on_every_run"], "a correlation id would open a new ticket on every run"),
    ("a long request id stays in the fingerprint", FLOW, '[A-Za-z0-9]{20,}', '[A-Za-z0-9]{99,}', [TICKET], ["changes_on_every_run"], "a request id would open a new ticket on every run"),
    # -- the request loop and the Asana client
    ("retry wait is a guess, not Retry-After", HTTP, 'wait = parse_retry_after(response.headers.get("Retry-After"), default_wait)', "wait = default_wait", [CLIENT], ["429_waits_exactly"], "a client that retries early is punished by the vendor"),
    ("no default wait when Retry-After is missing", HTTP, "default_wait: float = 1.0", "default_wait: float = 0.0", [CLIENT], ["documented_default"], "an unannounced 429 would be hammered"),
    ("a wait past the cap is slept", HTTP, "if wait > max_wait or last:", "if last:", [CLIENT], ["longer_than_the_cap"], "one caller could hold a worker for minutes"),
    ("retry budget ignored", HTTP, "last = attempt > max_retries", "last = False", [CLIENT], ["retries_run_out", "never_exceeds_its_budget"], "a dead vendor would be retried for ever"),
    ("create resent after a 5xx", HTTP, 'if method not in allowed:\n                raise OutcomeUnknown("%s %s answered', 'if False:\n                raise OutcomeUnknown("%s %s answered', [CLIENT],
     ["not_resent_after_a_5xx", "never_resends_a_post"], "a lost answer would become two tickets"),
    ("create resent after a dropped connection", HTTP, 'if method not in allowed:\n                raise OutcomeUnknown("%s %s got no answer', 'if False:\n                raise OutcomeUnknown("%s %s got no answer', [CLIENT],
     ["answer_was_lost", "never_resends_a_post"], "a lost answer would become two tickets"),
    ("401 is not an auth error", HTTP, "if status in (401, 403):", "if status in (403,):", [CLIENT], ["wrong_token_is_an_auth_error"], "a revoked token would look like a bad request"),
    ("read backoff is not doubled", HTTP, "sleep(backoff * 2 ** (attempt - 1))", "sleep(backoff)", [CLIENT], ["dropped_read_is_retried"], "a struggling vendor would be hit at a steady rate"),
    ("page size not clamped", ASANA, 'max(1, min(int(limit), MAX_PAGE))', "int(limit)", [CLIENT], ["clamped_to_100"], "a big limit is a 400 from the vendor"),
    ("offset not passed back", ASANA, 'params = {**params, "offset": nxt["offset"]}', "params = {**params}", [CLIENT], ["listing_pages", "never_ends"], "the first page would be read again and again"),
    ("page guard removed", ASANA, "for _ in range(MAX_PAGES):", "while True:", [CLIENT], ["never_ends"], "a next_page that never ends would loop for ever"),
    ("listing asks for every field", ASANA, '"opt_fields": opt_fields, "limit"', '"opt_fields": "name,completed,notes,custom_fields,followers", "limit"', [CLIENT], ["only_for_the_fields"], "the cost limiter charges for every field"),
    ("token not sent as a bearer", ASANA, '"Authorization": "Bearer " + token', '"Authorization": token', [CLIENT], ["create_comment_set_field", "wrong_token"], "every call would be refused"),
    ("a task with no home is sent", ASANA, "if not project_gid and not workspace_gid:", "if False:", [CLIENT], ["needs_a_project_or_a_workspace"], "the vendor would answer 400 after a round trip"),
    ("body not wrapped in data", ASANA, 'kwargs["json"] = {"data": data}', 'kwargs["json"] = data', [CLIENT], ["create_comment_set_field", "bad_request"], "the vendor reads only the data key"),
    # -- the webhook receiver and the ledger
    ("signature not checked", WEBHOOK, "if not signature or not hmac.compare_digest(sign(secret, body), signature.strip()):", "if False:", [HOOK], ["not_signed_correctly", "seeded_worlds"], "a forged delivery would reach the handler"),
    ("signature over a reserialised body", WEBHOOK, "hmac.compare_digest(sign(secret, body), signature.strip())",
     'hmac.compare_digest(sign(secret, json.dumps(json.loads(body.decode("utf-8"))).encode("utf-8")), signature.strip())', [HOOK], ["raw_bytes"], "a real delivery's bytes would not verify"),
    ("handshake accepts another secret", WEBHOOK, "if hmac.compare_digest(stored, offered):", "if True:", [HOOK], ["another_secret_cannot_replace"], "a stranger could swap the shared secret"),
    ("handshake overwrites an established secret", WEBHOOK, "if stored is None:", "if True:", [HOOK], ["another_secret_cannot_replace"], "a stranger could swap the shared secret"),
    ("handshake does not echo the secret", WEBHOOK, 'return Reply(200, {"X-Hook-Secret": offered})', "return Reply(200)", [HOOK], ["handshake_echoes", "real_http_handshake"], "Asana would not create the webhook"),
    ("handshake for an unknown hook", WEBHOOK, 'if hook is None:\n            self.ledger.audit("receiver", "refused_unknown_hook"', 'if hook is None and "x-hook-secret" not in h:\n            self.ledger.audit("receiver", "refused_unknown_hook"', [HOOK],
     ["unknown_hook"], "anyone could register a secret for any path"),
    ("delivery accepted before the handshake", WEBHOOK, "if secret is None:\n            self.ledger.audit(\"receiver\", \"refused_before_handshake\"", "if False:\n            self.ledger.audit(\"receiver\", \"refused_before_handshake\"", [HOOK],
     ["before_the_handshake"], "an unsigned delivery would be judged against no secret"),
    ("redelivered event handled again", LEDGER, 'if row["status"] == "failed" or (row["status"] == "running" and (row["lease_until"] or 0) <= now):', "if True:", [HOOK], ["redelivered_event", "seeded_worlds"], "Asana resends, and the effect would be repeated"),
    ("event lease ignored", LEDGER, '(row["status"] == "running" and (row["lease_until"] or 0) <= now)', '(row["status"] == "running")', [HOOK], ["same_moment", "worker_died"], "two copies at once, or a dead worker's event stuck for ever"),
    ("dead letter never reached", LEDGER, "MAX_ATTEMPTS = 5", "MAX_ATTEMPTS = 5000", [HOOK], ["five_tries", "seeded_worlds"], "an event that can never apply would be retried for ever"),
    ("dead letter answered 500", WEBHOOK, 'retry_later = retry_later or status == "failed"', "retry_later = True", [HOOK], ["five_tries"], "Asana would resend a dead event for 24 hours"),
    ("failed handler answered 200", WEBHOOK, 'retry_later = retry_later or status == "failed"', "retry_later = False", [HOOK], ["five_tries", "neighbours"], "Asana would not resend an event that failed"),
    ("one bad event stops the others", WEBHOOK, 'retry_later = retry_later or status == "failed"\n                continue', 'retry_later = retry_later or status == "failed"\n                break', [HOOK], ["neighbours"], "one poisoned event would block its neighbours"),
    ("malformed body accepted", WEBHOOK, "if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):", "if False:", [HOOK], ["malformed_body"], "text would be handled as events"),
    ("heartbeat not recognised", WEBHOOK, "        if not events:\n", "        if False:\n", [HOOK], ["heartbeat"], "the 24 hour webhook deletion would go unnoticed"),
    ("body size cap removed", WEBHOOK, "if len(body) > MAX_BODY:", "if False:", [HOOK], ["over_the_cap"], "an unbounded body would be read and hashed"),
    ("retired hook not answered 410", WEBHOOK, 'if hook["state"] == "retired":', "if False:", [HOOK], ["retired_hook"], "Asana would keep a retired webhook alive"),
    ("audit rows can be updated", LEDGER, "create trigger if not exists audit_no_update before update on audit begin select raise(abort, 'the audit trail is append only'); end;\n", "", [HOOK], ["cannot_be_updated"], "the trail would be rewritable"),
    ("audit rows can be deleted", LEDGER, "create trigger if not exists audit_no_delete before delete on audit begin select raise(abort, 'the audit trail is append only'); end;\n", "", [HOOK], ["cannot_be_updated"], "the trail would be rewritable"),
    ("audit rows do not chain", LEDGER, 'prev = last["hash"] if last else GENESIS', "prev = GENESIS", [HOOK], ["seeded_worlds", "genesis", "stand_in_asana_creates", "cannot_be_updated"], "a removed row would leave no mark"),
    ("audit edit not detected", LEDGER, 'if row["hash"] != row_hash(row["prev_hash"], row["ts"], row["actor"], row["action"], row["subject"], row["detail"]):', "if False:", [HOOK], ["cannot_be_updated"], "an edited row would pass"),
    ("audit gap not detected", LEDGER, 'if row["id"] != expected_id:', "if False:", [HOOK], ["removing_or_reordering"], "a removed row would pass"),
    # -- failure to ticket
    ("fingerprint ignores the stage", FLOW, "report.stage.strip().lower()", '""', [TICKET], ["another_stage_or_pipeline"], "two stages failing alike would share one ticket"),
    ("fingerprint ignores the pipeline", FLOW, "report.pipeline.strip().lower()", '""', [TICKET], ["another_stage_or_pipeline"], "two pipelines failing alike would share one ticket"),
    ("numbers are not normalised", FLOW, '(re.compile(r"\\d+"), "<n>"),', '(re.compile(r"\\d{9,}"), "<n>"),', [TICKET], ["noisy_variants"], "every run would be a new ticket"),
    ("hashes are not normalised", FLOW, '(re.compile(r"\\b[0-9a-fA-F]{7,}\\b"), "<hex>"),\n', "", [TICKET], ["removes_what_changes"], "every commit would be a new ticket"),
    ("every line counts, not the error lines", FLOW, "return (hits or lines)[-limit:]", "return lines[-limit:]", [TICKET], ["only_the_error_lines"], "chatter after the error would change the fingerprint"),
    ("log not redacted", FLOW, "log = redact(report.log_text)", "log = report.log_text", [TICKET], ["redacted_cut_log"], "a token in a log would be posted into a ticket"),
    ("log not cut", FLOW, "if len(log) > self.max_log_chars:", "if False:", [TICKET], ["redacted_cut_log"], "a huge log would be posted whole"),
    ("repeat not recognised", FLOW, 'row["state"] in ("open", "closed")', 'row["state"] in ("closed",)', [TICKET], ["comments_once_per_gap", "comment_spacing"], "every repeat would stall as deferred"),
    ("no look by tag before a create", FLOW, "found = self.sink.find(fp)", "found = None", [TICKET], ["lost_answer", "wiped_ledger"], "a lost answer or a lost ledger would become a second ticket"),
    ("closed ticket not reopened", FLOW, 'if row["state"] == "closed" or self.sink.is_closed(ref):', "if False:", [TICKET], ["reopened_when", "seeded_worlds"], "a returned failure would sit in a closed ticket"),
    ("comment gap ignored", FLOW, 'due = reopened or row["last_comment_at"] is None or now - row["last_comment_at"] >= self.comment_gap', "due = True", [TICKET], ["comment_spacing", "once_per_gap"], "a pipeline failing every minute would flood the ticket"),
    ("repeat never commented", FLOW, 'due = reopened or row["last_comment_at"] is None or now - row["last_comment_at"] >= self.comment_gap', "due = reopened", [TICKET], ["comments_once_per_gap", "comment_spacing"], "a recurring failure would leave no trace in the ticket"),
    ("lease kept after a refusal", FLOW, "self.ledger.release_ticket(fp)", "pass", [TICKET], ["lets_go_of_the_lease"], "a bad token would block the next failure for 30 seconds"),
    ("lease ignored", LEDGER, 'if row["state"] == "creating" and (row["lease_until"] or 0) <= now:', 'if row["state"] == "creating":', [TICKET], ["lost_answer"], "two workers could both create"),
    ("Asana tag lookup finds nothing", FLOW, 'if tag in (task.get("name") or ""):', "if False:", [TICKET], ["lost_answer", "wiped_ledger"], "a lost ledger would make duplicates"),
    ("Asana closed state not read", FLOW, 'return bool(self.client.get_task(ref, "completed").get("completed"))', "return False", [TICKET], ["reopened_when", "seeded_worlds"], "a ticket closed in Asana would not be reopened"),
    ("Asana reopen does nothing", FLOW, "self.client.update_task(ref, completed=False)", "pass", [TICKET], ["reopened_when"], "a returned failure would sit in a closed task"),
    ("Azure DevOps reopen does nothing", FLOW, "self.client.set_state(int(ref), self.open_state)", "pass", [TICKET], ["reopened_when"], "a returned failure would sit in a closed work item"),
    ("occurrence count not written", FLOW, "counter(ref, count)", "pass", [TICKET], ["occurrence_count"], "the custom field would stay at one"),
    ("title carries no fingerprint tag", FLOW, 'return ("[%s] %s failed in %s [%s]" % (tag_for(fp),', 'return ("%s %s failed in %s [%s]" % ("x",', [TICKET], ["lost_answer", "wiped_ledger", "first_failure_creates_one_ticket"], "the ticket could not be found again"),
    ("timeline reports every task", REPORT, 'str(r.get("result", "")).lower() != "failed"', 'str(r.get("result", "")).lower() != "nothing"', [SCRIPTS], ["only_failed_tasks", "never_files_a_ticket_about_itself"], "passing tasks would become tickets"),
    ("stage not found", REPORT, 'if node.get("type") == "Stage":', 'if node.get("type") == "Phase":', [SCRIPTS], ["only_failed_tasks", "no_stage"], "the ticket would not say which stage failed"),
    ("log head kept, not the tail", REPORT, "fetch_log(int(log_id))[-MAX_LOG_CHARS:]", "fetch_log(int(log_id))[:MAX_LOG_CHARS]", [SCRIPTS], ["only_failed_tasks"], "the error is at the end of a log"),
    ("closing in Asana not recorded", RESOLUTION, 'state = "closed" if task.get("completed") else "open"', 'state = "open"', [SCRIPTS], ["completing_a_ticket"], "a closed ticket would never be reopened"),
    ("deleted ticket not forgotten", RESOLUTION, "self.ledger.forget_ticket(fp)", "pass", [SCRIPTS], ["deleted_in_asana", "vanished"], "the next failure would find no ticket and make none"),
    # -- the Azure DevOps client
    ("PAT sent with a user name", ADO, 'base64.b64encode((":" + pat).encode("utf-8"))', 'base64.b64encode(("user:" + pat).encode("utf-8"))', [ADOT], ["empty_user_name"], "Azure DevOps expects the empty user name"),
    ("wrong patch media type", ADO, 'PATCH_CT = {"Content-Type": "application/json-patch+json"}', 'PATCH_CT = {"Content-Type": "application/json"}', [ADOT], ["json_patch_body", "comment_is_a_history", "empty_user_name"], "work item writes are refused without it"),
    ("tag lookup not quoted", ADO, 'safe = tag.replace("\'", "\'\'")', "safe = tag", [ADOT], ["cannot_break_out"], "a quote would end the WIQL string"),
    ("tags joined with a comma", ADO, '"; ".join(tags)', '", ".join(tags)', [ADOT], ["json_patch_body"], "tags are separated by a semicolon"),
    ("HTML sign in page accepted", ADO, 'if "text/html" in response.headers.get("content-type", ""):', "if False:", [ADOT], ["sign_in_page"], "a refused token would parse as an empty answer"),
    ("Retry-After on a 200 ignored", ADO, "if advised is not None:", "if False:", [ADOT], ["ordinary_200"], "Azure DevOps delays a caller that does not slow down"),
    # -- the spend detector and the throttle
    ("baseline is the mean, not the median", SPEND, "baseline = median_int(history)", "baseline = sum(history) // len(history)", [SPENDT], ["median", "agrees_with_the_reference", "spike_at_twice"], "one earlier spike would hide the next"),
    ("floor ignored", SPEND, "if cost >= baseline * ratio and cost - baseline >= floor and cost > baseline:", "if cost >= baseline * ratio and cost > baseline:", [SPENDT], ["floor_stops"], "a 3 cent day would be a spike"),
    ("ratio boundary excluded", SPEND, "if cost >= baseline * ratio and", "if cost > baseline * ratio and", [SPENDT], ["twice_the_baseline", "agrees_with_the_reference"], "exactly twice the baseline is a spike"),
    ("history minimum ignored", SPEND, "if len(history) < min_history:", "if False:", [SPENDT], ["enough_history", "agrees_with_the_reference", "spike_at_twice"], "the first days would be judged with no baseline"),
    ("empty days skipped", SPEND, "return [(first + timedelta(days=i), daily.get(first + timedelta(days=i), 0)) for i in range((last - first).days + 1)]", "return sorted(daily.items())", [SPENDT], ["zero_spend"], "a quiet stretch would not lower the baseline"),
    ("window ignored", SPEND, "history = [c for _, c in series[max(0, i - window):i]]", "history = [c for _, c in series[:i]]", [SPENDT], ["window_looks_back", "agrees_with_the_reference", "zero_spend"], "an old level would hold the baseline"),
    ("pause ratio boundary excluded", SPEND, "flag.ratio >= budget.pause_ratio", "flag.ratio > budget.pause_ratio", [SPENDT], ["runaway_at_five"], "a day at exactly the pause ratio would only be capped"),
    ("zero baseline can pause", SPEND, "if flag.baseline > 0 and flag.ratio >= budget.pause_ratio:", "if flag.ratio >= budget.pause_ratio:", [SPENDT], ["zero_baseline"], "a new service's first day would stop the agent"),
    ("monthly cap boundary excluded", SPEND, "if mtd >= budget.monthly_cap:", "if mtd > budget.monthly_cap:", [SPENDT], ["exactly_at_the_cap"], "a budget spent to the cent would not stop the agent"),
    ("projection ignored", SPEND, "if projected > budget.monthly_cap:", "if False:", [SPENDT], ["projects_past_the_cap", "stricter_cap"], "a month on course to overspend would not be capped"),
    ("the stricter cap not taken", SPEND, "daily_cap = allowed if daily_cap is None else min(daily_cap, allowed)", "daily_cap = allowed", [SPENDT], ["stricter_cap", "roomier_budget"], "the looser cap would win"),
    ("cap ratio ignored", SPEND, "daily_cap = max(int(flag.baseline * budget.cap_ratio), floor)", "daily_cap = max(int(flag.baseline), floor)", [SPENDT], ["capped_at_a_multiple"], "the cap would ignore the budget's own ratio"),
    ("month to date spans months", SPEND, "if (d.year, d.month) == (today.year, today.month))", "if True)", [SPENDT], ["month_of_the_latest_day"], "last month's spend would count against this month"),
    ("two currencies accepted", SPEND, "if len(currencies) > 1:", "if False:", [SPENDT], ["a_reason"], "euros would be added to dollars"),
    ("money rounded half even", SPEND, "rounding=ROUND_HALF_UP", "rounding=ROUND_HALF_EVEN", [SPENDT], ["half_up", "both_date_formats"], "this hub rounds half up everywhere"),
    ("US date format dropped", SPEND, '"%m/%d/%Y", ', "", [SPENDT], ["both_date_formats"], "an Enterprise Agreement export would not read"),
    ("pause has the cap's exit code", SPEND, '{"allow": 0, "cap": 10, "pause": 20}', '{"allow": 0, "cap": 10, "pause": 10}', [SPENDT], ["exit_with_the_decision", "runaway"], "a pipeline could not tell pause from cap"),
    ("group names not sorted by size", SPEND, "return sorted(out, key=lambda item: item[1].cost - item[1].baseline, reverse=True)", "return out", [SPENDT], ["name_the_service"], "the biggest cause would not come first"),
    # -- the gates
    ("missing metric passes", GATES, 'if name not in current:\n            failures.append', 'if False:\n            failures.append', [ADOT], ["not_reported", "reference"], "a measurement that stopped would pass"),
    ("direction swapped", GATES, 'limit = base * (1 + tol / 100) if better == "lower" else base * (1 - tol / 100)', 'limit = base * (1 - tol / 100) if better == "lower" else base * (1 + tol / 100)', [ADOT], ["inside_tolerance", "reference"], "a gain would be a regression"),
    ("tolerance boundary excluded", GATES, 'worse = value > limit if better == "lower" else value < limit', 'worse = value >= limit if better == "lower" else value <= limit', [ADOT], ["reference", "inside_tolerance"], "a run exactly at the limit is inside it"),
    ("NaN passes", GATES, " or not math.isfinite(value)", "", [ADOT], ["fails_closed"], "a broken measurement would pass"),
    ("a bool counts as a number", GATES, "if isinstance(value, bool) or not isinstance(value, (int, float))", "if not isinstance(value, (int, float))", [ADOT], ["fails_closed"], "True would be read as 1"),
    ("a malformed baseline passes", GATES, 'failures.append("%s: the baseline entry is malformed" % name)', "pass", [ADOT], ["malformed_baseline"], "a typo in the baseline would disable the gate"),
    ("approval type compared case sensitively", GATES, '(c.get("type") or {}).get("id") or "").lower()', '(c.get("type") or {}).get("id") or "")', [ADOT], ["without_regard_to_case"], "the API's spelling of the id could change"),
    ("a disabled approval counts", GATES, 'and not c.get("isDisabled")]', "]", [ADOT], ["each_thing_a_human_gate_needs"], "a switched off gate would pass the audit"),
    ("self approval allowed when unset", GATES, 'if settings.get("requesterCannotBeApprover") is not True:', 'if settings.get("requesterCannotBeApprover") is False:', [ADOT], ["each_thing_a_human_gate_needs"], "an unset flag would pass"),
    ("no timeout passes", GATES, 'if not isinstance(c.get("timeout"), int) or c["timeout"] <= 0:', "if False:", [ADOT], ["each_thing_a_human_gate_needs"], "an unanswered request would wait for ever"),
    ("no approvers passes", GATES, 'if not settings.get("approvers"):', "if False:", [ADOT], ["each_thing_a_human_gate_needs"], "a gate nobody can open"),
    # -- the shared request loop, as the Linear client uses it
    ("a query is not retried like a read", HTTP, "allowed = IDEMPOTENT | {method} if idempotent else IDEMPOTENT", "allowed = IDEMPOTENT", [LCLIENT], ["5xx_on_a_create", "dropped_query"], "a dropped GraphQL query would not be retried"),
    ("a body that says rate limited is not one", HTTP, "limited = status == 429 or (rate_limited is not None and rate_limited(response))", "limited = status == 429", [LCLIENT], ["ratelimited_code_in_the_body"], "Linear's RATELIMITED code would be an error, not a wait"),
    ("a limited 2xx is returned as an answer", HTTP, "if 200 <= status < 300 and not limited:", "if 200 <= status < 300:", [LCLIENT], ["ratelimited_code_in_the_body"], "a RATELIMITED body with status 200 would be read as data"),
    ("the answer's body is dropped from an error", HTTP, "raise ApiError(status, error_messages(response), body=response.text[:2000])", "raise ApiError(status, error_messages(response))", [LCLIENT], ["schema_error_carries"], "the error codes of a 400 would be lost"),
    # -- the Linear client and sink
    ("key sent as a bearer", LINEAR, 'headers={"Authorization": api_key,', 'headers={"Authorization": "Bearer " + api_key,', [LCLIENT], ["key_is_sent_as_it_is"], "Linear answers a Bearer personal key with a 400"),
    ("a bearer key is accepted", LINEAR, 'if api_key.lower().startswith("bearer "):', "if False:", [LCLIENT], ["already_says_bearer"], "the mistake would reach the API instead of the caller"),
    ("errors in a 200 body are ignored", LINEAR, "        if messages:\n            if any(c in", "        if False:\n            if any(c in", [LCLIENT], ["does_not_exist_is_an_error"], "a missing issue answers 200 with errors"),
    ("not found is not recognised", LINEAR, 'm.startswith("Entity not found")', 'm.startswith("Entity gone")', [LCLIENT], ["does_not_exist_is_an_error"], "a deleted issue could not be told from another failure"),
    ("4xx error codes dropped", LINEAR, "if 400 <= exc.status < 500 and codes:", "if False:", [LCLIENT], ["schema_error_carries"], "the vendor's error code would be lost"),
    ("success flag not read", LINEAR, 'result.get("success") is not True', 'result.get("success") is None', [LCLIENT], ["does_not_report_success"], "a refused mutation would look done"),
    ("RATELIMITED not recognised", LINEAR, 'return "RATELIMITED" in codes', "return False", [LCLIENT], ["ratelimited_code_in_the_body"], "the limit would be an error, not a wait"),
    ("a query is not marked safe to resend", LINEAR, "return self.gql(VIEWER, idempotent=True)[\"viewer\"]", "return self.gql(VIEWER)[\"viewer\"]", [LCLIENT], ["5xx_on_a_create_is_outcome_unknown_and_on_a_query"], "a query hit by a 5xx would fail instead of retrying"),
    ("a state change is not resent after a dropped answer", LINEAR, '{"id": issue_id, "input": fields}, idempotent=True)', '{"id": issue_id, "input": fields})', [LCLIENT], ["dropped_query_is_retried"], "a reopen would fail on a blip"),
    ("an issue create is resent", LINEAR, 'self.gql(CREATE_ISSUE, {"input": issue_input})', 'self.gql(CREATE_ISSUE, {"input": issue_input}, idempotent=True)', [LCLIENT], ["create_whose_answer_was_lost"], "a lost answer would become two issues"),
    ("a comment is resent", LINEAR, 'self.gql(CREATE_COMMENT, {"input": {"issueId": issue_id, "body": body}})', 'self.gql(CREATE_COMMENT, {"input": {"issueId": issue_id, "body": body}}, idempotent=True)', [LCLIENT], ["comment_whose_answer_was_lost"], "a lost answer would become two comments"),
    ("a spent budget is not waited for", LINEAR, "            if remaining > 0:\n                continue", "            if True:\n                continue", [LCLIENT], ["spent_budget_in_the_headers"], "the client would run into the 429 it was warned about"),
    ("a reset past the cap is slept", LINEAR, "if wait > self._max_wait:", "if False:", [LCLIENT], ["later_than_the_cap"], "one caller could hold a worker for an hour"),
    ("a reset in the past is waited for", LINEAR, "            if wait <= 0:", "            if False:", [LCLIENT], ["reset_in_the_past"], "a negative sleep or a pointless wait"),
    ("the reset header is not read", LINEAR, '"x-ratelimit-requests-reset"', '"x-ratelimit-requests-resets"', [LCLIENT], ["spent_budget_in_the_headers", "later_than_the_cap"], "the budget would never be known"),
    ("a page of 250 issues is asked for", LINEAR, "issues(first: 50, after: $after,", "issues(first: 250, after: $after,", [LCLIENT], ["documented_default"], "the complexity of the query would multiply by five"),
    ("the cursor is not passed back", LINEAR, 'after = info["endCursor"]', "after = None", [LCLIENT], ["label_search_is_paged", "never_ends"], "the first page would be read again and again"),
    ("the page guard is removed", LINEAR, "for _ in range(MAX_PAGES):\n            page = self.gql(FIND_ISSUES", "while True:\n            page = self.gql(FIND_ISSUES", [LCLIENT], ["never_ends"], "a cursor that never ends would loop for ever"),
    ("closed means completed only", LINEAR, 'CLOSED_TYPES = ("completed", "canceled")', 'CLOSED_TYPES = ("completed",)', [LFLOW, LCLIENT], ["closed_or_canceled_issue", "finds_a_ticket_by_its_label"], "a canceled issue would be left canceled"),
    ("reopen goes to backlog first", LINEAR, 'REOPEN_TYPES = ("unstarted", "started", "backlog")', 'REOPEN_TYPES = ("backlog", "started", "unstarted")', [LCLIENT], ["first_unstarted_status"], "a reopened failure would sit in the backlog"),
    ("the states are read every time", LINEAR, "if self._reopen_state is None:", "if True:", [LCLIENT], ["states_are_read_once"], "every reopen would cost a query"),
    ("a label is made on every create", LINEAR, "return found if found is not None else self.client.create_label(self.team_id, tag, self.label_color)", "return self.client.create_label(self.team_id, tag, self.label_color)", [LCLIENT], ["label_is_made_once"], "the second failure would be refused as a duplicate label"),
    ("the label is not the fingerprint tag", LINEAR, 'return "fp-" + fingerprint', 'return "x-" + fingerprint', [LFLOW], ["fingerprint_label"], "the issue could not be found again by its fingerprint"),
    ("the webhook secret is not sent", LINEAR, '"teamId": team_id, "secret": secret,', '"teamId": team_id,', [LCLIENT], ["secret_we_chose"], "Linear would generate a secret the receiver does not know"),
    # -- the Linear webhook receiver
    ("signature not checked", LWEB, "if not signature or not hmac.compare_digest(sign(secret, body), signature.lower()):", "if False:", [LHOOK], ["no_signature_or_a_wrong_one", "raw_bytes", "seeded_worlds"], "a forged delivery would reach the handler"),
    ("signature over a reserialised body", LWEB, "hmac.compare_digest(sign(secret, body), signature.lower())", 'hmac.compare_digest(sign(secret, json.dumps(json.loads(body.decode("utf-8"))).encode("utf-8")), signature.lower())', [LHOOK], ["raw_bytes"], "a real delivery's bytes would not verify"),
    ("an upper case hex signature is refused", LWEB, "hmac.compare_digest(sign(secret, body), signature.lower())", "hmac.compare_digest(sign(secret, body), signature)", [LHOOK], ["upper_case_hex"], "hex has two spellings"),
    ("the minute edge is outside", LWEB, "if skew > self.max_skew_ms:", "if skew >= self.max_skew_ms:", [LHOOK], ["timestamp_window"], "a delivery exactly a minute old is inside it"),
    ("no freshness window", LWEB, "if skew > self.max_skew_ms:", "if False:", [LHOOK], ["timestamp_window", "seeded_worlds"], "a recorded delivery could be replayed for ever"),
    ("only an old body is stale", LWEB, "skew = abs(self.clock() * 1000.0 - stamp)", "skew = self.clock() * 1000.0 - stamp", [LHOOK], ["timestamp_window", "seeded_worlds"], "a body dated in the future would pass"),
    ("a bool counts as a timestamp", LWEB, "if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):", "if not isinstance(stamp, (int, float)):", [LHOOK], ["no_numeric_timestamp"], "True would be read as 1"),
    ("a delivery with no id is keyed by nothing", LWEB, '"linear:" + (delivery_id.strip() if delivery_id and delivery_id.strip() else hashlib.sha256(body).hexdigest())', '"linear:" + (delivery_id.strip() if delivery_id else "none")', [LHOOK], ["keyed_by_its_body"], "two different bodies would be one delivery"),
    ("a repeated delivery is handled again", LWEB, 'if claim == "duplicate":', "if False:", [LHOOK], ["sent_again_with_the_same_id", "seeded_worlds"], "Linear retries and the effect would be repeated"),
    ("a failed handler is answered 200", LWEB, 'return Reply(500 if status == "failed" else 200)', "return Reply(200)", [LHOOK], ["failing_handler_is_answered_500", "keeps_failing"], "Linear would not retry an event that failed"),
    ("a dead letter is answered 500", LWEB, 'return Reply(500 if status == "failed" else 200)', "return Reply(500)", [LHOOK], ["keeps_failing"], "Linear would retry a dead event"),
    ("a retired hook is not answered 410", LWEB, 'if hook["state"] == "retired":', "if False:", [LHOOK], ["unknown_hook_a_retired"], "a retired webhook would stay alive"),
    ("the body size cap is removed", LWEB, "if len(body) > MAX_BODY:", "if False:", [LHOOK], ["unknown_hook_a_retired"], "an unbounded body would be read and hashed"),
    ("closed means completed only, for events", LWEB, 'closed_types: tuple[str, ...] = ("completed", "canceled")', 'closed_types: tuple[str, ...] = ("completed",)', [LHOOK], ["marks_the_ledger_closed_or_open"], "a canceled issue would stay open in the ledger"),
    ("a removed issue is not forgotten", LWEB, 'if event["action"] == "remove":', "if False:", [LHOOK], ["removed_issue_is_forgotten"], "the next failure would find no issue and make none"),
    ("other event types are handled", LWEB, 'if event.get("type") != "Issue" or event.get("action") not in ("update", "remove"):', 'if event.get("action") not in ("update", "remove"):', [LHOOK], ["other_issues_other_types"], "a comment event would change a ticket's state"),
    ("a vanished issue is not forgotten", LWEB, 'if getattr(exc, "not_found", False):', "if False:", [LHOOK], ["vanished_is_forgotten"], "the handler would fail for ever on a deleted issue"),
    ("the receiver serves the wrong path", WEBHOOK, 'parts[:2] != ["hooks", prefix]', 'parts[:2] != ["hooks", "asana"]', [LHOOK], ["over_real_http"], "Linear's deliveries would be answered 404"),
    # -- the Jira client, sink, receiver and handler
    ("jira basic auth sends the token alone", JIRA, '("%s:%s" % (email, api_token))', '("%s:%s" % ("", api_token))', [JCLIENT], ["basic_auth_carries"], "Jira reads the email and token pair"),
    ("jira takes a cleartext site", JIRA, 'if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):', "if False:", [JCLIENT], ["in_the_clear"], "the token would cross the network unencrypted"),
    ("jira project key is not checked", JIRA, "if not PROJECT_KEY.fullmatch(project_key):", "if False:", [JCLIENT], ["project_key_is_checked"], "a key with a quote would change the JQL"),
    ("jira adf keeps empty text nodes", JIRA, "if not line:\n                continue", "if False:\n                continue", [JCLIENT], ["never_makes_an_empty_text_node"], "Jira refuses an empty text node"),
    ("jira summary is not cut", JIRA, '" ".join(summary.split())[:SUMMARY_LIMIT]', "summary", [JCLIENT], ["one_line_of_255"], "a long or two line summary is a 400"),
    ("jira search stops at the first page", JIRA, 'if page.get("isLast") or not token:', "if True:", [JCLIENT], ["next_page_token"], "matches past page one would be missed"),
    ("jira search never gives up", JIRA, 'raise OrchestrationError("the search did not end after %d pages" % MAX_PAGES)', "return", [JCLIENT], ["never_ends"], "a looping token would pass as a complete answer"),
    ("jira search is not retried", JIRA, 'page = self._call("POST", "/search/jql", json=body, idempotent=True)', 'page = self._call("POST", "/search/jql", json=body)', [JCLIENT], ["retried_after_a_5xx"], "a read sent by POST is safe to resend"),
    ("jira create is resent", JIRA, 'return self._call("POST", "/issue", json={"fields": fields})', 'return self._call("POST", "/issue", json={"fields": fields}, idempotent=True)', [JCLIENT, JFLOW], ["never_resent", "not_by_a_second_issue"], "a lost answer would become two issues"),
    ("jira closed is read from the status name", JIRA, 'DONE = "done"', 'DONE = "Done"', [JCLIENT, JFLOW], ["new_category_first", "moved_back", "marks_the_ledger", "random_days"], "a finished status has many names, the category has one"),
    ("jira reopen prefers in progress", JIRA, 'REOPEN_CATEGORIES = ("new", "indeterminate")', 'REOPEN_CATEGORIES = ("indeterminate", "new")', [JCLIENT], ["new_category_first"], "a returned failure is not being worked on yet"),
    ("jira reopen moves an open issue", JIRA, "if not self.is_closed(ref):\n            return", "if False:\n            return", [JCLIENT], ["leaves_an_open_issue_alone"], "a person's own status would be overwritten"),
    ("a deleted ticket is never recreated", FLOW, "if not gone(exc):", "if True:", [JFLOW, TICKET, LFLOW], ["nobody_reported", "filed_again"], "one deleted ticket would fail the flow for ever"),
    ("a missing Linear label counts as a deleted issue", LINEAR, r'r"Entity not found: Issue\b"', 'r"Entity not found: Issue"', [LFLOW], ["only_a_missing_issue"], "an issue that exists would be filed again"),
    ("the password in an address is kept", FLOW, 'r"\\1<redacted>"),\n    (re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^', 'r"\\g<0>"),\n    (re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^', [TICKET], ["any_of_its_names"], "a database password would reach the ticket"),
    ("a secret is only known by its bare name", FLOW, r'_NAMED = (r"[\w.-]*(?:token|', r'_NAMED = (r"(?:token|', [TICKET], ["any_of_its_names"], "DB_PASSWORD and GITHUB_TOKEN would be posted"),
    ("an error's name is read as a secret's", FLOW, r'r"(?<!error)(?<!exception)(?<!warning)")', 'r"")', [TICKET], ["what_went_wrong"], "the ticket would lose the words that say what failed"),
    ("two jobs read before either writes", LEDGER, 'self._db.execute("begin immediate")', 'self._db.execute("begin")', [TICKET], ["second_job_waits", "chain"], "one job would crash and the audit chain would fork"),
    ("a stale search hands back a deleted ticket", FLOW, "if found is not None and found[0] == gone:", "if False:", [JFLOW], ["does_not_hand_it_back"], "the flow would recurse on a ticket that is gone"),
    ("jira error messages are dropped", HTTP, 'if isinstance(body.get("errorMessages"), list):', "if False:", [JCLIENT], ["jiras_own_words", "names_the_field"], "a refusal would not say why"),
    ("jira signature not checked", JWEB, 'if not signature or not hmac.compare_digest(sign(secret, body).encode("ascii"), signature.encode("utf-8")):', "if False:", [JHOOK], ["wrong_one_is_401", "over_real_http"], "a forged delivery would reach the handler"),
    ("jira accepts any signature method", JWEB, 'if header.startswith(PREFIX) else ""', 'if header.startswith(PREFIX) else header', [JHOOK], ["only_the_sha256_method"], "the sender would pick the check"),
    ("jira handles a retry twice", JWEB, 'if claim == "duplicate":', 'if claim == "never":', [JHOOK], ["handled_once"], "Jira retries carry the same identifier"),
    ("jira failed handler is answered 200", JWEB, 'return Reply(500 if status == "failed" else 200)', "return Reply(200)", [JHOOK], ["so_jira_retries"], "Jira retries a 5xx only"),
    ("jira delivery with no id is keyed by nothing", JWEB, 'key = "jira:" + (identifier or hashlib.sha256(body).hexdigest())', 'key = "jira:" + identifier', [JHOOK], ["keyed_by_its_body"], "two different bodies would be one delivery"),
    ("jira deleted issue is not forgotten", JWEB, 'if kind == "jira:issue_deleted":', "if False:", [JFLOW], ["forgets_a_deleted_issue"], "the ledger would keep a ticket that is gone"),
    ("jira status missing from an event is guessed", JWEB, "if not category:", "if False:", [JFLOW], ["reads_the_status"], "an open issue would be left marked closed, or the other way"),
]


def run_suites(suites: list[str], timeout: int = MUTANT_TIMEOUT_SECONDS):
    """(True when green, False when red, None when hung), and the names of the failed tests. A run that skipped tests is red: a mutant must not hide behind a missing piece."""
    # A compiled copy is reused when the source file's size and its modification time (to the second) are unchanged, and a fast machine writes one mutant over the previous one inside a second:
    # without this the tests can run the PREVIOUS mutant's code (seen on the Linux runner, which named an unexpected test). So no compiled copy of the code under test is ever kept.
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
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
