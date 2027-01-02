"use client";

import { useCallback, useEffect, useRef, type FormEvent } from "react";
import { amountText, api, ApiError, formatMoney, minorUnits, type AdPlan, type AdsState, type AdWrite } from "@/lib/api";
import { useChangedElsewhere } from "@/lib/changed";
import { Said, useChange, useLoaded } from "./shared";
import { moment } from "@/lib/messages";
import { emptier, takeNewer } from "@/lib/boxes";
import { WideTable } from "@/components/WideTable";
import { draft, editDraft } from "@/lib/drafts";

type Stat = AdPlan["stats"][number];

const LABEL: Record<string, string> = { WINNER: "Winner", DEAD: "No sales", LEARNING: "Too early to say", HOLD: "Not changed" };
const STATE: Record<string, string> = { ACTIVE: "running", PAUSED: "paused" };
/** The three amounts a plan is made from, with what a new account starts at, in minor units. */
const AMOUNTS = [
  ["min_spend", "Judge an ad after it has spent", 5000],
  ["dead_spend", "Stop with no sale after", 3000],
  ["budget_ceiling", "Highest daily budget", 20000],
] as const;

const money = (minor: number | string, currency: string) => formatMoney(Number(minor), currency || null);
const times = (bp: number) => (bp / 10000).toFixed(2);

/** Why an ad has its label, from the figures it was judged on. */
function why(s: Stat, plan: AdPlan): string {
  const p = plan.policy;
  const spent = money(s.spend, plan.currency);
  const back = times(s.roas_bp ?? 0);
  const wins = times(p.winner_roas_pct * 100);
  if (s.label === "DEAD") return `Spent ${money(s.tail_spend, plan.currency)} in the last ${p.dead_days} days with no sale.`;
  if (s.label === "WINNER") return `Returned ${back} times its cost: ${spent} spent, ${s.purchases} sales.`;
  if (s.label === "HOLD") {
    const lost = (s.roas_bp ?? 0) < 10000 ? " It brought back less than was spent on it." : "";
    return `Returned ${back} times its cost, under the winning ${wins}.${lost}`;
  }
  if (s.spend < p.min_spend) return `${spent} spent, judged after ${money(p.min_spend, plan.currency)}.`;
  if (s.reason.includes("not reported")) return "Meta did not report sales for every day it spent.";
  if (s.purchases < p.min_purchases) return `Sales so far: ${s.purchases}, judged after ${p.min_purchases}.`;
  return `Views so far: ${s.impressions}, judged after ${p.min_impressions}.`;
}

/** What one action of a plan does. */
function words(a: AdPlan["actions"][number], plan: AdPlan): string {
  const adName = (id: string) => plan.names?.ads?.[id] ?? id;
  if (a.kind === "PAUSE_AD") {
    const judged = plan.stats.find((s) => s.ad_id === a.object_id);
    return `Pause ad ${adName(a.object_id)}. ${judged && plan.policy ? why(judged, plan) : ""}`.trim();
  }
  const set = plan.names?.adsets?.[a.object_id] ?? a.object_id;
  const best = plan.stats.filter((s) => s.adset_id === a.object_id && s.label === "WINNER").sort((x, y) => (x.rank ?? Infinity) - (y.rank ?? Infinity))[0];
  const reason = best && plan.policy ? ` Best ad ${adName(best.ad_id)}. ${why(best, plan)}` : "";
  const [from, to] = [a.before, a.after].map((v) => money(v, plan.currency));
  return `Raise ad set ${set} from ${from} to ${to} a day.${reason}`;
}

/** One line of the log of writes, as a sentence. */
function written(w: AdWrite, state: AdsState, currency: string): string {
  const campaign = state.campaigns?.find((c) => c.id === w.object_id)?.name;
  const adName = state.plan?.names?.ads?.[w.object_id];
  const set = state.plan?.names?.adsets?.[w.object_id] ?? w.object_id;
  const object = campaign ? `campaign ${campaign}` : adName ? `ad ${adName}` : w.object_id;
  const cash = (v: string) => money(v, currency);
  const what =
    w.kind === "PAUSE_AD"
      ? `Paused ad ${adName ?? w.object_id}`
      : w.kind === "SCALE_ADSET"
        ? `Changed ad set ${set} from ${cash(w.before)} to ${cash(w.after)} a day`
        : w.kind === "SET_STATUS"
          ? `${w.after === "ACTIVE" ? "Resumed" : "Paused"} ${object}`
          : w.kind === "SPEND_CAP"
            ? `Set the spend cap of ${object} to ${cash(w.after)}`
            : w.kind === "REMOVE_SPEND_CAP"
              ? `Removed the spend cap of ${object}`
              : `Created campaign ${campaign ?? w.object_id}, paused`;
  if (w.outcome === "APPLIED") return `${what}.`;
  if (w.outcome === "ALREADY") return w.kind === "CREATE_CAMPAIGN" ? `Campaign ${campaign ?? w.object_id} was already there.` : `${what}: it was already so.`;
  if (w.outcome === "UNKNOWN") return `May or may not have been done: ${what.charAt(0).toLowerCase()}${what.slice(1)}.${w.detail ? ` ${w.detail}` : ""}`;
  return `Not done: ${what.charAt(0).toLowerCase()}${what.slice(1)}.${w.detail ? ` ${w.detail}` : ""}`;
}

export function AdsSection({ canRun, canWrite }: { canRun: boolean; canWrite: boolean }) {
  const { data, error, reload } = useLoaded(api.ads);
  useChangedElsewhere("connected", reload);
  const change = useChange(reload);
  const plan = data?.plan ?? null;
  const currency = data?.currency ?? plan?.currency ?? "";
  const campaigns = data?.campaigns ?? plan?.campaigns ?? [];
  const unit = currency || "USD";
  // what the plan form's amounts start at, written in the account's money
  const amounts = Object.fromEntries(AMOUNTS.map(([key, , start]) => [key, amountText(plan?.policy?.[key] ?? start, currency || null)]));
  const starts: Record<string, string | boolean> = { ...amounts, daily: Boolean(data?.daily) };
  const planForm = useRef<HTMLFormElement>(null);
  const drawn = useRef(starts);
  const keptPlan = useCallback((form: HTMLFormElement | null) => {
    planForm.current = form;
    return editDraft("ad-plan")(form);
  }, []);
  // the money or the plan read again changes them: a box left as it was takes the new amount, and a typed one keeps what was typed
  useEffect(() => {
    if (planForm.current) takeNewer(planForm.current, drawn.current, starts);
    drawn.current = starts;
  }, [JSON.stringify(starts)]);

  /** An amount box, in the account's money. */
  function amount(typed: FormDataEntryValue | null, box: string): number {
    const minor = minorUnits(String(typed ?? ""), currency || null);
    if (minor === null || minor <= 0) throw new ApiError(422, `Write an amount of money above zero, like ${amountText(5000, currency || null)}.`, [box]);
    return minor;
  }

  function make(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    // what the boxes were drawn from, so that a screen left open cannot put old limits back unasked
    const seen = drawn.current;
    const was = { ...Object.fromEntries(AMOUNTS.map(([key]) => [key, minorUnits(String(seen[key]), currency || null) ?? 0])), daily: seen.daily === true };
    void change.run("Reading the ad account", async () => {
      const [min_spend, dead_spend, budget_ceiling] = AMOUNTS.map(([key]) => amount(filled.get(key), key));
      const made = await api.newAdPlan({ min_spend, dead_spend, budget_ceiling }, 14, filled.get("daily") === "on", was);
      return `Plan ready, changes: ${made.actions.length}. Nothing was changed.`;
    });
  }

  function campaign(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    const name = String(filled.get("name") ?? "").trim();
    void change.run("Creating the campaign", async () => {
      const empty = emptier(form);
      if (!name) throw new ApiError(422, "Give the campaign a name.");
      const made = await api.createCampaign(name, "OUTCOME_SALES", amount(filled.get("cap"), "cap"));
      empty();
      if (made.created) return `${name} is created, paused.`;
      const held = campaigns.find((c) => c.id === made.campaign_id)?.spend_cap;
      return `${name} was already there, and its spend cap was not changed${held ? `: it stays ${money(held, currency)}` : ""}.`;
    });
  }

  function apply(id: string) {
    void change.run("Applying the plan", async () => {
      const done = await api.applyAdPlan(id);
      const applied = done.applied ?? done.writes?.filter((w) => w.outcome === "APPLIED").length ?? 0;
      const unknown = done.unknown ?? 0;
      const wait = done.stopped_by ? " Meta asked to wait, so apply again later." : "";
      if (done.problems?.length || (done.stopped_by && applied === 0)) {
        await reload();
        // with a change unanswered, how many were made is not known: neither "nothing" nor "not all" is said
        const count = unknown > 0 ? (applied > 0 ? `Changes answered as applied: ${applied}.` : "") : applied === 0 ? "Nothing was applied." : `Changes applied: ${applied}, not all.`;
        throw new ApiError(424, `${count} ${(done.problems ?? []).join(" ")}${wait}`.trim());
      }
      return `Changes applied: ${applied}.${wait}`;
    });
  }

  return (
    <section data-focus-home aria-labelledby="ads-heading">
      <h2 id="ads-heading" tabIndex={-1}>Ad plan</h2>
      <p className="muted small">A plan only reads. Applying it changes the ads.</p>
      {canRun && data ? (
        <form ref={keptPlan} className="signing-form" aria-label="Make an ad plan" onSubmit={make} noValidate>
          {AMOUNTS.map(([key, label]) => (
            <label className="field" key={key}>
              {label} ({unit})
              <input name={key} inputMode="decimal" defaultValue={amounts[key]} />
            </label>
          ))}
          <label className="check">
            <input type="checkbox" name="daily" defaultChecked={data.daily} /> Make it again every day
          </label>
          <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
            Make a plan
          </button>
        </form>
      ) : null}
      {data && !plan && data.currency && campaigns.length === 0 ? <p className="small">Make a plan to list the campaigns already in this account. A plan only reads.</p> : null}
      {plan ? (
        <>
          <p className="muted small">
            {plan.since} to {plan.until}
            {plan.trigger === "clock" ? ", made by the daily run" : ""}
            {plan.applied_at ? ", applied" : ""}.
          </p>
          {plan.withheld ? (
            <p className="empty">{plan.withheld}</p>
          ) : plan.stats.length === 0 && plan.actions.length === 0 ? (
            // an empty table under "the plan changes nothing" read as every ad doing well, when there was no ad to judge
            <p className="empty">No ad in this account had results between {plan.since} and {plan.until}. Check that this is the ad account you meant.</p>
          ) : (
            <>
              <WideTable label="Ads ranked, scrollable">
                <table aria-label="Ads ranked">
                  <thead>
                    <tr>
                      <th>Ad</th>
                      <th>Verdict</th>
                      <th>Spend</th>
                      <th>Sales</th>
                      <th>Return</th>
                      <th>Why</th>
                    </tr>
                  </thead>
                  <tbody>
                    {plan.stats.map((s) => (
                      <tr key={s.ad_id}>
                        <th scope="row">{plan.names?.ads?.[s.ad_id] ?? s.ad_id}</th>
                        <td>{LABEL[s.label] ?? s.label}</td>
                        <td>{money(s.spend, plan.currency)}</td>
                        <td>{s.purchases}</td>
                        <td>{s.roas_bp === null ? "" : `${times(s.roas_bp)}x`}</td>
                        <td>{plan.policy ? why(s, plan) : s.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </WideTable>
              {plan.actions.length === 0 ? <p className="empty">The plan changes nothing.</p> : null}
              {plan.notes?.filter((n) => n.startsWith("Raised already")).map((n) => (
                <p className="muted small" key={n}>
                  {n}
                </p>
              ))}
              <ul aria-label="Planned changes">
                {plan.actions.map((a) => (
                  <li key={a.key}>{words(a, plan)}</li>
                ))}
              </ul>
              {plan.actions.length > 0 && canWrite && !plan.applied_at ? (
                <details className="ask">
                  <summary>Apply this plan</summary>
                  <p>This changes the ad account as listed above.</p>
                  <button type="button" className="linkish" onClick={() => apply(plan.id)}>
                    Yes, apply it
                  </button>
                </details>
              ) : null}
            </>
          )}
        </>
      ) : null}
      {campaigns.length > 0 ? (
        <ul className="signing-list" aria-label="Campaigns">
          {campaigns.map((c) => (
            <li key={c.id} data-focus-home>
              <strong>{c.name}</strong> ({STATE[c.status ?? ""] ?? "state unknown"}){c.spend_cap ? <span className="muted small"> Spend cap {money(c.spend_cap, currency)}</span> : null}
              {c.cap_unknown ? <span className="small"> The last change to its spend cap was not confirmed.</span> : null}
              {canWrite ? (
                <details className="ask">
                  <summary aria-label={`Change ${c.name}`} data-focus-target data-again-safe>
                    Change
                  </summary>
                  {c.status !== "PAUSED" ? (
                    <button type="button" className="linkish" aria-label={`Pause: ${c.name}`} onClick={() => void change.run("Pausing", async () => (await api.setAdStatus(c.id, "PAUSED"), `${c.name} is paused.`))}>
                      Pause
                    </button>
                  ) : null}
                  {c.status !== "ACTIVE" ? (
                    <button type="button" className="linkish" aria-label={`Resume spending: ${c.name}`} onClick={() => void change.run("Resuming", async () => (await api.setAdStatus(c.id, "ACTIVE"), `${c.name} is running.`))}>
                      Resume spending
                    </button>
                  ) : null}
                  <form
                    ref={editDraft(`cap-${c.id}`)}
                    className="signing-form"
                    aria-label={`Spend cap of ${c.name}`}
                    onSubmit={(e) => {
                      e.preventDefault();
                      const typed = new FormData(e.currentTarget).get("cap");
                      void change.run("Setting the cap", async () => {
                        await api.setSpendCap(c.id, amount(typed, "cap"));
                        return `The spend cap of ${c.name} is set.`;
                      });
                    }}
                    noValidate
                  >
                    <label className="field">
                      Spend cap ({unit})
                      <input name="cap" inputMode="decimal" />
                    </label>
                    <button type="submit" className="primary">
                      Set cap
                    </button>
                  </form>
                  {c.spend_cap ? (
                    <button type="button" className="linkish" aria-label={`Remove the cap: ${c.name}`} onClick={() => void change.run("Removing the cap", async () => (await api.removeSpendCap(c.id), `The spend cap of ${c.name} is removed.`))}>
                      Remove the cap
                    </button>
                  ) : null}
                </details>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {canWrite ? (
        <details className="ask">
          <summary>New campaign</summary>
          <form ref={draft("ad-campaign")} className="signing-form" aria-label="New campaign" onSubmit={campaign} noValidate>
            <label className="field">
              Name
              <input name="name" autoComplete="off" maxLength={200} />
            </label>
            <label className="field">
              Spend cap ({unit})
              <input name="cap" inputMode="decimal" />
            </label>
            <button type="submit" className="primary">
              Create it paused
            </button>
          </form>
        </details>
      ) : null}
      {data && data.writes.length > 0 ? (
        <>
          <h3 className="sub-heading">Changes made to the account</h3>
          <ul aria-label="Changes made to the account">
            {data.writes.map((w, i) => (
              <li key={i} className="small">
                {moment(w.at)}. {written(w, data, currency)}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <Said change={change} loadError={error} />
    </section>
  );
}
