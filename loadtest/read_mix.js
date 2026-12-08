// k6 load test: the dashboard's read paths, one viewer key per tenant, a fixed mix.
//
// KEYS is read relative to this file, so the default `keys.json` is loadtest/keys.json.
//   k6 run -e VUS=50 -e DURATION=60s -e BASE=http://127.0.0.1:8000 -e OUT=run.json loadtest/read_mix.js
//
// Mix (what the dashboard asks for): /api/kpis?days=7 30%, days=30 30%, days=90 20%, /api/runs 10%, /api/connections 10%.
// Each virtual user picks a tenant per iteration from the first TENANTS keys in keys.json, so row level security and the per-tenant plans are exercised across tenants
// and not for one hot one. No think time: this measures the server at saturation for that many concurrent clients, not a human's pace.
import http from 'k6/http';
import { check } from 'k6';
import { SharedArray } from 'k6/data';

const keys = new SharedArray('keys', () => JSON.parse(open(__ENV.KEYS || 'keys.json')).slice(0, parseInt(__ENV.TENANTS || '20')));
const BASE = __ENV.BASE || 'http://127.0.0.1:8000';

export const options = {
  scenarios: {
    read_mix: { executor: 'constant-vus', vus: parseInt(__ENV.VUS || '10'), duration: __ENV.DURATION || '30s' },
  },
  // a threshold that cannot fail: k6 only keeps a per-tag sub-metric when something refers to it
  thresholds: Object.fromEntries(['kpis_7d', 'kpis_30d', 'kpis_90d', 'runs', 'connections'].map((n) => ['http_req_duration{name:' + n + '}', ['max>=0']])),
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
  discardResponseBodies: false,
};

const PATHS = [
  [30, 'kpis_7d', '/api/kpis?days=7'],
  [30, 'kpis_30d', '/api/kpis?days=30'],
  [20, 'kpis_90d', '/api/kpis?days=90'],
  [10, 'runs', '/api/runs'],
  [10, 'connections', '/api/connections'],
];

function pick() {
  let r = Math.random() * 100;
  for (const p of PATHS) { if ((r -= p[0]) < 0) return p; }
  return PATHS[0];
}

export default function () {
  const key = keys[Math.floor(Math.random() * keys.length)].viewer_key;
  const [, name, path] = pick();
  const res = http.get(BASE + path, { headers: { Authorization: 'Bearer ' + key }, tags: { name } });
  check(res, { 'status is 200': (r) => r.status === 200 });
}

export function handleSummary(data) {
  const m = data.metrics;
  const t = (x) => (x ? { avg: x.values.avg, p50: x.values.med, p95: x.values['p(95)'], p99: x.values['p(99)'], max: x.values.max } : null);
  const out = {
    vus: parseInt(__ENV.VUS || '10'),
    duration: __ENV.DURATION || '30s',
    requests: m.http_reqs.values.count,
    rps: m.http_reqs.values.rate,
    error_rate: m.http_req_failed.values.rate,
    checks_failed: m.checks ? m.checks.values.fails : 0,
    latency_ms: t(m.http_req_duration),
    per_endpoint_ms: {},
  };
  for (const [, name] of PATHS) {
    const e = m['http_req_duration{name:' + name + '}'];
    if (e) out.per_endpoint_ms[name] = t(e);
  }
  const f = (v) => (v === undefined ? '-' : v.toFixed(1));
  let text = 'vus=' + out.vus + ' duration=' + out.duration + ' requests=' + out.requests + ' rps=' + out.rps.toFixed(1) + ' error_rate=' + (out.error_rate * 100).toFixed(3) + '% checks_failed=' + out.checks_failed + '\n';
  const row = (label, v) => (v ? '  ' + label.padEnd(12) + ' avg ' + f(v.avg) + '  p50 ' + f(v.p50) + '  p95 ' + f(v.p95) + '  p99 ' + f(v.p99) + '  max ' + f(v.max) + ' ms\n' : '');
  text += row('all', out.latency_ms);
  for (const k of Object.keys(out.per_endpoint_ms)) text += row(k, out.per_endpoint_ms[k]);
  const files = { stdout: text };
  if (__ENV.OUT) files[__ENV.OUT] = JSON.stringify(out, null, 1);
  return files;
}
