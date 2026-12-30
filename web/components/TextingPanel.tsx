"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Answer, answerId, type Answered } from "@/components/Answer";
import { KeyGate } from "@/components/KeyGate";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, unanswered, type Texting } from "@/lib/api";
import { clearMarks, markBox } from "@/lib/boxes";
import { plural, utcStamp } from "@/lib/messages";
import { smsReason, smsState } from "@/lib/sms-words";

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
  return { said: `That text was taken before and is marked ${smsState(state)}. Press Send to try it anew.`, retry: true };
}

/** The boxes of these forms, by the server's name for the field. */
const BOXES: Record<string, string> = {
  from_number: "from", to_number: "to", recipient: "recipient", number: "number", time_zone: "zone", brand_id: "brand", campaign_id: "campaign", tax_id: "tax",
  use_case: "use", opt_out_reply: "stop", help_reply: "help", agency_key: "agency", text: "text", type: "type",
};
/** A refusal that comes as a sentence names its box in words. The first that is in the form is marked. */
const NAMED: [RegExp, string][] = [
  [/agency key/i, "agency"], [/time zone/i, "zone"], [/tax id/i, "tax"], [/^brand .* already/i, "brand"], [/^campaign .* already/i, "campaign"],
  [/already linked|registered to another/i, "number"], [/opt-in|asked to stop/i, "to"], [/not approved|not verified|not linked/i, "from"],
];

function markRefused(form: HTMLFormElement, err: unknown, at: string) {
  if (!(err instanceof ApiError)) return;
  const named = err.fields.map((field) => BOXES[field]).filter(Boolean);
  const inWords = NAMED.filter(([words]) => words.test(err.message)).map(([, box]) => box);
  for (const name of [...named, ...inWords]) if (name && markBox(form, name, answerId(at))) return;
}

export function TextingPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Texting | null);
  // what became of the last press, shown beside what was pressed
  const [answer, setAnswer] = useState(null as Answered);
  // a read that failed is kept apart from a refused action: the next read that works clears it
  const [unread, setUnread] = useState(null as string | null);
  const [count, setCount] = useState("");
  const account = useAccount(apiKey, checkKey, data);
  // the key of the text still waiting for an answer, and the text it was made for
  const pending = useRef({ text: "", key: "" });
  const keepForm = useRef(false);
  const latest = useRef(0);
  const busy = useRef(false);
  const find = useRef("");
  const admin = account.state === "ok" && account.role === "admin";
  const viewer = account.state === "ok" && account.role === "viewer";
  const maySend = !viewer;

  const load = useCallback(async () => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) return setData(null);
    try {
      const read = await api.texting(find.current || undefined);
      if (mine !== latest.current) return;
      setData(read);
      setUnread(null);
      return read;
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
      setAnswer(null);
      setUnread(null);
      find.current = "";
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

  /** One change at a time. `at` is where its answer is said, `form` the form it came from. */
  async function change(at: string, what: string, form: HTMLFormElement | null, run: () => Promise<string>, keep = false) {
    if (busy.current) return;
    busy.current = true;
    if (form) clearMarks(form);
    setAnswer({ at, doing: what });
    keepForm.current = keep;
    try {
      const said = await run();
      if (form && !keepForm.current) form.reset();
      setAnswer({ at, done: said });
      announce(said);
    } catch (err) {
      setAnswer({ at, error: unanswered(err) ? "No answer came back. Look at the lists on this page before trying again." : errorText(err, UNREACHED) });
      if (form) markRefused(form, err, at);
    } finally {
      await load();
      busy.current = false;
    }
  }

  /** `onSubmit` for a form whose press is one change. */
  const submit = (at: string, what: string, run: (form: HTMLFormElement) => Promise<string>, keep = false) => (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    void change(at, what, form, () => run(form), keep);
  };

  const send = submit("send", "Queueing the text", async (form) => {
    const asked = { from_number: read(form, "from"), to_number: read(form, "to"), text: read(form, "text") };
    const text = JSON.stringify(asked);
    if (pending.current.text !== text) pending.current = { text, key: newKey() };
    const answer = await api.sendText({ ...asked, key: pending.current.key });
    pending.current = { text: "", key: "" };
    const before = answer.already ? taken(answer.state) : null;
    if (before?.retry) keepForm.current = true;
    else setCount("");
    return before ? before.said : `Queued as ${plural(answer.segments, "segment")}.`;
  });

  async function measure(text: string) {
    if (!text) return setCount("");
    try {
      const answer = await api.countSegments(text);
      const words = `${plural(answer.segments, "segment")}${answer.encoding === "gsm7" ? "" : ", in the longer character set"}`;
      // said aloud too: the next thing reached is the button that sends it
      if (words !== count) announce(`This text is ${words}.`);
      setCount(words);
    } catch {
      setCount("");
    }
  }

  const search = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    find.current = read(event.currentTarget, "find");
    void load().then((found) => {
      if (!found) return;
      const words = find.current ? `Numbers found: ${found.consents.length}.` : "Showing the newest.";
      setAnswer({ at: "find", done: words });
      announce(words);
    });
  };

  /** A press that needs a second one, for what takes something away. */
  const confirm = (label: string, name: string, warning: string, yes: string, onYes: () => void) => (
    <details className="ask">
      <summary aria-label={name}>{label}</summary>
      <p className="muted small">{warning}</p>
      <button type="button" className="linkish" onClick={onYes}>
        {yes}
      </button>
    </details>
  );

  const status = (what: "brands" | "campaigns", id: string, current: string) => {
    const goal = what === "brands" ? "verified" : "approved";
    if (!admin || current === goal) return null;
    return (
      <details className="ask">
        <summary aria-label={`Record ${id} as ${goal}`}>Record as {goal}</summary>
        <form className="signing-form" onSubmit={submit(`${what}:${id}`, "Recording", async (form) => (await api.ruleRegistration(what, id, goal, read(form, "agency")), `${id} is recorded as ${goal}.`))} noValidate>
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

  const consents = data?.consents ?? [];

  return (
    <>
      <KeyGate onSet={keyChanged} next="Register a sender, record who agreed, and send." account={account} readOnly="A viewer key can read this page. Sending and recording need an operator or admin key." />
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
      {apiKey && !data && !unread ? <Waiting what="Loading" /> : null}

      {data ? (
        <>
          {!data.can_send ? <p className="muted">This server has no texting provider set up yet.</p> : null}
          {data.can_send && maySend ? (
            <section aria-labelledby="send-heading">
              <h2 id="send-heading">Send a text</h2>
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
                  <textarea name="text" rows={3} maxLength={1600} aria-describedby={count ? "sms-count" : undefined} onBlur={(e) => void measure(e.target.value)} />
                </label>
                {count ? (
                  <p id="sms-count" className="muted small">
                    {count}
                  </p>
                ) : null}
                <button type="submit" className="primary">
                  Send
                </button>
              </form>
              <Answer answer={answer} at="send" />
            </section>
          ) : null}

          <section aria-labelledby="messages-heading">
            <h2 id="messages-heading">Sent and queued</h2>
            {data.messages.length === 0 ? <p className="empty">Nothing has been sent yet.</p> : null}
            <ul className="signing-list" aria-label="Texts">
              {data.messages.map((m) => (
                <li key={m.key}>
                  <strong>{m.to_number}</strong> {smsState(m.state)}
                  {smsReason(m.detail, m.state) ? `: ${smsReason(m.detail, m.state)}` : ""}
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
            <form className="signing-form" aria-label="Find a number" onSubmit={search} noValidate>
              <label className="field">
                Find a number
                <input type="search" name="find" autoComplete="off" maxLength={20} />
              </label>
              <button type="submit" className="primary">
                Find
              </button>
            </form>
            <Answer answer={answer} at="find" />
            {consents.length === 0 ? <p className="empty">No number is listed.</p> : null}
            <ul className="signing-list" aria-label="Who agreed and who stopped">
              {consents.map((c) => {
                const at = `consent:${c.recipient}:${c.campaign_id ?? ""}`;
                return (
                  <li key={at}>
                    <strong>{c.recipient}</strong>{" "}
                    {c.stopped_at ? `stopped ${utcStamp(c.stopped_at)}: ${c.stopped_by === "staff" ? "recorded by your team" : "they replied STOP"}` : "agreed"}
                    <div className="muted small">
                      {c.campaign_id ? `${c.campaign_id}, agreed ${utcStamp(c.agreed_at ?? "")}${c.time_zone ? `, ${c.time_zone}` : ", no time zone"}` : "No agreement on record."}
                    </div>
                    {maySend && c.stopped_by === "staff"
                      ? confirm("Undo the stop", `Undo the stop for ${c.recipient}`, "For a stop recorded by mistake.", "Yes, undo it", () =>
                          void change("consents", "Undoing the stop", null, async () => (await api.removeStop(c.recipient), `The stop for ${c.recipient} is undone.`)),
                        )
                      : null}
                    {maySend && c.campaign_id
                      ? confirm("Remove agreement", `Remove the agreement of ${c.recipient} to ${c.campaign_id}`, "Nothing more is sent to them on this campaign.", "Yes, remove it", () => {
                          const campaign_id = c.campaign_id as string;
                          void change("consents", "Removing the agreement", null, async () => (await api.removeOptIn({ campaign_id, recipient: c.recipient }), `The agreement of ${c.recipient} is removed.`));
                        })
                      : null}
                  </li>
                );
              })}
            </ul>
            <Answer answer={answer} at="consents" />
            {maySend ? (
              <>
                <form
                  className="signing-form"
                  aria-label="Record an agreement"
                  onSubmit={submit("optin", "Recording the agreement", async (form) => {
                    const zone = read(form, "zone");
                    const answer = await api.recordOptIn({ campaign_id: read(form, "campaign"), recipient: read(form, "recipient"), ...(zone ? { time_zone: zone } : {}) });
                    return answer.stopped ? `${answer.recipient} is recorded. They asked to stop before, so nothing is sent until that is lifted.` : `${answer.recipient} is recorded.`;
                  })}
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
                <Answer answer={answer} at="optin" />
                <form
                  className="signing-form"
                  aria-label="Record a request to stop"
                  onSubmit={submit("stop", "Recording the request", async (form) => {
                    const answer = await api.recordStop(read(form, "recipient"));
                    return `${answer.recipient} will get no more texts.`;
                  })}
                  noValidate
                >
                  <label className="field">
                    Number that asked to stop, by phone or mail
                    <input type="tel" name="recipient" autoComplete="off" placeholder="+15551234567" maxLength={16} />
                  </label>
                  <button type="submit" className="primary">
                    Record the request
                  </button>
                </form>
                <Answer answer={answer} at="stop" />
              </>
            ) : null}
          </section>

          <section aria-labelledby="registration-heading">
            <h2 id="registration-heading">Registration</h2>
            {data.brands.length + data.campaigns.length + data.numbers.length === 0 ? <p className="muted">Nothing is registered yet.</p> : null}
            <ul className="signing-list" aria-label="Brands">
              {data.brands.map((b) => (
                <li key={`brand-${b.brand_id}`}>
                  Brand <strong>{b.brand_id}</strong>: {b.status}
                  {status("brands", b.brand_id, b.status)}
                  {admin ? (
                    <>
                      <details className="ask">
                        <summary aria-label={`Edit brand ${b.brand_id}`}>Edit</summary>
                        <form
                          className="signing-form"
                          aria-label={`Edit brand ${b.brand_id}`}
                          onSubmit={submit(
                            `brands:${b.brand_id}`,
                            "Saving the brand",
                            async (form) => {
                              const tax = read(form, "tax");
                              const answer = await api.changeBrand(b.brand_id, { type: read(form, "type"), ...(tax ? { tax_id: tax } : {}) });
                              return `Brand ${b.brand_id} is saved and ${answer.status}.`;
                            },
                            true,
                          )}
                          noValidate
                        >
                          <label className="field">
                            Brand type
                            <select name="type" defaultValue={b.type}>
                              <option value="low_volume_standard">Low volume</option>
                              <option value="standard">Standard</option>
                              <option value="sole_proprietor">Sole proprietor</option>
                            </select>
                          </label>
                          <label className="field">
                            Tax id
                            <input type="text" name="tax" autoComplete="off" maxLength={32} defaultValue={b.tax_id ?? ""} />
                          </label>
                          <button type="submit" className="primary">
                            Save brand
                          </button>
                        </form>
                      </details>
                      {confirm("Remove", `Remove brand ${b.brand_id}`, "Its campaigns have to be removed first.", "Yes, remove it", () =>
                        void change("registration", "Removing the brand", null, async () => (await api.removeRegistration("brands", b.brand_id), `Brand ${b.brand_id} is removed.`)),
                      )}
                    </>
                  ) : null}
                  <Answer answer={answer} at={`brands:${b.brand_id}`} />
                </li>
              ))}
              {data.campaigns.map((c) => (
                <li key={`campaign-${c.campaign_id}`}>
                  Campaign <strong>{c.campaign_id}</strong> ({c.use_case}): {c.status}
                  {status("campaigns", c.campaign_id, c.status)}
                  {admin ? (
                    <>
                      <details className="ask">
                        <summary aria-label={`Edit campaign ${c.campaign_id}`}>Edit</summary>
                        <form
                          className="signing-form"
                          aria-label={`Edit campaign ${c.campaign_id}`}
                          onSubmit={submit(
                            `campaigns:${c.campaign_id}`,
                            "Saving the campaign",
                            async (form) => {
                              const answer = await api.changeCampaign(c.campaign_id, {
                                use_case: read(form, "use"),
                                marketing: new FormData(form).get("marketing") === "on",
                                opt_out_reply: read(form, "stop"),
                                help_reply: read(form, "help"),
                              });
                              return `Campaign ${c.campaign_id} is saved and ${answer.status}.`;
                            },
                            true,
                          )}
                          noValidate
                        >
                          <label className="field">
                            What it is for
                            <input type="text" name="use" autoComplete="off" maxLength={120} defaultValue={c.use_case} />
                          </label>
                          <label className="check">
                            <input type="checkbox" name="marketing" defaultChecked={c.marketing} /> Marketing
                          </label>
                          <label className="field">
                            Answer to STOP
                            <input type="text" name="stop" autoComplete="off" maxLength={320} defaultValue={c.opt_out_reply ?? ""} />
                          </label>
                          <label className="field">
                            Answer to HELP
                            <input type="text" name="help" autoComplete="off" maxLength={320} defaultValue={c.help_reply ?? ""} />
                          </label>
                          <button type="submit" className="primary">
                            Save campaign
                          </button>
                        </form>
                      </details>
                      {confirm("Remove", `Remove campaign ${c.campaign_id}`, "The agreements recorded for it are removed with it. Stops stay.", "Yes, remove it", () =>
                        void change("registration", "Removing the campaign", null, async () => (await api.removeRegistration("campaigns", c.campaign_id), `Campaign ${c.campaign_id} is removed.`)),
                      )}
                    </>
                  ) : null}
                  <Answer answer={answer} at={`campaigns:${c.campaign_id}`} />
                </li>
              ))}
              {data.numbers.map((n) => (
                <li key={`number-${n.number}`}>
                  Number <strong>{n.number}</strong> sends for {n.campaign_id}
                  {admin
                    ? confirm("Unlink", `Unlink ${n.number}`, "Nothing can be sent from it until it is linked again.", "Yes, unlink it", () =>
                        void change("registration", "Unlinking the number", null, async () => (await api.unlinkNumber(n.number), `${n.number} is unlinked.`)),
                      )
                    : null}
                </li>
              ))}
            </ul>
            <Answer answer={answer} at="registration" />
            {admin ? (
              <>
                <form
                  className="signing-form"
                  aria-label="Add a brand"
                  onSubmit={submit("brand", "Adding the brand", async (form) => {
                    const tax = read(form, "tax");
                    const answer = await api.addBrand({ brand_id: read(form, "brand"), type: read(form, "type"), ...(tax ? { tax_id: tax } : {}) });
                    return `Brand ${answer.brand_id} is added.`;
                  })}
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
                <Answer answer={answer} at="brand" />
                <form
                  className="signing-form"
                  aria-label="Add a campaign"
                  onSubmit={submit("campaign", "Adding the campaign", async (form) => {
                    const answer = await api.addCampaign({
                      campaign_id: read(form, "campaign"),
                      brand_id: read(form, "brand"),
                      use_case: read(form, "use"),
                      marketing: new FormData(form).get("marketing") === "on",
                      opt_out_reply: read(form, "stop"),
                      help_reply: read(form, "help"),
                    });
                    return `Campaign ${answer.campaign_id} is added.`;
                  })}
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
                <Answer answer={answer} at="campaign" />
                <form
                  className="signing-form"
                  aria-label="Link a number"
                  onSubmit={submit("number", "Linking the number", async (form) => (await api.linkNumber({ campaign_id: read(form, "campaign"), number: read(form, "number") }), "The number is linked."))}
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
                <Answer answer={answer} at="number" />
              </>
            ) : null}
          </section>
        </>
      ) : null}
    </>
  );
}
