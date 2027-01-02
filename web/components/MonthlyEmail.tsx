"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Waiting } from "@/components/Waiting";
import { MISSED } from "@/components/Answer";
import { useOnePress } from "@/components/OnePress";
import { written } from "@/lib/press";
import { announce } from "@/lib/announce";
import { focusOn, held, uncover } from "@/lib/focus";
import { ApiError, api, errorText, unanswered, type MailScheduleState } from "@/lib/api";
import { lastMonths } from "@/lib/history";
import { monthName } from "@/lib/report/format";
import { saveBlob } from "@/lib/report/download";
import { dropDraft, editDraft, redraft } from "@/lib/drafts";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const DAYS = Array.from({ length: 28 }, (_, i) => i + 1);

/** When the next report goes out, from the day chosen and the last month that was sent. */
export function nextSend(day: number, lastSent: string | null, now: Date): string {
  const month = (at: Date) => `${at.getFullYear()}-${String(at.getMonth() + 1).padStart(2, "0")}`;
  const sent = lastSent === month(new Date(now.getFullYear(), now.getMonth() - 1, 1));
  if (!sent && now.getDate() >= day) return "Last month's report goes at the server's next daily run.";
  const when = new Date(now.getFullYear(), now.getMonth() + (sent ? 1 : 0), day);
  const covers = new Date(when.getFullYear(), when.getMonth() - 1, 1);
  return `Next: ${when.getDate()} ${monthName(month(when))}, with the report for ${monthName(month(covers))}.`;
}

/** The account's monthly report email: who gets last month's deck, and from which day. The server's daily job sends it. */
export function MonthlyEmail({ apiKey, writer, downloads = true }: { apiKey: string | null; writer: boolean; downloads?: boolean }) {
  // held with the key it was read for, so that one account's address is never shown to another
  const [read, setRead] = useState(null as { key: string; state: MailScheduleState } | null);
  const [error, setError] = useState("");
  // true while the sentence shown is about the address typed, so the box carries it
  const [badAddress, setBadAddress] = useState(false);
  // counts the refusals, so that the same sentence said again is a new line and is read out again
  const [refusals, setRefusals] = useState(0);
  const [saved, setSaved] = useState("");
  const [missed, setMissed] = useState(false);
  const [other, setOther] = useState(null as { month: string; stores: ({ connection_id: string; name: string } | null)[] } | null);
  const picked = useRef("");
  const fetching = useRef("");
  // what is being done, in the words said while it is waited for
  const [atForm, setAtForm] = useState(false);
  const [busy, setBusy] = useState("");
  const one = useOnePress(busy !== "");
  const keyNow = useRef(apiKey);
  keyNow.current = apiKey;
  // the key whose read failed, and how often it was asked again
  const [unread, setUnread] = useState("");
  const [asking, setAsking] = useState(false);
  const [attempt, setAttempt] = useState(0);
  // counts the settings read again after a refusal: the boxes are drawn anew with what is stored
  const [reread, setReread] = useState(0);

  useEffect(() => {
    setError("");
    setBadAddress(false);
    setSaved("");
    // a deck or a test still on its way is the account that asked for it, not this one
    setBusy("");
    setMissed(false);
    fetching.current = "";
    picked.current = "";
    // kept while the same key is asked again, so the line and its Try again stay until the answer
    setUnread((was) => (was === apiKey ? was : ""));
    setOther(null);
    if (!apiKey) return;
    let current = true;
    api
      .mailSchedule()
      .then((state) => {
        if (!current) return;
        setRead({ key: apiKey, state });
        setUnread("");
        setAsking(false);
      })
      .catch((err: unknown) => {
        if (!current) return;
        setAsking(false);
        // a server without this address has nothing to offer here, and the rest of the page says when the key is wrong
        if (!unanswered(err)) return setUnread("");
        setUnread(apiKey);
        // the line is drawn with its words in it, and stays the same when asked again: both are said
        announce("The monthly email could not be loaded.");
      });
    return () => {
      current = false;
    };
  }, [apiKey, attempt]);

  const state = apiKey && read?.key === apiKey ? read.state : null;
  if (apiKey && unread === apiKey && !state)
    return (
      <section aria-labelledby="email-heading">
        <h2 id="email-heading">Monthly email</h2>
        <p className="bad small">
          The monthly email could not be loaded.{" "}
          <button type="button" className="linkish" aria-label="Try again to load the monthly email" onClick={() => (setAsking(true), setAttempt((n) => n + 1))}>
            Try again
          </button>
        </p>
        {asking ? <Waiting what="Loading" /> : null}
      </section>
    );
  if (!apiKey || !state?.available) return null;
  const { schedule, mail_set: mailSet, last_sent: lastSent, stores = 0, problem, stale_month: stale } = state;

  // the month the next or the last report is about, as the server counts it
  const today = new Date();
  const before = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth() - 1, 1));
  const reported = `${before.getUTCFullYear()}-${String(before.getUTCMonth() + 1).padStart(2, "0")}`;

  // several stores have a deck each, so their sales are never added together
  const several = (state.decks?.length ?? 0) > 1 ? state.decks! : [null];
  // the month of a corrected deck had its own stores, which need not be this month's
  const then = (state.stale_decks?.length ?? 0) > 1 ? state.stale_decks! : [null];
  // any of the last twelve months can be asked for again, not only the one just ended
  const offered = lastMonths(today).filter((m) => m <= reported);
  const months = other ? [other.month] : stale && stale !== reported ? [reported, stale] : [reported];
  const storesOf = (month: string) => (other?.month === month ? other.stores : month === stale ? then : several);

  function pick(month: string) {
    picked.current = month;
    setSaved("");
    setError("");
    setAtForm(false);
    if (month === reported) return setOther(null);
    setOther({ month, stores: [null] });
    // the month's own stores; if they cannot be read, the server still answers for a month with one
    void Promise.resolve()
      .then(() => api.deckStores(month))
      .then(({ decks }) => picked.current === month && decks.length > 1 && setOther({ month, stores: decks }))
      .catch(() => {});
  }

  async function deck(store: { connection_id: string; name: string } | null, month: string) {
    const wanted = `${month} ${store?.connection_id ?? ""}`;
    if (busy) {
      // the same button twice is one press; another store's is answered, so that nobody leaves with one deck for two
      if (fetching.current !== wanted) {
        setMissed(true);
        announce(MISSED);
      }
      return;
    }
    fetching.current = wanted;
    const mine = apiKey;
    setAtForm(false);
    setMissed(false);
    setBusy(`Getting the ${store ? `${store.name} ` : ""}deck`);
    setError("");
    setSaved("");
    try {
      const file = month === stale ? await api.downloadDeck(month, store?.connection_id, true) : await api.downloadDeck(month, store?.connection_id);
      // the file has no account's name on it, so one asked for before a switch is not saved after it
      if (keyNow.current !== mine) return;
      const part = store ? `_${store.name.replace(/[^A-Za-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "store"}` : "";
      saveBlob(file, `monthly_report_${month}${part}.pptx`);
      const words = `The ${store ? `${store.name} ` : ""}deck for ${monthName(month)} is downloaded.`;
      setSaved(words);
      announce(words);
    } catch (err) {
      if (keyNow.current === mine) setError(errorText(err, UNREACHED));
    } finally {
      if (keyNow.current === mine) setBusy("");
    }
  }

  async function test() {
    if (one.turnedAway("test")) return;
    const mine = apiKey;
    setAtForm(true);
    setBusy("Sending the test");
    setError("");
    setSaved("");
    try {
      const { sent_to } = await api.testMail();
      if (keyNow.current !== mine) return;
      const said = `A test message is on its way to ${sent_to}.`;
      setSaved(said);
      announce(said);
    } catch (err) {
      if (keyNow.current === mine) setError(errorText(err, UNREACHED));
    } finally {
      if (keyNow.current === mine) setBusy("");
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!apiKey || one.turnedAway(`save ${written(event.currentTarget)}`)) return;
    setAtForm(true);
    // what came of the last press is not left beside what comes of this one
    setSaved("");
    const data = new FormData(event.currentTarget);
    const email = String(data.get("email") ?? "").trim();
    if (!/^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/.test(email)) {
      setBadAddress(true);
      setRefusals((n) => n + 1);
      focusOn(event.currentTarget.elements.namedItem("email") as HTMLInputElement);
      return setError("Type one email address.");
    }
    const form = event.currentTarget;
    dropDraft(form);
    setBadAddress(false);
    setBusy("Saving");
    setError("");
    setSaved("");
    try {
      const next = await api.saveMailSchedule({ email, day_of_month: Number(data.get("day")), enabled: data.get("enabled") === "on", seen: schedule });
      if (keyNow.current !== apiKey) return;
      setRead({ key: apiKey, state: { ...(read as { state: MailScheduleState }).state, schedule: next } });
      const said = !next.enabled ? "Saved. The monthly email is off." : mailSet ? `Saved. Each month's report goes to ${next.email}.` : `Saved. This server cannot send mail yet, so nothing goes to ${next.email}.`;
      setSaved(said);
      announce(said);
    } catch (err) {
      if (keyNow.current === apiKey) setError(errorText(err, UNREACHED));
      if (!(err instanceof ApiError && err.status === 409)) redraft(form);
      // refused because another tab saved first: what is stored now is read and shown, under the sentence that says why
      if (err instanceof ApiError && err.status === 409) {
        const now = await api.mailSchedule().catch(() => null);
        if (now && keyNow.current === apiKey) {
          setRead({ key: apiKey, state: now });
          setReread((n) => n + 1);
        }
      }
    } finally {
      if (keyNow.current === apiKey) setBusy("");
    }
  }

  // what came of a press is said under what was pressed: the form and its test above, the deck below
  const answers = (
    <>
      {error ? (
        <p key={`refused-${refusals}`} className="bad small" role="alert" id="email-refused" ref={uncover}>
          {error}
        </p>
      ) : null}
      {saved ? <p className="ok-note" ref={uncover}>{saved}</p> : null}
    </>
  );

  return (
    <section aria-labelledby="email-heading">
      <h2 id="email-heading">Monthly email</h2>
      <p className="muted small">
        Last month&apos;s report as a slide deck, sent once a month.{stores > 1 ? ` The message holds one deck for each of the ${stores} stores.` : ""}
      </p>
      {!mailSet ? <p className="muted small">This server cannot send mail yet.</p> : null}
      {state.stores === 0 ? <p className="bad small">The deck is made from a store&apos;s sales and none is connected, so a month with no saved sales is not sent until one is. A selling platform is Shopify, Lazada, Shopee or TikTok Shop: payment figures alone make no deck.</p> : null}
      {writer ? (
        <form key={reread} ref={editDraft("monthly-email")} className="signing-form" onSubmit={(e) => void held(() => save(e))} noValidate>
          <label className="field">
            Send to
            <input type="email" name="email" autoComplete="off" maxLength={254} defaultValue={schedule?.email ?? ""} {...(badAddress ? { "aria-invalid": true, "aria-describedby": "email-refused" } : {})} />
          </label>
          <label className="field">
            Day of the month
            <select name="day" defaultValue={schedule?.day_of_month ?? 1}>
              {DAYS.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>
          </label>
          <label className="check">
            <input type="checkbox" name="enabled" defaultChecked={schedule?.enabled ?? true} /> Send it
          </label>
          <button type="submit" className="primary" aria-disabled={busy !== "" || undefined}>
            Save email
          </button>
        </form>
      ) : (
        <p className="muted">{!schedule?.enabled ? "Switched off." : mailSet ? `Sent to ${schedule.email}.` : `Set to go to ${schedule.email}.`}</p>
      )}
      {writer && mailSet && schedule ? (
        <p>
          <button type="button" className="linkish" onClick={() => void test()}>
            Send a test to {schedule.email}
          </button>
        </p>
      ) : null}
      {atForm ? answers : null}
      {schedule?.enabled && mailSet && (state.stores !== 0 || state.decks?.length) ? <p className="muted small">{nextSend(schedule.day_of_month, lastSent, new Date())}</p> : null}
      {writer ? (
        <label className="field">
          Month of the deck
          <select value={other?.month ?? reported} onChange={(e) => pick(e.target.value)}>
            {offered.map((m) => (
              <option key={m} value={m}>
                {monthName(m)}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {downloads && (writer || lastSent)
        ? months.flatMap((month) =>
          storesOf(month).map((store) => {
            const which = `${month === stale ? "corrected " : ""}${monthName(month)}`;
            return (
              <p key={`${month} ${store?.connection_id ?? ""}`}>
                <button type="button" className="linkish" onClick={() => void deck(store, month)}>
                  {store ? `Download the ${which} deck for ${store.name}` : `Download the ${month === stale ? "corrected " : ""}deck for ${monthName(month)}`}
                </button>
              </p>
            );
          }),
        )
        : null}
      {busy ? <Waiting what={busy} /> : null}
      {/* these are the last lines of the section, which can be below the window the button was pressed in */}
      {missed ? <p className="bad small" ref={uncover}>{MISSED}</p> : one.note}
      {lastSent ? <p className="muted small">Last sent: {monthName(lastSent)}.</p> : null}
      {problem ? <p className="bad small">{problem}</p> : null}
      {atForm ? null : answers}
    </section>
  );
}
