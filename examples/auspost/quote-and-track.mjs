// Price a domestic parcel and track one, with Node 20 or newer and no packages. Run it against scripts/auspost_standin.py:
//   node examples/auspost/quote-and-track.mjs 7XX1000634011427
// Reads AUSPOST_BASE_URL, AUSPOST_PAC_KEY, AUSPOST_API_KEY, AUSPOST_PASSWORD and AUSPOST_ACCOUNT_NUMBER. Keep them on a server, never in browser code.

const env = (name) => {
  const value = process.env[name];
  if (!value) throw new Error(`set ${name}`);
  return value;
};

async function getJson(path, params, headers) {
  const url = new URL(path, env("AUSPOST_BASE_URL"));
  url.search = new URLSearchParams(params).toString();
  const response = await fetch(url, { headers, signal: AbortSignal.timeout(20_000) });
  const text = await response.text();
  if (response.status === 401 || response.status === 403) throw new Error("Australia Post refused the key");
  if (response.status === 429) throw new Error("rate limited: wait a minute before the next call");
  if (!response.ok) throw new Error(`Australia Post answered ${response.status}`);
  try {
    return JSON.parse(text);
  } catch {
    throw new Error("the answer is not JSON");
  }
}

async function main() {
  const trackingId = process.argv[2];
  if (!trackingId) throw new Error("usage: node quote-and-track.mjs <tracking id>");

  const parcel = { from_postcode: "2000", to_postcode: "3000", length: "22", width: "16", height: "7.7", weight: "1.5", service_code: "AUS_PARCEL_REGULAR" };
  const price = await getJson("/postage/parcel/domestic/calculate.json", parcel, { "auth-key": env("AUSPOST_PAC_KEY") });
  if (!price.postage_result?.total_cost) throw new Error("the price answer has no total_cost");
  console.log(`${price.postage_result.service}: $${price.postage_result.total_cost}`);

  const basic = Buffer.from(`${env("AUSPOST_API_KEY")}:${env("AUSPOST_PASSWORD")}`).toString("base64");
  const tracked = await getJson("/shipping/v1/track", { tracking_ids: trackingId }, { authorization: `Basic ${basic}`, "account-number": env("AUSPOST_ACCOUNT_NUMBER") });
  if (!Array.isArray(tracked.tracking_results)) throw new Error("the tracking answer has no tracking_results");
  for (const result of tracked.tracking_results) {
    if (result.errors?.length) console.log(`${result.tracking_id}: ${result.errors.map((e) => e.name).join(", ")}`);
    else console.log(`${result.tracking_id}: ${result.status}`);
  }
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
