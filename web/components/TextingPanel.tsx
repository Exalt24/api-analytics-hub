"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { KeyGate } from "@/components/KeyGate";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, unanswered, type Texting } from "@/lib/api";
import { utcStamp } from "@/lib/messages";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

const read = (form: HTMLFormElement, name: string) => String(new FormData(form).get(name) ?? "").trim();
/** A key stands for one text: pressed again it queues nothing twice, and other words or numbers get a key of their own. */
const newKey = () => `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

/** What became of a text the server had taken before, where its answer was lost. `retry`: it did not arrive, and the next press is a new send. */
function taken(state: string): { said: string; retry: boolean } {
  if (state === "queued" || state === "sending") return { said: "That text is already queued, so it was not queued twice.", retry: false };
  if (state === "sent" || state === "delivered") return { said: "That text already went out, so it was not sent again.", retry: false };
  return { said: `That text was taken before and is marked ${state}. Press Send to try it anew.`, retry: true };
}

export function TextingPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Texting | null);
  const [error, setError] = useState(null as string | null);
  // a read that failed is kept apart from a refused action: the next read that works clears it
  const [unread, setUnread] = useState(null as string | null);
  const [done, setDone] = useState("");
  const [doing, setDoing] = useState("");
  const [count, setCount] = useState("");
  const account = useAccount(apiKey, checkKey, data);
  // the key of the text still waiting for an answer, and the text it was made for
  const pending = useRef({ text: "", key: "" });
  const keepForm = useRef(false);
  const latest = useRef(0);
  const admin = account.state === "ok" && account.role === "admin";
  const maySend = !(account.state === "ok" && account.role === "viewer");

  const load = useCallback(async () => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) return setData(null);
    try {
      const answer = await api.texting();
      if (mine !== latest.current) return;
      setData(answer);
      setUnread(null);
    } catch (err) {
      if (mine !== latest.current) return;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) setData(null);
      setUnread(errorText(err, UNREACHED));
    }
  }, []);

  const keyChanged = useCallback(
    (key: string | null) => {
      setApiKey(key);
      setData(null);
      setError(null);
      setUnread(null);
      setDone("");
      void load();
    },
    [load],
  );
  useEffect(() => keyChanged(window.localStorage.getItem("apiKey")), [keyChanged]);
  // what is queued goes out and is answered while the page is open
  const waitingOnOne = data?.messages.some((m) => m.state === "queued" || m.state === "sending" || m.state === "sent") ?? false;
  useEffect(() => {
    if (!waitingOnOne) return;
    const timer = setInterval(() => void load(), 5000);
    return () => clearInterval(timer);
  }, [waitingOnOne, load]);

  async function change(event: FormEvent<HTMLFormElement>, what: string, run: (form: HTMLFormElement) => Promise<string>, keep = false) {
    event.preventDefault();
    const form = event.currentTarget;
    if (doing) return;
    setDoing(what);
    setError(null);
    setDone("");
    keepForm.current = keep;
    try {
      const said = await run(form);
      if (!keepForm.current) form.reset();
      setDone(said);
      announce(said);
    } catch (err) {
      setError(unanswered(err) ? "No answer came back. Look at the lists below before trying again." : errorText(err, UNREACHED));
    } finally {
      await load();
      setDoing("");
    }
  }

  const send = (event: FormEvent<HTMLFormElement>) =>
    change(event, "Queueing the text", async (form) => {
      const asked = { from_number: read(form, "from"), to_number: read(form, "to"), text: read(form, "text") };
      const text = JSON.stringify(asked);
      if (pending.current.text !== text) pending.current = { text, key: newKey() };
      const answer = await api.sendText({ ...asked, key: pending.current.key });
      pending.current = { text: "", key: "" };
      const before = answer.already ? taken(answer.state) : null;
      if (before?.retry) keepForm.current = true;
      else setCount("");
      return before ? before.said : `Queued as ${answer.segments} ${answer.segments === 1 ? "segment" : "segments"}.`;
    });

  async function measure(text: string) {
    if (!text) return setCount("");
    try {
      const answer = await api.countSegments(text);
      setCount(`${answer.segments} ${answer.segments === 1 ? "segment" : "segments"}${answer.encoding === "gsm7" ? "" : ", in the longer character set"}`);
    } catch {
      setCount("");
    }
  }

  const status = (what: "brands" | "campaigns", id: string, current: string) => {
    const goal = what === "brands" ? "verified" : "approved";
    if (!admin || current === goal) return null;
    return (
      <details className="ask">
        <summary aria-label={`Record ${id} as ${goal}`}>Record as {goal}</summary>
        <form className="signing-form" onSubmit={(e) => change(e, "Recording", async (form) => (await api.ruleRegistration(what, id, goal, read(form, "agency")), `${id} is recorded as ${goal}.`))} noValidate>
          <label className="field">
            Agency key
            <input type="password" name="agency" autoComplete="off" maxLength={200} />
          </label>
          <button type="submit" className="primary">
            Record
          </button>
        </form>
      </details>
    );
  };

  return (
    <>
      <KeyGate onSet={keyChanged} next="Register a sender, record who agreed, and send." account={account} />
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      {unread ? (
        <div className="error">
          <span role="alert">{unread}</span>
          {data ? null : (
            <button
              type="button"
              className="linkish"
              onClick={() => {
                setUnread(null);
                void load();
              }}
            >
              Try again
            </button>
          )}
        </div>
      ) : null}
      {done ? <p className="ok-note">{done}</p> : null}
      {doing ? <Waiting what={doing} /> : null}
      {apiKey && !data && !error && !unread ? <Waiting what="Loading" /> : null}

      {data ? (
        <>
          <section aria-labelledby="send-heading">
            <h2 id="send-heading">Send a text</h2>
            {!data.can_send ? <p className="muted">This server has no texting provider set up yet.</p> : null}
            {data.can_send && maySend ? (
              <form className="signing-form" onSubmit={send} noValidate>
                <label className="field">
                  From
                  <select name="from">
                    {data.numbers.map((n) => (
                      <option key={n.number}>{n.number}</option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  To
                  <input type="tel" name="to" autoComplete="off" placeholder="+15551234567" maxLength={16} />
                </label>
                <label className="field">
                  Text
                  <textarea name="text" rows={3} maxLength={1600} onBlur={(e) => void measure(e.target.value)} />
                </label>
                {count ? <p className="muted small">{count}</p> : null}
                <button type="submit" className="primary">
                  Send
                </button>
              </form>
            ) : null}
          </section>

          <section aria-labelledby="messages-heading">
            <h2 id="messages-heading">Sent and queued</h2>
            {data.messages.length === 0 ? <p className="empty">Nothing has been sent yet.</p> : null}
            <ul className="signing-list" aria-label="Texts">
              {data.messages.map((m) => (
                <li key={m.key}>
                  <strong>{m.to_number}</strong> {m.state}
                  {m.detail ? ` (${m.detail})` : ""}
                  <div>{m.body}</div>
                  <div className="muted small">
                    From {m.from_number}, {utcStamp(m.created_at)}
                  </div>
                </li>
              ))}
            </ul>
            {data.inbound.length > 0 ? (
              <>
                <h3>Replies received</h3>
                <ul className="signing-list" aria-label="Replies">
                  {data.inbound.map((m, i) => (
                    <li key={`${m.received_at}-${i}`}>
                      <strong>{m.from_number}</strong> {m.body}
                      <div className="muted small">{utcStamp(m.received_at)}</div>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
          </section>

          <section aria-labelledby="consent-heading">
            <h2 id="consent-heading">Who agreed</h2>
            <p className="muted small">
              {data.opt_ins} recorded, {data.opt_outs} stopped. A reply of STOP is obeyed by itself.
            </p>
            {maySend ? (
              <form
                className="signing-form"
                onSubmit={(e) =>
                  change(e, "Recording the agreement", async (form) => {
                    const zone = read(form, "zone");
                    const answer = await api.recordOptIn({ campaign_id: read(form, "campaign"), recipient: read(form, "recipient"), ...(zone ? { time_zone: zone } : {}) });
                    return `${answer.recipient} is recorded.`;
                  })
                }
                noValidate
              >
                <label className="field">
                  Campaign
                  <select name="campaign">
                    {data.campaigns.map((c) => (
                      <option key={c.campaign_id}>{c.campaign_id}</option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Their number
                  <input type="tel" name="recipient" autoComplete="off" placeholder="+15551234567" maxLength={16} />
                </label>
                <label className="field">
                  Their time zone (needed for marketing)
                  <input type="text" name="zone" autoComplete="off" placeholder="America/Chicago" maxLength={64} />
                </label>
                <button type="submit" className="primary">
                  Record agreement
                </button>
              </form>
            ) : null}
          </section>

          <section aria-labelledby="registration-heading">
            <h2 id="registration-heading">Registration</h2>
            <ul className="signing-list" aria-label="Brands">
              {data.brands.map((b) => (
                <li key={b.brand_id}>
                  Brand <strong>{b.brand_id}</strong>: {b.status}
                  {status("brands", b.brand_id, b.status)}
                </li>
              ))}
              {data.campaigns.map((c) => (
                <li key={c.campaign_id}>
                  Campaign <strong>{c.campaign_id}</strong> ({c.use_case}): {c.status}
                  {status("campaigns", c.campaign_id, c.status)}
                </li>
              ))}
              {data.numbers.map((n) => (
                <li key={n.number}>
                  Number <strong>{n.number}</strong> sends for {n.campaign_id}
                </li>
              ))}
            </ul>
            {admin ? (
              <>
                <form
                  className="signing-form"
                  aria-label="Add a brand"
                  onSubmit={(e) =>
                    change(e, "Adding the brand", async (form) => {
                      const tax = read(form, "tax");
                      const answer = await api.addBrand({ brand_id: read(form, "brand"), type: read(form, "type"), ...(tax ? { tax_id: tax } : {}) });
                      return `Brand ${answer.brand_id} is added.`;
                    })
                  }
                  noValidate
                >
                  <label className="field">
                    Brand short name
                    <input type="text" name="brand" autoComplete="off" maxLength={64} />
                  </label>
                  <label className="field">
                    Brand type
                    <select name="type">
                      <option value="low_volume_standard">Low volume</option>
                      <option value="standard">Standard</option>
                      <option value="sole_proprietor">Sole proprietor</option>
                    </select>
                  </label>
                  <label className="field">
                    Tax id
                    <input type="text" name="tax" autoComplete="off" maxLength={32} />
                  </label>
                  <button type="submit" className="primary">
                    Add brand
                  </button>
                </form>
                <form
                  className="signing-form"
                  aria-label="Add a campaign"
                  onSubmit={(e) =>
                    change(e, "Adding the campaign", async (form) => {
                      const answer = await api.addCampaign({
                        campaign_id: read(form, "campaign"),
                        brand_id: read(form, "brand"),
                        use_case: read(form, "use"),
                        marketing: new FormData(form).get("marketing") === "on",
                        opt_out_reply: read(form, "stop"),
                        help_reply: read(form, "help"),
                      });
                      return `Campaign ${answer.campaign_id} is added.`;
                    })
                  }
                  noValidate
                >
                  <label className="field">
                    Campaign short name
                    <input type="text" name="campaign" autoComplete="off" maxLength={64} />
                  </label>
                  <label className="field">
                    Under brand
                    <select name="brand">
                      {data.brands.map((b) => (
                        <option key={b.brand_id}>{b.brand_id}</option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    What it is for
                    <input type="text" name="use" autoComplete="off" maxLength={120} />
                  </label>
                  <label className="check">
                    <input type="checkbox" name="marketing" /> Marketing
                  </label>
                  <label className="field">
                    Answer to STOP
                    <input type="text" name="stop" autoComplete="off" maxLength={320} />
                  </label>
                  <label className="field">
                    Answer to HELP
                    <input type="text" name="help" autoComplete="off" maxLength={320} />
                  </label>
                  <button type="submit" className="primary">
                    Add campaign
                  </button>
                </form>
                <form
                  className="signing-form"
                  aria-label="Link a number"
                  onSubmit={(e) => change(e, "Linking the number", async (form) => (await api.linkNumber({ campaign_id: read(form, "campaign"), number: read(form, "number") }), "The number is linked."))}
                  noValidate
                >
                  <label className="field">
                    Sending number
                    <input type="tel" name="number" autoComplete="off" placeholder="+15551234567" maxLength={16} />
                  </label>
                  <label className="field">
                    For campaign
                    <select name="campaign">
                      {data.campaigns.map((c) => (
                        <option key={c.campaign_id}>{c.campaign_id}</option>
                      ))}
                    </select>
                  </label>
                  <button type="submit" className="primary">
                    Link number
                  </button>
                </form>
              </>
            ) : null}
          </section>
        </>
      ) : null}
    </>
  );
}
