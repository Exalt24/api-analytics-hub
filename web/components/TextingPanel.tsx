"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Answer, answerId, withGap } from "@/components/Answer";
import { KeptSelect } from "@/components/KeptSelect";
import { KeyGate } from "@/components/KeyGate";
import { useLateWrites } from "@/lib/late";
import { answered, keyFor } from "@/lib/send-key";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { useFailure } from "@/lib/failure";
import { held, showOlder } from "@/lib/focus";
import { ApiError, api, errorText, type Texting } from "@/lib/api";
import { emptier, linesFor, markBox, takeNewer } from "@/lib/boxes";
import { moment, plural } from "@/lib/messages";
import { usePress, type Place } from "@/lib/press";
import { smsReason, smsState } from "@/lib/sms-words";
import { draft, editDraft } from "@/lib/drafts";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
/** As many as the server's first answer holds; one press asks for this many more. */
const TEXTS = 50;
const REPLIES = 20;

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

const read = (form: HTMLFormElement, name: string) => String(new FormData(form).get(name) ?? "").trim();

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

const BRAND_TYPES = [
  ["low_volume_standard", "Low volume"],
  ["standard", "Standard"],
  ["sole_proprietor", "Sole proprietor"],
] as const;

type Save = (form: HTMLFormElement, work: () => Promise<string>) => void;
type Brand = Texting["brands"][number];
type Campaign = Texting["campaigns"][number];

const brandBoxes = (b: Brand) => ({ type: b.type, tax: b.tax_id ?? "" });
const campaignBoxes = (c: Campaign) => ({ use: c.use_case, marketing: c.marketing, stop: c.opt_out_reply ?? "", help: c.help_reply ?? "" });

/**
 * The edit boxes of one brand. What they were drawn from goes with the save, so that a save made from an old screen is refused rather than
 * putting back what someone else changed. `latest` reads the brand again after such a refusal.
 */
function BrandForm({ brand, save, latest }: { brand: Brand; save: Save; latest: () => Promise<Brand | undefined> }) {
  const [drawn, setDrawn] = useState(() => brandBoxes(brand));
  const [warned, setWarned] = useState("");
  const words = (boxes: typeof drawn) => ({ type: boxes.type, tax_id: boxes.tax || null });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const sent = { type: read(form, "type"), tax: read(form, "tax") };
    // approval is lost by this change and only the agency can give it back: it is said, and saved on the second press
    const asking = JSON.stringify(sent);
    if (brand.status === "verified" && (sent.type !== drawn.type || sent.tax !== drawn.tax) && warned !== asking) return setWarned(asking);
    save(form, async () => {
      try {
        const answer = await api.changeBrand(brand.brand_id, { type: sent.type, ...(sent.tax ? { tax_id: sent.tax } : {}), seen: words(drawn) });
        setDrawn(sent);
        setWarned("");
        return `Brand ${brand.brand_id} is saved and ${answer.status}.`;
      } catch (err) {
        const now = err instanceof ApiError && err.status === 409 ? await latest() : undefined;
        if (now) setDrawn(takeNewer(form, drawn, brandBoxes(now)));
        throw err;
      }
    });
  }

  return (
    <form ref={editDraft(`brand-${brand.brand_id}`)} className="signing-form" aria-label={`Edit brand ${brand.brand_id}`} onSubmit={submit} noValidate>
      <label className="field">
        Brand type
        <select name="type" defaultValue={drawn.type}>
          {BRAND_TYPES.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        Tax id
        <input type="text" name="tax" autoComplete="off" maxLength={32} defaultValue={drawn.tax} />
      </label>
      {warned ? (
        <p className="bad small" role="alert">
          Saving this change sets the brand back to pending: its campaigns send no texts to US numbers until the agency records it as verified again. Press Save anyway to go on.
        </p>
      ) : null}
      <button type="submit" className="primary">
        {warned ? "Save anyway" : "Save brand"}
      </button>
    </form>
  );
}

/** As BrandForm, for one campaign. */
function CampaignForm({ campaign, save, latest }: { campaign: Campaign; save: Save; latest: () => Promise<Campaign | undefined> }) {
  const [drawn, setDrawn] = useState(() => campaignBoxes(campaign));
  const [warned, setWarned] = useState("");
  const words = (boxes: typeof drawn) => ({ use_case: boxes.use, marketing: boxes.marketing, opt_out_reply: boxes.stop, help_reply: boxes.help });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const sent = { use: read(form, "use"), marketing: new FormData(form).get("marketing") === "on", stop: read(form, "stop"), help: read(form, "help") };
    // approval is lost by this change and only the agency can give it back: it is said, and saved on the second press
    const asking = JSON.stringify(sent);
    if (campaign.status === "approved" && (sent.use !== drawn.use || sent.marketing !== drawn.marketing) && warned !== asking) return setWarned(asking);
    save(form, async () => {
      try {
        const answer = await api.changeCampaign(campaign.campaign_id, { ...words(sent), seen: words(drawn) });
        setDrawn(sent);
        setWarned("");
        return `Campaign ${campaign.campaign_id} is saved and ${answer.status}.`;
      } catch (err) {
        const now = err instanceof ApiError && err.status === 409 ? await latest() : undefined;
        if (now) setDrawn(takeNewer(form, drawn, campaignBoxes(now)));
        throw err;
      }
    });
  }

  return (
    <form ref={editDraft(`campaign-${campaign.campaign_id}`)} className="signing-form" aria-label={`Edit campaign ${campaign.campaign_id}`} onSubmit={submit} noValidate>
      <label className="field">
        What it is for
        <input type="text" name="use" autoComplete="off" maxLength={120} defaultValue={drawn.use} />
      </label>
      <label className="check">
        <input type="checkbox" name="marketing" defaultChecked={drawn.marketing} /> Marketing
      </label>
      <label className="field">
        Answer to STOP
        <textarea className="grows" name="stop" rows={linesFor(drawn.stop)} maxLength={320} defaultValue={drawn.stop} />
      </label>
      <label className="field">
        Answer to HELP
        <textarea className="grows" name="help" rows={linesFor(drawn.help)} maxLength={320} defaultValue={drawn.help} />
      </label>
      {warned ? (
        <p className="bad small" role="alert">
          Saving this change sets the campaign back to pending: its numbers send no texts to US numbers until the agency records the approval again. Press Save anyway to go on.
        </p>
      ) : null}
      <button type="submit" className="primary">
        {warned ? "Save anyway" : "Save campaign"}
      </button>
    </form>
  );
}

export function TextingPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Texting | null);
  // a read that failed is kept apart from a refused action: the next read that works clears it
  const [unread, setUnread] = useFailure();
  const [count, setCount] = useState("");
  const account = useAccount(apiKey, checkKey, data);
  const latest = useRef(0);
  // what Find holds, and how many texts and replies were asked for beyond the first answer
  const find = useRef("");
  const more = useRef({ texts: 0, replies: 0 });
  const [searched, setSearched] = useState("");
  const admin = account.state === "ok" && account.role === "admin";
  const viewer = account.state === "ok" && account.role === "viewer";
  const maySend = !viewer;

  // each text's state as last read, so that one that ends while the page is open is said
  const states = useRef(new Map<string, string>());
  // when the newest reply read so far arrived; null before the first reading of an account
  const heard = useRef<string | null>(null);
  // true once the lists are on the screen, where a press can be answered beside what was pressed
  const drawn = useRef(false);
  /** `again` is a press: a failure that reads as the one on screen is then said. A poll is not one. `beside` takes the failure of a press made on the lists. */
  const load = useCallback(async (again?: boolean, beside?: (words: string) => void) => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) return void setData(null);
    try {
      const { texts, replies } = more.current;
      const read = await (texts || replies ? api.texting(find.current || undefined, texts || TEXTS, replies || REPLIES) : api.texting(find.current || undefined));
      if (mine !== latest.current) return;
      const onItsWay = ["queued", "sending", "sent"];
      const ended = read.messages.filter((m) => onItsWay.includes(states.current.get(m.key) ?? "") && !onItsWay.includes(m.state));
      states.current = new Map(read.messages.map((m) => [m.key, m.state]));
      const since = heard.current;
      const arrived = since === null ? [] : read.inbound.filter((r) => r.received_at > since);
      heard.current = read.inbound.reduce((newest, r) => (r.received_at > newest ? r.received_at : newest), since ?? "");
      const said = ended.map((m) => `The text to ${m.to_number} is ${smsState(m.state)}.`);
      if (arrived.length > 0) said.push(arrived.length === 1 ? `A new reply from ${arrived[0].from_number}.` : `${arrived.length} new replies.`);
      if (said.length > 0) announce(said.join(" "));
      setData(read);
      drawn.current = true;
      setSearched(find.current);
      setUnread(null);
      return read;
    } catch (err) {
      if (mine !== latest.current) return;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        drawn.current = false;
        setData(null);
      }
      // the top of the page can be screens above what was pressed
      if (beside && drawn.current) return void beside(errorText(err, UNREACHED));
      setUnread(errorText(err, UNREACHED), again);
    }
  }, [setUnread]);

  useLateWrites(load);

  // what became of the last press, shown beside what was pressed
  const { answer, setAnswer, press } = usePress(load, apiKey);

  const keyChanged = useCallback(
    (key: string | null) => {
      setApiKey(key);
      drawn.current = false;
      heard.current = null;
      setData(null);
      setAnswer(null);
      setUnread(null);
      find.current = "";
      more.current = { texts: 0, replies: 0 };
      void load();
    },
    [load, setAnswer],
  );
  useEffect(() => keyChanged(window.localStorage.getItem("apiKey")), [keyChanged]);
  // what is queued goes out and is answered while the page is open, and a reply can arrive at any time: it is looked for less often then,
  // and at once when the tab is come back to
  const waitingOnOne = data?.messages.some((m) => m.state === "queued" || m.state === "sending" || m.state === "sent") ?? false;
  useEffect(() => {
    const seen = () => {
      if (document.visibilityState === "visible") void load();
    };
    const timer = setInterval(waitingOnOne ? () => void load() : seen, waitingOnOne ? 5000 : 30_000);
    document.addEventListener("visibilitychange", seen);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", seen);
    };
  }, [waitingOnOne, load]);

  /** One change at a time. `at` is where its answer is said, `form` the form it came from. */
  const change = (at: string, what: string, form: HTMLFormElement | null, run: () => Promise<string>, place?: Place) =>
    void press(at, form, what, run, (err) => void (form && markRefused(form, err, at)), place);

  /** `onSubmit` for a form whose press adds something: its boxes are emptied for the next one once it worked. */
  const submit = (at: string, what: string, run: (form: HTMLFormElement) => Promise<string>) => (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    change(at, what, form, async () => {
      const empty = emptier(form);
      const said = await run(form);
      empty();
      return said;
    });
  };

  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    change("send", "Queueing the text", form, async () => {
      const empty = emptier(form);
      const asked = { from_number: read(form, "from"), to_number: read(form, "to"), text: read(form, "text") };
      // one key for one text until it is answered, wherever the page has been since
      const text = JSON.stringify([apiKey, asked]);
      const answer = await api.sendText({ ...asked, key: keyFor(text) });
      answered(text);
      const before = answer.already ? taken(answer.state) : null;
      // a text that did not arrive stays in its boxes to be sent again
      if (!before?.retry) {
        empty();
        setCount("");
      }
      return before ? before.said : `Queued as ${plural(answer.segments, "segment")}.`;
    });
  };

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
    const typed = read(event.currentTarget, "find");
    if (typed.trim() && !/[0-9]/.test(typed)) {
      const words = "Type part of a number to find it.";
      setAnswer({ at: "find", done: words });
      return announce(words);
    }
    find.current = typed;
    more.current = { texts: 0, replies: 0 };
    // the lists above the box are filtered too, so the box is held where it is while they shrink or grow
    void held(async () => {
      const found = await load(true, (error) => setAnswer({ at: "find", error }));
      if (!found) return;
      const words = find.current ? `Numbers found: ${found.consents.length}.` : "Showing the newest.";
      setAnswer({ at: "find", done: words });
      announce(words);
    });
  };

  const older = (what: "texts" | "replies", first: number) => (
    <>
      <button
        type="button"
        className="linkish"
        onClick={(e) => {
          more.current[what] = (more.current[what] || first) + first;
          setAnswer((shown) => (shown?.at === `older:${what}` ? null : shown));
          showOlder(e.currentTarget, what, () => load(true, (error) => setAnswer({ at: `older:${what}`, error })));
        }}
      >
        Show older {what}
      </button>
      <Answer answer={answer} at={`older:${what}`} />
    </>
  );

  /** A press that needs a second one, for what takes something away. */
  const confirm = (label: string, name: string, warning: string, yes: string, onYes: () => void) => (
    <details className="ask">
      <summary aria-label={name}>{label}</summary>
      <p className="muted small">{warning}</p>
      {/* named for what it takes away, so that several open at once are told apart */}
      <button type="button" className="linkish" aria-label={`${yes}: ${name.replace(/^(Remove|Undo the|Unlink|Record a) /, "")}`} onClick={onYes}>
        {yes}
      </button>
    </details>
  );

  const status = (what: "brands" | "campaigns", id: string, current: string) => {
    const goal = what === "brands" ? "verified" : "approved";
    if (!admin || current === goal) return null;
    return (
      <details className="ask">
        <summary aria-label={`Record as ${goal}: ${id}`}>Record as {goal}</summary>
        <form data-forgets="its one box is a password" className="signing-form" aria-label={`Record ${id} as ${goal}`} onSubmit={submit(`${what}:${id}`, "Recording", async (form) => (await api.ruleRegistration(what, id, goal, read(form, "agency")), `${id} is recorded as ${goal}.`))} noValidate>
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

  /** A form that needs something registered first says what, in place of boxes with nothing to choose. */
  const first = (what: string) => <p className="muted">{admin ? `${what} first, under Registration.` : "An admin has to finish the registration first."}</p>;

  /** The brands, campaigns and numbers as one list, each with the place its answer is said. */
  const registered = data
    ? [
        ...data.brands.map((b) => ({ at: `brands:${b.brand_id}`, brand: b, campaign: undefined, number: undefined })),
        ...data.campaigns.map((c) => ({ at: `campaigns:${c.campaign_id}`, brand: undefined, campaign: c, number: undefined })),
        ...data.numbers.map((n) => ({ at: `numbers:${n.number}`, brand: undefined, campaign: undefined, number: n })),
      ]
    : [];
  const consents = (data?.consents ?? []).map((c) => ({ ...c, at: `consent:${c.recipient}:${c.campaign_id ?? ""}` }));
  const gone = (
    <li key="gone">
      <Answer answer={answer} at={answer?.at ?? ""} />
    </li>
  );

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
              onClick={() => void load(true)}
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
              {data.numbers.length === 0 ? first("Link a sending number") : null}
              {data.numbers.length > 0 ? (
                <form ref={draft("text")} className="signing-form" onSubmit={send} noValidate>
                  <label className="field">
                    From
                    <KeptSelect name="from" choices={data.numbers.map((n) => ({ value: n.number, label: n.number }))} />
                  </label>
                  <label className="field">
                    To
                    <input type="tel" name="to" autoComplete="off" placeholder="+15551234567" />
                  </label>
                  <label className="field">
                    Text
                    <textarea name="text" rows={3} maxLength={1600} aria-describedby={count ? "sms-count" : undefined} onBlur={(e) => void measure(e.target.value)} />
                  </label>
                  <button type="submit" className="primary">
                    Send
                  </button>
                  {/* after the button, on a line of its own: it arrives as the pointer goes down on Send, which must not move */}
                  {count ? (
                    <p id="sms-count" className="muted small under">
                      {count}
                    </p>
                  ) : null}
                </form>
              ) : null}
              <Answer answer={answer} at="send" />
            </section>
          ) : null}

          <section aria-labelledby="messages-heading">
            <h2 id="messages-heading">Sent and queued</h2>
            {data.messages.length === 0 ? <p className="empty">{searched ? "No text to that number." : "Nothing has been sent yet."}</p> : null}
            <ul className="signing-list" aria-label="Texts">
              {data.messages.map((m) => (
                <li key={m.key}>
                  <strong>{m.to_number}</strong> {smsState(m.state)}
                  {smsReason(m.detail, m.state) ? `: ${smsReason(m.detail, m.state)}` : ""}
                  {m.parts_sent ? `. ${m.parts_sent} of its ${m.segments} parts did go, and the rest was refunded` : ""}
                  <div>{m.body}</div>
                  <div className="muted small">
                    From {m.from_number}, {moment(m.created_at)}
                  </div>
                </li>
              ))}
            </ul>
            {data.older_texts ? older("texts", TEXTS) : null}
            {data.inbound.length > 0 ? (
              <>
                <h3>Replies received</h3>
                <ul className="signing-list" aria-label="Replies">
                  {data.inbound.map((m, i) => {
                    const at = `reply:${m.from_number}:${m.received_at}`;
                    return (
                      <li key={`${m.received_at}-${i}`}>
                        <strong>{m.from_number}</strong> {m.body}
                        <div className="muted small">{moment(m.received_at)}</div>
                        {m.asks_to_stop ? <p className="notice small">This reply may be asking you to stop.</p> : null}
                        {m.asks_to_stop && maySend
                          ? confirm("Record a stop", `Record a stop for ${m.from_number}, reply of ${moment(m.received_at)}`, "Nothing more is sent to this number.", "Yes, record it", () =>
                              change(at, "Recording the request", null, async () => (await api.recordStop(m.from_number), `The request of ${m.from_number} is recorded. Nothing more is sent to them.`)),
                            )
                          : null}
                        <Answer answer={answer} at={at} />
                      </li>
                    );
                  })}
                </ul>
                {data.older_replies ? older("replies", REPLIES) : null}
              </>
            ) : null}
          </section>

          <section aria-labelledby="consent-heading">
            <h2 id="consent-heading">Who agreed</h2>
            <p className="muted small">
              {data.opt_ins} recorded, {data.opt_outs} stopped. A reply of STOP is obeyed by itself; common ways of asking to stop are marked under Replies received, so read the others too.
            </p>
            <form data-forgets="a search" className="signing-form" aria-label="Find a number" onSubmit={search} noValidate>
              <label className="field">
                Find a number
                <input type="search" name="find" autoComplete="off" />
              </label>
              <button type="submit" className="primary">
                Find
              </button>
            </form>
            <Answer answer={answer} at="find" />
            {consents.length === 0 ? <p className="empty">No number is listed.</p> : null}
            <ul className="signing-list" aria-label="Who agreed and who stopped">
              {withGap(consents, "consents", (c) => c.at, answer).map((c, i) => {
                if (!c) return gone;
                const { at } = c;
                const place = { list: "consents", place: i };
                return (
                  <li key={at}>
                    <strong>{c.recipient}</strong>{" "}
                    {c.stopped_at ? `stopped ${moment(c.stopped_at)}: ${c.stopped_by === "staff" ? "recorded by your team" : "they replied STOP"}` : "agreed"}
                    <div className="muted small">
                      {c.campaign_id ? `${c.campaign_id}, agreed ${moment(c.agreed_at ?? "")}${c.time_zone ? `, ${c.time_zone}` : ", no time zone"}` : "No agreement on record."}
                    </div>
                    {maySend && c.stopped_by === "staff"
                      ? confirm("Undo the stop", `Undo the stop for ${c.recipient}`, "For a stop recorded by mistake.", "Yes, undo it", () =>
                          change(at, "Undoing the stop", null, async () => (await api.removeStop(c.recipient), `The stop for ${c.recipient} is undone.`), place),
                        )
                      : null}
                    {maySend && c.campaign_id
                      ? confirm("Remove agreement", `Remove agreement of ${c.recipient} to ${c.campaign_id}`, "Nothing more is sent to them on this campaign.", "Yes, remove it", () => {
                          const campaign_id = c.campaign_id as string;
                          change(at, "Removing the agreement", null, async () => (await api.removeOptIn({ campaign_id, recipient: c.recipient }), `The agreement of ${c.recipient} is removed.`), place);
                        })
                      : null}
                    <Answer answer={answer} at={at} />
                  </li>
                );
              })}
            </ul>
            {maySend ? (
              <>
                {data.campaigns.length === 0 ? first("Add a campaign") : null}
                {data.campaigns.length > 0 ? (
                  <form ref={draft("agreement")}
                    className="signing-form"
                    aria-label="Record an agreement"
                    onSubmit={submit("optin", "Recording the agreement", async (form) => {
                      const campaign_id = read(form, "campaign");
                      const zone = read(form, "zone");
                      const answer = await api.recordOptIn({ campaign_id, recipient: read(form, "recipient"), ...(zone ? { time_zone: zone } : {}) });
                      const said = `${answer.recipient} is recorded on ${campaign_id}.`;
                      return answer.stopped ? `${said} They asked to stop before, so nothing is sent until they text START to your number. A stop your team recorded is undone under Who agreed.` : said;
                    })}
                    noValidate
                  >
                    <label className="field">
                      Campaign
                      <KeptSelect name="campaign" choices={data.campaigns.map((c) => ({ value: c.campaign_id, label: c.campaign_id }))} />
                    </label>
                    <label className="field">
                      Their number
                      <input type="tel" name="recipient" autoComplete="off" placeholder="+15551234567" />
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
                <Answer answer={answer} at="optin" />
                <form ref={draft("stop-request")}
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
                    <input type="tel" name="recipient" autoComplete="off" placeholder="+15551234567" />
                  </label>
                  <button type="submit" className="primary">
                    Record the request
                  </button>
                </form>
                <Answer answer={answer} at="stop" />
                {admin ? (
                  <details className="ask">
                    <summary>Erase a person</summary>
                    <p className="muted small">The texts to them and their replies are wiped and their agreements removed. A stop on record stays. This cannot be brought back.</p>
                    <form
                      data-forgets="an erasure is typed again on purpose"
                      className="signing-form"
                      aria-label="Erase a person"
                      onSubmit={submit("erase", "Erasing", async (form) => {
                        const answer = await api.eraseRecipient(read(form, "recipient"));
                        const texts = `${answer.texts} ${answer.texts === 1 ? "text" : "texts"}`;
                        const replies = `${answer.replies} ${answer.replies === 1 ? "reply" : "replies"}`;
                        return `${answer.recipient} is erased: ${texts} and ${replies}.`;
                      })}
                      noValidate
                    >
                      <label className="field">
                        Number to erase
                        <input type="tel" name="recipient" autoComplete="off" placeholder="+15551234567" />
                      </label>
                      <button type="submit" className="primary">
                        Yes, erase them
                      </button>
                    </form>
                  </details>
                ) : null}
                <Answer answer={answer} at="erase" />
              </>
            ) : null}
          </section>

          <section aria-labelledby="registration-heading">
            <h2 id="registration-heading">Registration</h2>
            {registered.length === 0 ? <p className="muted">Nothing is registered yet.</p> : null}
            <ul className="signing-list" aria-label="Brands">
              {withGap(registered, "registration", (r) => r.at, answer).map((r, i) => {
                if (!r) return gone;
                const place = { list: "registration", place: i };
                const { brand: b, campaign: c, number: n } = r;
                return (
                  <li key={r.at}>
                    {b ? (
                      <>
                        Brand <strong>{b.brand_id}</strong>: {b.status}
                        {status("brands", b.brand_id, b.status)}
                        {admin ? (
                          <>
                            <details className="ask">
                              <summary aria-label={`Edit brand ${b.brand_id}`}>Edit</summary>
                              <BrandForm
                                brand={b}
                                save={(form, work) => change(r.at, "Saving the brand", form, work)}
                                latest={async () => (await load())?.brands.find((one) => one.brand_id === b.brand_id)}
                              />
                            </details>
                            {confirm("Remove", `Remove brand ${b.brand_id}`, "Its campaigns have to be removed first.", "Yes, remove it", () =>
                              change(r.at, "Removing the brand", null, async () => (await api.removeRegistration("brands", b.brand_id), `Brand ${b.brand_id} is removed.`), place),
                            )}
                          </>
                        ) : null}
                      </>
                    ) : null}
                    {c ? (
                      <>
                        Campaign <strong>{c.campaign_id}</strong> ({c.use_case}): {c.status}
                        {status("campaigns", c.campaign_id, c.status)}
                        {admin ? (
                          <>
                            <details className="ask">
                              <summary aria-label={`Edit campaign ${c.campaign_id}`}>Edit</summary>
                              <CampaignForm
                                campaign={c}
                                save={(form, work) => change(r.at, "Saving the campaign", form, work)}
                                latest={async () => (await load())?.campaigns.find((one) => one.campaign_id === c.campaign_id)}
                              />
                            </details>
                            {confirm("Remove", `Remove campaign ${c.campaign_id}`, "The agreements recorded for it are removed with it. Stops stay.", "Yes, remove it", () =>
                              change(r.at, "Removing the campaign", null, async () => (await api.removeRegistration("campaigns", c.campaign_id), `Campaign ${c.campaign_id} is removed.`), place),
                            )}
                          </>
                        ) : null}
                      </>
                    ) : null}
                    {n ? (
                      <>
                        Number <strong>{n.number}</strong> sends for {n.campaign_id}
                        {admin
                          ? confirm("Unlink", `Unlink ${n.number}`, "Nothing can be sent from it until it is linked again.", "Yes, unlink it", () =>
                              change(r.at, "Unlinking the number", null, async () => (await api.unlinkNumber(n.number), `${n.number} is unlinked.`), place),
                            )
                          : null}
                      </>
                    ) : null}
                    <Answer answer={answer} at={r.at} />
                  </li>
                );
              })}
            </ul>
            {admin ? (
              <>
                <form ref={draft("brand")}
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
                      {BRAND_TYPES.map(([value, label]) => (
                        <option key={value} value={value}>
                          {label}
                        </option>
                      ))}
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
                {data.brands.length === 0 ? <p className="muted">Add a brand first, then a campaign.</p> : null}
                {data.brands.length > 0 ? (
                  <form ref={draft("campaign")}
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
                      <KeptSelect name="brand" choices={data.brands.map((b) => ({ value: b.brand_id, label: b.brand_id }))} />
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
                      <textarea className="grows" name="stop" rows={2} maxLength={320} />
                    </label>
                    <label className="field">
                      Answer to HELP
                      <textarea className="grows" name="help" rows={2} maxLength={320} />
                    </label>
                    <button type="submit" className="primary">
                      Add campaign
                    </button>
                  </form>
                ) : null}
                <Answer answer={answer} at="campaign" />
                {data.campaigns.length === 0 ? <p className="muted">Add a campaign first, then link its number.</p> : null}
                {data.campaigns.length > 0 ? (
                  <form ref={draft("number-link")}
                    className="signing-form"
                    aria-label="Link a number"
                    onSubmit={submit("number", "Linking the number", async (form) => {
                      const campaign_id = read(form, "campaign");
                      const linked = await api.linkNumber({ campaign_id, number: read(form, "number") });
                      return `${linked.number} is linked to ${campaign_id}.`;
                    })}
                    noValidate
                  >
                    <label className="field">
                      Sending number
                      <input type="tel" name="number" autoComplete="off" placeholder="+15551234567" />
                    </label>
                    <label className="field">
                      For campaign
                      <KeptSelect name="campaign" choices={data.campaigns.map((c) => ({ value: c.campaign_id, label: c.campaign_id }))} />
                    </label>
                    <button type="submit" className="primary">
                      Link number
                    </button>
                  </form>
                ) : null}
                <Answer answer={answer} at="number" />
              </>
            ) : null}
          </section>
        </>
      ) : null}
    </>
  );
}
