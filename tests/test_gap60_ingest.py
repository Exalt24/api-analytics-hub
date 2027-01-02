"""The job ingest on an ordinary bad day: one vendor entered twice, links that carry the job's id in the query, a quota that asks for an hour's wait,
a search that would hand back the same oldest jobs for ever. The JavaScript the n8n nodes carry, run by Node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

HEAD = """
const { normalizeBatch, digest, inParts } = require('./n8n/jobs/normalize.js');
const { pullVendor, call } = require('./n8n/jobs/pull.js');
const key = (rec) => normalizeBatch('grepsr', [rec]).jobs[0].dedupe_key;
const job = (title, url, company = 'Northwind', location = 'Remote') => ({ title, url, company, location });
// answers every request from `route`, and remembers what was asked and how long was waited
const stand = (route) => {
  const asked = [], waits = [];
  return { asked, waits, http: async (o) => { asked.push(o); const a = route(o, asked.length) || {}; return { status: a.status || 200, headers: a.headers || {}, body: a.body }; }, sleep: async (ms) => { waits.push(ms); } };
};
"""


def node(script: str):
    # on stdin: a whole node of the workflow is longer than a Windows command line
    p = subprocess.run(["node", "-"], input=HEAD + "(async () => {" + script + "})().then((v) => process.stdout.write(JSON.stringify(v)));",
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def keys(*recs: dict) -> list[str]:
    return node("return %s.map(key);" % json.dumps(list(recs)))


def rec(title: str, url: str, company: str = "Northwind", location: str = "Remote") -> dict:
    return {"title": title, "url": url, "company": company, "location": location}


def test_a_job_id_in_the_query_or_the_route_keeps_one_companys_jobs_apart():
    adp = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=aaaa1111&jobId=%d"
    got = keys(rec("Payroll Specialist", adp % 501), rec("Driver", adp % 502), rec("Backend", "https://www.globex.example/careers?ashby_jid=1-a"),
               rec("Frontend", "https://www.globex.example/careers?ashby_jid=2-b"), rec("A", "https://acme.example/#/jobs/1"), rec("B", "https://acme.example/#/jobs/2"),
               rec("Driver", "https://secure7.saashr.com/ta/1.careers?ShowJob=671553011"), rec("Driver", "https://secure7.saashr.com/ta/1.careers?ShowJob=671553013"),
               rec("Clerk", "https://recruiting.ultipro.ca/x/JobBoard/y/OpportunityDetail?opportunityId=aa-1"), rec("Clerk", "https://recruiting.ultipro.ca/x/JobBoard/y/OpportunityDetail?opportunityId=bb-2"))
    assert len(set(got)) == 10, got


def test_tracking_parameters_and_page_anchors_do_not_split_one_posting():
    got = keys(rec("Engineer", "https://acme.example/careers/42"), rec("Engineer", "https://www.acme.example/careers/42/?utm_source=x&ref=y#apply"),
               rec("Engineer", "https://acme.example/careers/42?source=linkedin&gclid=abc&utm_id=9#top"),
               rec("Engineer", "https://acme.example/careers/42?jobsource=7&job_board=12&jobSearchPage=3&jobType=2"))
    assert len(set(got)) == 1 and got[0] == "url|northwind|acme.example/careers/42", got


def test_a_bare_careers_page_falls_back_to_the_title_and_place():
    got = keys(rec("Backend Engineer", "https://acme.example/careers"), rec("Data Analyst", "https://acme.example/careers"), rec("Data Analyst", "https://acme.example/en-us/jobs/"))
    assert got[0] != got[1] and got[1] == got[2] == "northwind|data analyst|remote", got


def test_brackets_plus_and_hash_and_other_scripts_tell_titles_apart():
    board = "https://www.linkedin.com/jobs/view/%d"
    titles = ["Software Engineer (Backend)", "Software Engineer (Frontend)", "C Developer", "C++ Developer", "C# Developer"]
    got = keys(*[rec(t, board % i) for i, t in enumerate(titles)], rec("営業", board % 9, "株式会社松", "東京"), rec("経理", board % 10, "合同会社竹", "大阪"))
    assert len(set(got)) == 7, got
    noise = keys(*[rec(t, board % i) for i, t in enumerate(["Engineer", "Engineer (Remote)", "Engineer (m/f/d)", "Engineer [Full-Time, US]"])])
    assert len(set(noise)) == 1, noise


def test_salary_text_is_read_as_written():
    got = node("""return ['$120K', '1.5M', '60.000,50', '60 000', '25,50', '$80,000 per year', 120000, '80000-90000', 'competitive', '5000 monthly']
      .map((v) => normalizeBatch('grepsr', [{ title: 'T', company: 'C', url: 'https://c.example/j/1', salary_min: v }]).jobs[0].salary_min);""")
    assert got == [120000, 1500000, 60000.5, 60000, 25.5, 80000, 120000, None, None, 5000]


def test_a_batch_over_the_hubs_limit_goes_in_parts_and_the_raw_answer_once():
    got = node("""const jobs = Array.from({ length: 5100 }, (_, i) => i);
      return inParts('predictleads', 'b', { all: 1 }, jobs, 3, 5103).map((p) => [p.batch_id, p.jobs.length, p.invalid, p.raw]);""")
    assert got == [["b", 5000, 3, {"all": 1}], ["b-part2", 100, 0, {"part": 2, "of": 2, "raw_is_in": "b"}]]


def test_every_title_is_searched_by_the_vendors_that_take_one_at_a_time():
    got = node("""const out = {};
      for (const v of ['jobdataapi', 'linkdapi', 'techmap']) { const s = stand(() => ({ body: {} })); await pullVendor(v, { baseUrl: 'http://x', titles: ['Data', 'Ops'] }, s.http, s.sleep);
        out[v] = s.asked.map((o) => o.qs.title || o.qs.keyword); }
      const b = stand((o) => ({ body: o.url.includes('trigger') ? { snapshot_id: 's' } : o.url.includes('progress') ? { status: 'ready' } : [] }));
      await pullVendor('brightdata', { baseUrl: 'http://x', titles: ['Data', 'Ops'] }, b.http, b.sleep);
      out.brightdata = b.asked[0].body.input.map((i) => i.keyword);
      return out;""")
    assert got == {v: ["Data", "Ops"] for v in ("jobdataapi", "linkdapi", "techmap", "brightdata")}


def test_a_slow_collection_is_delivered_to_the_webhook_instead_of_waited_for():
    got = node("""const b = stand(() => ({ body: { snapshot_id: 's' } }));
      const out = await pullVendor('brightdata', { baseUrl: 'http://x', titles: ['Data'], endpoint: 'https://n8n.example/webhook/jobs-push/brightdata' }, b.http, b.sleep);
      const slow = stand((o) => ({ body: o.url.includes('trigger') ? { snapshot_id: 's7' } : { status: 'running' } }));
      let said = '';
      try { await pullVendor('brightdata', { baseUrl: 'http://x', titles: ['Data'] }, slow.http, slow.sleep); } catch (e) { said = e.message; }
      return { out, asked: b.asked.map((o) => o.url), endpoint: b.asked[0].qs.endpoint, waited: slow.waits.reduce((a, w) => a + w, 0), said };""")
    assert got["out"] == [] and len(got["asked"]) == 1 and got["endpoint"].endswith("/jobs-push/brightdata")
    assert got["waited"] >= 200000 and "s7" in got["said"] and "cfg.endpoint" in got["said"]


def test_coresignal_asks_for_the_new_records_and_one_gone_record_costs_only_itself():
    got = node("""const s = stand((o) => o.url.includes('es_dsl') ? { body: [1, 2, 3] } : o.url.endsWith('/2') ? { status: 404, body: 'gone' } : { body: { id: 1, title: 'T', company_name: 'C', external_url: 'https://c.example/j/1' } });
      const body = await pullVendor('coresignal', { baseUrl: 'http://x', titles: ['Data', 'Ops'], since: '2027-01-01T08:00:00Z' }, s.http, s.sleep);
      const n = normalizeBatch('coresignal', body);
      return { query: s.asked[0].body.query.bool, received: n.received, invalid: n.invalid, jobs: n.jobs.length };""")
    assert got["query"]["filter"] == [{"range": {"created_at": {"gte": "2027-01-01 08:00:00"}}}]
    assert got["query"]["must"][0]["bool"]["minimum_should_match"] == 1 and len(got["query"]["must"][0]["bool"]["should"]) == 2
    assert (got["received"], got["invalid"], got["jobs"]) == (3, 1, 2)


def test_a_long_wait_asked_for_fails_at_once_and_the_last_try_does_not_wait():
    got = node("""const long = stand(() => ({ status: 429, headers: { 'retry-after': '3600' }, body: 'quota' }));
      const short = stand(() => ({ status: 503, body: 'down' }));
      const said = [];
      for (const s of [long, short]) { try { await call(s.http, s.sleep, { url: 'http://x' }); } catch (e) { said.push(e.message); } }
      return { long: [long.asked.length, long.waits.length], short: [short.asked.length, short.waits.length], said };""")
    assert got["long"] == [1, 0] and got["short"] == [4, 3] and "answered 429" in got["said"][0]


def test_two_entries_for_one_vendor_are_two_batches_and_keys_are_not_part_of_the_id():
    flow = json.loads((ROOT / "n8n" / "job_ingest.workflow.json").read_text(encoding="utf-8"))
    code = next(n["parameters"]["jsCode"] for n in flow["nodes"] if n["name"] == "Pull and normalise")
    run = """const entry = (titles, apiKey) => ({ json: { vendor: 'jobdataapi', cfg: { baseUrl: 'http://x', apiKey, titles } } });
      const AsyncFunction = (async () => {}).constructor;
      const go = (entries) => new AsyncFunction('$input', %s).call({ helpers: { httpRequest: async () => ({ statusCode: 200, headers: {}, body: { results: [] } }) } }, { all: () => entries });
      const out = await go([entry(['Data'], 'k1'), entry(['Ops'], 'k1'), entry(['Data'], 'k2')]);
      return out.map((o) => o.json.batch_id);""" % json.dumps(code)
    ids = node(run)
    assert ids[0] != ids[1] and ids[0] == ids[2], ids


def test_the_hourly_step_files_no_run_for_a_collection_that_will_be_delivered():
    script = r'''
const flow = require('./n8n/job_ingest.workflow.json');
const code = flow.nodes.map((n) => n.parameters && n.parameters.jsCode).find((c) => c && c.includes('pullVendor('));
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const asked = [];
const node = { helpers: { httpRequest: async (o) => { asked.push(o.url); return { statusCode: 200, headers: {}, body: { snapshot_id: 's' } }; } } };
const items = [{ json: { vendor: 'brightdata', cfg: { baseUrl: 'http://x', titles: ['Data'], endpoint: 'https://n8n.example/webhook/jobs-push/brightdata' } } }];
new AsyncFunction('$input', code).call(node, { all: () => items }).then((out) => console.log(JSON.stringify({ out, asked })));
'''
    done = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1], timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["out"] == [] and len(got["asked"]) == 1
