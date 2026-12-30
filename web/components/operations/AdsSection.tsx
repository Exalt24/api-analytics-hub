"use client";

import { type FormEvent } from "react";
import { api, ApiError, formatMoney, type AdPlan } from "@/lib/api";
import { Said, useChange, useLoaded } from "./shared";

const WHOLE = /^\d{1,12}$/;

/** What one action of a plan does. Budgets are in the account's minor units. */
function words(a: AdPlan["actions"][number], currency: string): string {
  if (a.kind === "PAUSE_AD") return `Pause ad ${a.object_id}: ${a.reason}`;
  const money = (minor: string) => formatMoney(Number(minor), currency);
  return `Ad set ${a.object_id}: daily budget ${money(a.before)} to ${money(a.after)}. ${a.reason}`;
}

export function AdsSection({ canRun, canWrite }: { canRun: boolean; canWrite: boolean }) {
  const { data, error, reload } = useLoaded(api.ads);
  const change = useChange(reload);
  const plan = data?.plan ?? null;

  function make(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    const typed = ["min_spend", "dead_spend", "budget_ceiling"].map((k) => String(filled.get(k) ?? "").trim());
    void change.run("Reading the ad account", async () => {
      if (!typed.every((t) => WHOLE.test(t) && Number(t) > 0)) throw new ApiError(422, "Give the three amounts in whole cents.");
      const [min_spend, dead_spend, budget_ceiling] = typed.map(Number);
      const made = await api.newAdPlan({ min_spend, dead_spend, budget_ceiling }, 14, filled.get("daily") === "on");
      return `Plan ready, changes: ${made.actions.length}. Nothing was changed.`;
    });
  }

  function campaign(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    const name = String(filled.get("name") ?? "").trim();
    const cap = String(filled.get("cap") ?? "").trim();
    void change.run("Creating the campaign", async () => {
      if (!name || !WHOLE.test(cap) || Number(cap) <= 0) throw new ApiError(422, "Give a name and a spend cap in cents.");
      const made = await api.createCampaign(name, "OUTCOME_SALES", Number(cap));
      form.reset();
      return made.created ? `${name} is created, paused.` : `${name} was already there.`;
    });
  }

  return (
    <section data-focus-home aria-labelledby="ads-heading">
      <h2 id="ads-heading">Ad plan</h2>
      <p className="muted small">A plan only reads. Applying it changes the ads.</p>
      {canRun && data ? (
        <form className="signing-form" aria-label="Make an ad plan" onSubmit={make} noValidate>
          <label className="field">
            Judge an ad after, in cents
            <input name="min_spend" inputMode="numeric" defaultValue="5000" />
          </label>
          <label className="field">
            Stop with no sale after, in cents
            <input name="dead_spend" inputMode="numeric" defaultValue="3000" />
          </label>
          <label className="field">
            Highest daily budget, in cents
            <input name="budget_ceiling" inputMode="numeric" defaultValue="20000" />
          </label>
          <label className="check">
            <input type="checkbox" name="daily" defaultChecked={data.daily} /> Make it again every day
          </label>
          <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
            Make a plan
          </button>
        </form>
      ) : null}
      {plan ? (
        <>
          <p className="muted small">
            {plan.since} to {plan.until}
            {plan.trigger === "clock" ? ", made by the daily run" : ""}
            {plan.applied_at ? ", applied" : ""}.
          </p>
          <div className="table-wrap">
            <table aria-label="Ads ranked">
              <thead>
                <tr>
                  <th>Ad</th>
                  <th>Label</th>
                  <th>Spend</th>
                  <th>Purchases</th>
                  <th>Return</th>
                  <th>Why (money in cents, 10,000 bp is 1.00x)</th>
                </tr>
              </thead>
              <tbody>
                {plan.stats.map((s) => (
                  <tr key={s.ad_id}>
                    <th scope="row">{s.ad_id}</th>
                    <td>{s.label}</td>
                    <td>{formatMoney(s.spend, plan.currency || null)}</td>
                    <td>{s.purchases}</td>
                    <td>{s.roas_bp === null ? "" : `${(s.roas_bp / 10000).toFixed(2)}x`}</td>
                    <td>{s.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {plan.actions.length === 0 ? <p className="empty">The plan changes nothing.</p> : null}
          <ul aria-label="Planned changes">
            {plan.actions.map((a) => (
              <li key={a.key}>{words(a, plan.currency)}</li>
            ))}
          </ul>
          {plan.actions.length > 0 && canWrite && !plan.applied_at ? (
            <details className="ask">
              <summary>Apply this plan</summary>
              <p>This changes the ad account as listed above.</p>
              <button
                type="button"
                className="linkish"
                onClick={() =>
                  void change.run("Applying the plan", async () => {
                    const done = await api.applyAdPlan(plan.id);
                    const applied = done.writes?.filter((w) => w.outcome === "APPLIED").length ?? 0;
                    return `Changes applied: ${applied}.${done.stopped_by ? " Meta asked to wait, so apply again later." : ""}`;
                  })
                }
              >
                Yes, apply it
              </button>
            </details>
          ) : null}
          {plan.campaigns.length > 0 ? (
            <ul className="signing-list" aria-label="Campaigns">
              {plan.campaigns.map((c) => (
                <li key={c.id}>
                  <strong>{c.name}</strong> ({c.status ?? "unknown"} at plan time)
                  {canWrite ? (
                    <details className="ask">
                      <summary aria-label={`Change ${c.name}`}>Change</summary>
                      <button type="button" className="linkish" onClick={() => void change.run("Pausing", async () => (await api.setAdStatus(c.id, "PAUSED"), `${c.name} is paused.`))}>
                        Pause
                      </button>
                      <button type="button" className="linkish" onClick={() => void change.run("Resuming", async () => (await api.setAdStatus(c.id, "ACTIVE"), `${c.name} is running.`))}>
                        Resume spending
                      </button>
                      <form
                        className="signing-form"
                        aria-label={`Spend cap of ${c.name}`}
                        onSubmit={(e) => {
                          e.preventDefault();
                          const cap = String(new FormData(e.currentTarget).get("cap") ?? "").trim();
                          void change.run("Setting the cap", async () => {
                            if (!WHOLE.test(cap) || Number(cap) <= 0) throw new ApiError(422, "Give the cap in cents.");
                            await api.setSpendCap(c.id, Number(cap));
                            return `The spend cap of ${c.name} is set.`;
                          });
                        }}
                        noValidate
                      >
                        <label className="field">
                          Spend cap, in cents
                          <input name="cap" inputMode="numeric" />
                        </label>
                        <button type="submit" className="primary">
                          Set cap
                        </button>
                      </form>
                    </details>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
      {canWrite ? (
        <details className="ask">
          <summary>New campaign</summary>
          <form className="signing-form" aria-label="New campaign" onSubmit={campaign} noValidate>
            <label className="field">
              Name
              <input name="name" autoComplete="off" maxLength={200} />
            </label>
            <label className="field">
              Spend cap, in cents
              <input name="cap" inputMode="numeric" />
            </label>
            <button type="submit" className="primary">
              Create it paused
            </button>
          </form>
        </details>
      ) : null}
      {data && data.writes.length > 0 ? (
        <>
          <h3 className="sub-heading">Writes to the account</h3>
          <ul aria-label="Writes to the account">
            {data.writes.map((w, i) => (
              <li key={i} className="small">
                {w.at.slice(0, 16).replace("T", " ")} {w.kind} {w.object_id}: {w.before} to {w.after}, {w.outcome.toLowerCase()}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <Said change={change} loadError={error} />
    </section>
  );
}
