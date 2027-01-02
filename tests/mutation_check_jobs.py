# LIFESPAN: permanent (the repo's own mutation check for the job pipeline, run by hand)
"""Mutation control for the job pipeline: break each guard one at a time and prove the tests for it turn red.

It works on a COPY of the repository (app, tests, migrations, n8n, scripts), made in a temporary folder and deleted at the end, so a killed run leaves nothing weakened in
the real tree. Each mutant is one exact text replacement in one file; the named test files then run in the copy, and the mutant is KILLED when they fail. A mutant
whose text is not found in the file is an error, not a pass, so a refactor that moves a guard cannot quietly turn this into a check of nothing.

    python tests/mutation_check_jobs.py --check-targets       confirm every guard finds its text, run nothing
    python tests/mutation_check_jobs.py --match tailor,hitl   only the mutants whose name holds a word
    python tests/mutation_check_jobs.py                       every mutant

The database suites need `docker compose --profile jobs --profile s3 up -d --wait` and drop the `public` schema of ANALYTICS_TEST_DSN, like every database suite here.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COPY_DIRS = ("app", "tests", "migrations", "n8n", "scripts")
T_TAILOR, T_FORM, T_PIPE, T_HITL, T_DEDUPE, T_JS, T_NODE = (
    "tests/test_jobs_tailor.py", "tests/test_jobs_formfill.py", "tests/test_jobs_pipeline_db.py", "tests/test_jobs_hitl_db.py", "tests/test_jobs_dedupe.py",
    "tests/test_jobs_vendors_js.py", "node:n8n/jobs/normalize.test.js")

# (name, file, old text, new text, test files, why it matters)
MUTATIONS = [
    ("r56: no is read inside now", "app/jobs/formfill.py", "near = [o for o in f.options if _words(o)[:1] in ([said], [said[0]])]", "near = [o for o in f.options if said in norm(o)]", [T_FORM], "the opposite answer to a legal question must not be sent"),
    ("r56: a long question's key is only cut", "app/jobs/formfill.py", "return (s[:43].rstrip(\"_\") + \"_\" if s else \"q_\") + hashlib", "return s[:56] or hashlib", [T_FORM], "two questions must not share an answer"),
    ("r56: another employer's answer is sent", "app/jobs/formfill.py", "kept[\"suggest.\" + key[7:]] = kept.pop(key)", "pass", [T_FORM], "a why answer names one company"),
    ("r56: a line already on the page counts as success", "app/jobs/formfill.py", "said = await _shown(page)\n", "said = set()\n", [T_FORM], "a promise before the press is not a receipt"),
    ("r56: a person's yes cannot tick a box", "app/jobs/formfill.py", "        await loc.check()\n", "        await loc.fill(m.value)\n", [T_FORM], "every form with a required box could never be sent"),
    ("r56: a run does not keep its own yes to an employer answer", "app/jobs/hitl.py", "        if own != \"answer.\" + formfill.slug(row[\"field_label\"]):", "        if False:", ["tests/test_jobs_hitl_db.py"], "the run would ask the same question for ever"),
    ("tailor: the technology list is ignored", "app/jobs/tailor.py", "low in TERMS or any(c.isdigit()", "False or any(c.isdigit()", [T_TAILOR], "a lower case invented tool must be caught"),
    ("tailor: numbers in the text are not checked against the facts", "app/jobs/tailor.py", 'if n.rstrip(".") not in facts_numbers and n.rstrip(".") not in vocab:', "if False:", [T_TAILOR], "an invented figure"),
    ("tailor: a round with an invented claim is accepted", "app/jobs/tailor.py", "        if bad:\n            feedback", "        if False:\n            feedback", [T_TAILOR], "an ungrounded document must never leave the loop"),
    ("tailor: the score ceiling counts tools the facts lack", "app/jobs/tailor.py", "supported = [t for t in terms if t in have]", "supported = terms", [T_TAILOR], "a job that asks for tools the person lacks must read as unreachable"),
    ("tailor: the cover letter is not grounded", "app/jobs/tailor.py", '+ ungrounded(doc["cover_letter"], profile, "%s %s" % (job.get("company_name") or "", job.get("title") or ""))', "", [T_TAILOR], "a letter can invent too"),
    ("tailor: the model is skipped when the facts already pass", "app/jobs/tailor.py", "    if llm is None:\n        return", "    if llm is None or best[\"score\"] >= threshold:\n        return", [T_TAILOR], "the cover letter only the model writes is still wanted"),
    ("formfill: a field is typed under the threshold", "app/jobs/formfill.py", "ok = m.value is not None and m.confidence >= threshold", "ok = m.value is not None", [T_FORM], "the 0.95 rule"),
    ("formfill: consent boxes are no longer left to a person", "app/jobs/formfill.py", "if f.kind == \"checkbox\" or CONSENT.search(f.label):", "if False:", [T_FORM], "an agreement is a person's"),
    ("formfill: self identification is answered by a rule", "app/jobs/formfill.py", "if SELF_ID.search(f.label):", "if False:", [T_FORM], "never guess a demographic answer"),
    ("formfill: a page with no readable form is submitted", "app/jobs/formfill.py", "if step == 1 and not fields:", "if False:", [T_FORM], "an empty application is worse than none"),
    ("formfill: any page counts as success", "app/jobs/formfill.py", "return bool(await _shown(page) - before)", "return True", [T_FORM], "a rejected submission must read as failed"),
    ("formfill: a label about someone else can be the applicant's name", "app/jobs/formfill.py", "if key in PERSONAL and NOT_ME & set(label.split()):", "if False:", [T_FORM], "company name is not the applicant's name"),
    ("formfill: a short phrase inside a longer one is a rival", "app/jobs/formfill.py", "if not any(k2 != k and p != p2 and re.search", "if not any(False and re.search", [T_FORM], "Legal last name must not be ambiguous with name"),
    ("pipeline: invalid jobs are not counted", "app/jobs/pipeline.py", "res.invalid = res.received - len(good)", "res.invalid = 0", [T_PIPE], "a mapping fault must show as a number"),
    ("pipeline: the window ignores the vendor", "app/jobs/pipeline.py", 'members = ["%s:%s" % (fingerprint(j["dedupe_key"]), vendor) for j in good]', 'members = [fingerprint(j["dedupe_key"]) for j in good]', [T_PIPE], "a second vendor must reach the upsert"),
    ("pipeline: every sighting is embedded", "app/jobs/pipeline.py", "                        if inserted:\n                            inserted_rows.append", "                        if True:\n                            inserted_rows.append", [T_PIPE], "a repeat sighting costs no embedding call"),
    ("pipeline: upserts take their locks in arrival order and a deadlock is not retried", "app/jobs/pipeline.py",
     ['ordered = sorted(fresh, key=lambda j: fingerprint(j["dedupe_key"]))', "DEADLOCK_TRIES = 4"], ["ordered = list(fresh)", "DEADLOCK_TRIES = 1"], [T_PIPE], "parallel vendors sharing jobs must not deadlock"),
    ("notion: a 429 is not waited out", "app/jobs/notion.py", "            if r.status_code == 429:\n                if attempt + 1 == self._attempts:", "            if False:\n                if attempt + 1 == self._attempts:",
     ["tests/test_jobs_notion_db.py"], "a rate limited board must be retried by its Retry-After"),
    ("hitl: a board that refuses stops the queue", "app/jobs/hitl.py", "            except Exception as exc:\n                log.warning(\"the Notion board refused a review page", "            except ZeroDivisionError as exc:\n                log.warning(\"the Notion board refused a review page",
     ["tests/test_jobs_notion_db.py"], "the hub's own table is the queue, never the board"),
    ("pipeline: a finished batch is processed again", "app/jobs/pipeline.py", 'if prior and prior["finished_at"] is not None and prior["status"] not in ("partial", "failed"):', "if False:", [T_PIPE],
     "a retried delivery must be answered from the first run"),
    ("browser: a proxy that failed is handed out again", "app/jobs/browser.py", "            if self._bad_until.get(p, 0.0) <= now:", "            if True:", ["tests/test_jobs_sessions.py"], "a failed proxy sits out its cool-down"),
    ("browser: the loopback bypass is left on, so a local page skips the proxy", "app/jobs/browser.py", '"--proxy-bypass-list=<-loopback>"] if proxy', '"--proxy-bypass-list=<loopback>"] if proxy', ["tests/test_jobs_sessions.py"],
     "a proxy test must use the proxy"),
    ("formfill: paced typing is ignored", "app/jobs/formfill.py", "    elif typing_delay:", "    elif False:", ["tests/test_jobs_sessions.py"], "typing at a person's pace makes a key event for each character"),
    ("formfill: the form inventory differs from the one Puppeteer runs", "app/jobs/inventory.js", "const label = labelOf(el);", "const label = '';", ["tests/test_jobs_formfill.py", "tests/test_jobs_puppeteer.py"], "one inventory file, two drivers"),
    ("formfill: a radio group is named by its own Yes label and not the legend", "app/jobs/inventory.js", "label: groupLabel(el),", "label: labelOf(el),", ["tests/test_jobs_formfill.py"], "the question is the legend; Yes is only an option"),
    ("store: a backwards salary range is kept", "app/jobs/store.py", "        lo, hi = hi, lo", "        pass", [T_PIPE], "salary_min must not exceed salary_max"),
    ("hitl: a stale resume token resumes the run", "app/jobs/hitl.py", "where id=$1::uuid and resume_token=$2 and state='waiting_review' returning id", "where id=$1::uuid and state='waiting_review' returning id", [T_HITL], "the one-time token"),
    ("hitl: a task can be answered twice", "app/jobs/hitl.py", "where id=$1::uuid and status='pending' returning run_id::text, field_label, notion_page_id", "where id=$1::uuid returning run_id::text, field_label, notion_page_id", [T_HITL], "a double click must not write twice"),
    ("hitl: the run resumes before the last answer", "app/jobs/hitl.py", "if left == 0 and token is not None and broker is not None:", "if token is not None and broker is not None:", [T_HITL], "all open questions first"),
    ("hitl: a failing message is never dead lettered", "app/jobs/hitl.py", "if attempts + 1 >= MAX_ATTEMPTS:", "if False:", [T_HITL], "a poison message must end somewhere"),
    ("normalise: the key uses the web address when there is one", "n8n/jobs/normalize.js", "const who = norm(company).replace(/ (inc|llc|ltd|limited|corp|corporation|co|gmbh|plc|the)$/g, '').trim() || companyDomain || '';", "const who = companyDomain || norm(company);", [T_JS, T_NODE], "the same job from two vendors must be one key"),
    ("normalise: a record with no title is valid", "n8n/jobs/normalize.js", "valid: Boolean(title && (applyUrl || company)),", "valid: Boolean(applyUrl || company),", [T_NODE], "never store a job with no title"),
    ("normalise: a lookalike host is an ATS", "n8n/jobs/normalize.js", "['lever', /jobs\\.(?:eu\\.)?lever\\.co\\/", "['lever', /lever\\.co\\/", [T_NODE], "notlever.co is not Lever"),
    ("pull: a 429 is not waited out", "n8n/jobs/pull.js", "if (res.status === 429 || res.status >= 500) {", "if (false) {", [T_JS], "a throttled vendor must be retried"),
    ("pull: paging never stops on a short page", "n8n/jobs/pull.js", "if (rows.length < (cfg.pageSize || 25)) break;", "", [T_JS], "the page count is part of the proof"),
    ('pipeline: the rows a try added are not counted', 'app/jobs/pipeline.py', 'await store.count_new(conn, run_id, len(inserted_rows))', 'pass', [T_PIPE], 'a resent batch must not report nothing new'),
    ('normalise: a job id in the query is dropped', 'n8n/jobs/normalize.js', "(ids ? '?' + ids : '')", "''", ["tests/test_gap60_ingest.py"], "one company's jobs would collapse into one"),
    ("normalise: a careers page is a posting's own address", 'n8n/jobs/normalize.js', 'if (!ids && !route && u.path.split', 'if (false && u.path.split', ["tests/test_gap60_ingest.py"], 'every opening would share one key'),
    ('normalise: every bracket is noise', 'n8n/jobs/normalize.js', "return noise ? ' ' : ' ' + inner + ' ';", "return ' ';", ["tests/test_gap60_ingest.py"], '(Backend) and (Frontend) are two jobs'),
    ('normalise: a salary in thousands is read as it stands', 'n8n/jobs/normalize.js', "(unit ? (unit.toLowerCase() === 'k' ? 1e3 : 1e6) : 1)", '1', ["tests/test_gap60_ingest.py"], '$120K is not 120'),
    ('normalise: a large batch is not split', 'n8n/jobs/normalize.js', 'const BATCH_LIMIT = 5000;', 'const BATCH_LIMIT = 1e9;', ["tests/test_gap60_ingest.py"], 'the hub refuses it whole'),
    ('pull: only the first title is searched', 'n8n/jobs/pull.js', 'cfg.titles && cfg.titles.length ? cfg.titles : [undefined]', '[cfg.titles && cfg.titles[0]]', ["tests/test_gap60_ingest.py"], 'a second title is never pulled'),
    ('pull: coresignal has no date window', 'n8n/jobs/pull.js', '...(filter ? { filter } : {})', '', ["tests/test_gap60_ingest.py"], 'the same oldest jobs come back for ever'),
    ('pull: one record that is gone loses the pull', 'n8n/jobs/pull.js', 'if (e.status !== 404) throw e;', 'throw e;', ["tests/test_gap60_ingest.py"], 'the records already paid for are kept'),
    ("pull: an hour's wait is slept", 'n8n/jobs/pull.js', 'const MAX_WAIT_S = 30;', 'const MAX_WAIT_S = 1e9;', ["tests/test_gap60_ingest.py"], 'the run would time out and lose every vendor'),
    ('store: a later try replaces the count of new rows', 'app/jobs/store.py', 'set new_jobs = new_jobs + $2', 'set new_jobs = $2', [T_PIPE], "the first try's count is the record of it"),
    ('normalise: only the listed id names count', 'n8n/jobs/normalize.js', '|| (NAMES_POSTING.test(name) && !TRACKING.test(name) && /\\d/.test(value))', '', ["tests/test_gap60_ingest.py"], 'UKG and UltiPro openings would collapse'),
    ('normalise: a tracking name with a number splits a posting', 'n8n/jobs/normalize.js', '&& !TRACKING.test(name) ', '', ["tests/test_gap60_ingest.py"], 'one posting would be stored twice'),
    ('pull: a delivery to the webhook is still polled for', 'n8n/jobs/pull.js', 'if (cfg.endpoint) return [];', '', ["tests/test_gap60_ingest.py"], 'the run would wait for what is being posted'),
    ('pull: Bright Data is given up on after seconds', 'n8n/jobs/pull.js', 'await sleep(cfg.pollMs || 5000);', 'await sleep(cfg.pollMs || 1000);', ["tests/test_gap60_ingest.py"], 'a collection takes minutes'),
    ('flow: a delivered collection also files an empty run', 'n8n/job_ingest.workflow.json', "if (vendor === 'brightdata' && cfg && cfg.endpoint) return [];", '', ['tests/test_gap60_ingest.py'], 'a run of nothing every hour'),
    ('paste: invisible marks kept in a key', 'app/pasted.py', 'if c.isspace() or unicodedata.category(c) not in ("Cf", "Cc"))', 'if True)', ['tests/test_gap61_db.py'], 'a key with a zero width space would be stored and fail'),
    ('paste: a curly quote taken as a Shopify key', 'app/connectors/shopify_access.py', 'if not all(value.isascii() for value in values.values()):', 'if False:', ['tests/test_gap61_db.py'], 'the token would fail at every sync'),
    ('sync log: the words of an unexpected error stored', 'app/sync/runner.py', '"unexpected", "an unexpected %s; the server log has the rest" % type(exc).__name__)', '"unexpected", repr(exc)[:500])', ['tests/test_gap61_db.py'], 'a token could be read by a viewer key'),
    ('paste: a platform key that cannot be sent blamed on the network', 'app/api/platforms.py', 'except UnicodeEncodeError:  # a curly quote or an accented letter', 'except ZeroDivisionError:  # a curly quote or an accented letter', ['tests/test_gap61_db.py'], 'the person would wait for a platform that was never asked'),
    ('paste: a tool key that cannot be sent answered in codec words', 'app/api/automations.py', 'except UnicodeEncodeError:  # before ValueError', 'except ZeroDivisionError:  # before ValueError', ['tests/test_gap61_db.py'], 'codec text on the screen'),
    ('connect: a lone token said to be connected and no more', 'app/api/access.py', 'if way == "token" else "")', 'if False else "")', ['tests/test_shopify_access_db.py'], 'a mistyped token would read as working'),
    ('price: availability as an object', 'app/price_watch/scraper.py', 't = str(raw).lower()', 't = raw.lower()', ['tests/test_gap62_tools.py'], 'the page cannot be read'),
    ('price: any words kept as a currency', 'app/price_watch/scraper.py', 'return code if re.fullmatch(r"[A-Z]{3}", code) else None', 'return code or None', ['tests/test_gap62_tools.py'], 'the row does not fit the column and the scan stops'),
    ('price: one odd page stops the scan', 'app/price_watch/store.py', 'except Exception as exc:  # one page', 'except ZeroDivisionError as exc:  # one page', ['tests/test_gap62_tools.py'], 'the pages after it are never read'),
    ('price: a missing browser hidden', 'app/price_watch/store.py', '        except BrowserUnavailable:\n            raise\n', '', ['tests/test_gap62_tools.py'], 'every page marked unreadable and no word why'),
    ('seo: the byte order mark kept', 'app/seo/local_audit.py', 'io.StringIO(csv_text.lstrip("\\ufeff"))', 'io.StringIO(csv_text)', ['tests/test_gap62_tools.py'], 'no reviews on file'),
    ('seo: slash dates dropped', 'app/seo/local_audit.py', '"%d/%m/%Y" if day_first else "%m/%d/%Y"', '"%Y-%m-%d"', ['tests/test_gap62_tools.py'], 'the newest reviews are not counted'),
    ('seo: day first read as month first', 'app/seo/local_audit.py', 'int(m.group(1)) > 12', 'False', ['tests/test_gap62_tools.py'], 'dates land in the wrong month'),
    ('seo: unread rows not said', 'app/seo/local_audit.py', 'if rev.get("unread"):', 'if False:', ['tests/test_gap62_tools.py'], 'rows vanish silently'),
    ('sheets: shipments refuse cleared rows', 'app/inventory/shipments.py', 'continue  # cells cleared', 'pass  # cells cleared', ['tests/test_gap62_tools.py'], 'the whole file refused'),
    ('sheets: shortlist refuses cleared rows', 'app/research/shortlist.py', ' if any(str(v or "").strip() for v in row.values())]', ']', ['tests/test_gap62_tools.py'], 'the whole file refused'),
    ('sheets: affiliate refuses cleared rows', 'app/affiliate/reconcile.py', 'start=2) if any(row.values())]', 'start=2)]', ['tests/test_gap62_tools.py'], 'the whole file refused'),
    ('sheets: a marked file refused by the audit', 'scripts/local_seo_audit.py', 'profile = json.loads(Path(a.profile).read_text(encoding="utf-8-sig"', 'profile = json.loads(Path(a.profile).read_text(encoding="utf-8"', ['tests/test_gap62_tools.py'], 'the audit cannot run'),
    ('stale: old ad limits put back', 'app/api/automations.py', 'if any(key in held and held[key] != before', 'if any(False and key in held and held[key] != before', ['tests/test_automations_db.py'], 'a lowered ceiling comes back'),
    ("stale: a colleague's dispute fact written over", 'app/automations/disputes.py', 'if value not in (was.get(key, ""), kept.get(key, "")):', 'if False:', ['tests/test_automations_db.py'], 'the wrong fact reaches the bank'),
    ('sign: a direction mark in the name', 'app/esign/consent.py', 'return " ".join(pasted(unicodedata.normalize', 'return " ".join((unicodedata.normalize', ['tests/test_gap61_db.py'], 'the signer could never sign'),
    ('workbook: a control character in a title', 'app/inventory/workbook.py', 'value = ILLEGAL_CHARACTERS_RE.sub("", value)', 'value = value', ['tests/test_gap61_db.py'], 'the download answers 500'),
    ('workbook: a title read as a formula', 'app/inventory/workbook.py', 'cell.data_type = "s"', 'pass', ['tests/test_gap61_db.py'], "a store's words would run in the spreadsheet"),
    ('sms: a receipt in message_payload dropped', 'app/smsgate/smpp.py', '(req.short_message or req.tlvs.get(TLV_MESSAGE_PAYLOAD, b""))', 'req.short_message', ['tests/test_gap61_db.py'], 'an undelivered text stays sent'),
    ('runs: the caller not owed an answer', 'migrations/085_run_callbacks.sql', 'new.callback_owed := new.resume_url;', 'new.callback_owed := null;', ['tests/test_gap61_db.py'], 'a restarting n8n never hears'),
    ('runs: an unheard caller forgotten', 'app/jobs/hitl.py', 'run_id, " ".join(unheard) or None)', 'run_id, None)', ['tests/test_gap61_db.py'], 'one try only'),
    ('runs: a heard caller told again', 'app/jobs/hitl.py', 'unheard = [one for one in url.split() if not await _post_resume(one, {"run_id": run_id, "state": state})]', 'unheard = [one for one in url.split() if not await _post_resume(one, {"run_id": run_id, "state": state}) or True]', ['tests/test_gap61_db.py'], 'the same answer posted every minute'),
    ('runs: the sweep leaves stale runs', 'app/jobs/hitl.py', '    for row in stale:\n        await give_up_stale(db, row["tenant_id"], row["id"], submit=submit)\n    for row in owed:', '    for row in owed:', ['tests/test_gap61_db.py'], 'a run stays filling for good'),
    ('runs: the worker does not look', 'app/jobs/worker.py', 'await hitl.sweep(sweeper, db, submit=rt.submit)', 'pass', ['tests/test_gap61_db.py'], 'nothing ends a stale run'),
    ('runs: the API clock does not look', 'app/api/main.py', 'await hitl.sweep(worker_db, db, submit=app.state.jobs.submit)', 'pass', ['tests/test_gap61_db.py'], 'nothing ends a stale run without a worker'),
    ("pull: the Bright Data snapshot is read before it is ready", "n8n/jobs/pull.js", "if (status === 'ready') {", "if (status === 'ready' || status === 'running') {", [T_JS], "poll until ready"),
    ('gap64: a refused start ends as a success', 'n8n/build_job_workflow.py', 'f.link("Start the run on the hub", "Not started", 1, 2)', 'pass', ['tests/test_n8n_workflow.py'], 'an application is lost without a word'),
    ('gap63: a store never read is not named', 'app/api/main.py', 'unread_stores=[r["label"] for r in never],', 'unread_stores=[],', ['tests/test_live_use_db.py'], 'totals are read as every store'),
    ('gap63: a failed refund is told thrice', 'app/billing/payments.py', 'if not await conn.fetchval("select 1 from billing_notification where tenant_id = $1::uuid and kind = \'refund_failed\' and subject_ref = $2", tenant_id, str(refund["id"])):', 'if True:', ['tests/test_billing_webhooks_db.py'], 'staff pay the customer three times'),
    ('gap63: a notice says cents as whole money', 'app/billing/payments.py', 'return "%s %s" % (format_minor(int(minor), currency), currency)', 'return "%s %s" % (int(minor), currency)', ['tests/test_gap63_ordinary_days.py'], 'a figure a hundred times too large'),
    ('gap63: a discount keeps its sign', 'app/orchestration/textract.py', '                    amount = abs(amount)', '                    pass', ['tests/test_gap63_ordinary_days.py'], 'a good receipt is flagged'),
    ('gap63: a pasted report address keeps its marks', 'app/api/reports.py', 'return pasted(value) if isinstance(value, str) else value', 'return value', ['tests/test_gap63_ordinary_days.py'], 'the monthly email never arrives'),
    ('gap63: an unsent run says it may have gone', 'app/jobs/hitl.py', 'formfill.MAYBE_SENT if submit', 'formfill.MAYBE_SENT if True', ['tests/test_gap63_ordinary_days.py'], 'a person checks for an application that was never sent'),
]


def run_tests(copy: Path, tests: list[str], timeout: int) -> tuple[int, str]:
    out = []
    for t in tests:
        if t.startswith("node:"):
            cmd = ["node", "--test", t[5:]]
        else:
            cmd = [sys.executable, "-m", "pytest", t, "-q", "-x", "-p", "no:warnings"]
        p = subprocess.run(cmd, cwd=copy, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        out.append(p.stdout[-300:])
        if p.returncode != 0:
            return p.returncode, "\n".join(out)
    return 0, "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check-targets", action="store_true")
    ap.add_argument("--match", default="")
    args = ap.parse_args()
    words = [w for w in args.match.split(",") if w]
    chosen = [m for m in MUTATIONS if not words or any(w in m[0] for w in words)]
    bad = [m[0] for m in chosen if any(o not in (ROOT / m[1]).read_text(encoding="utf-8").replace("\r\n", "\n") for o in (m[2] if isinstance(m[2], list) else [m[2]]))]
    if bad:
        print("these guards did not find their text, the file changed: %s" % bad)
        return 2
    if args.check_targets:
        print("every one of the %d guards finds its text" % len(chosen))
        return 0
    copy = Path(tempfile.mkdtemp(prefix="jobsmut-"))
    survived: list[str] = []
    try:
        for d in COPY_DIRS:
            shutil.copytree(ROOT / d, copy / d, ignore=shutil.ignore_patterns("__pycache__", "node_modules", "*.pyc", ".venv", "test-runs"))
        for f in ("requirements.txt", "compose.yaml"):
            shutil.copyfile(ROOT / f, copy / f)
        code, out = run_tests(copy, sorted({t for m in chosen for t in m[4]}), 900)
        if code != 0:
            print("the unmutated copy does not pass, nothing to compare against:\n%s" % out)
            return 3
        for name, rel, old, new, tests, why in chosen:
            target = copy / rel
            original = target.read_bytes()
            text = original.decode("utf-8").replace("\r\n", "\n")
            for o, n in zip(old if isinstance(old, list) else [old], new if isinstance(new, list) else [new]):
                text = text.replace(o, n, 1)
            target.write_bytes(text.encode("utf-8"))
            started = time.monotonic()
            try:
                code, out = run_tests(copy, tests, 600)
            except subprocess.TimeoutExpired:
                code, out = 1, "timed out"
            finally:
                target.write_bytes(original)
            status = "KILLED " if code != 0 else "SURVIVED"
            print("%s %-62s %5.1fs  (%s)" % (status, name, time.monotonic() - started, why))
            if code == 0:
                survived.append(name)
        print("\n%d mutants, %d killed, %d survived" % (len(chosen), len(chosen) - len(survived), len(survived)))
        for s in survived:
            print("  SURVIVED: %s" % s)
        return 1 if survived else 0
    finally:
        shutil.rmtree(copy, ignore_errors=True)


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
