"use client";

import { useEffect, useState, type FormEvent } from "react";
import { announce } from "@/lib/announce";
import { api, errorText, unanswered, type MailScheduleState } from "@/lib/api";
import { monthName } from "@/lib/report/format";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const DAYS = Array.from({ length: 28 }, (_, i) => i + 1);

/** The account's monthly report email: who gets last month's deck, and from which day. The server's daily job sends it. */
export function MonthlyEmail({ apiKey, writer }: { apiKey: string | null; writer: boolean }) {
  // held with the key it was read for, so that one account's address is never shown to another
  const [read, setRead] = useState(null as { key: string; state: MailScheduleState } | null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const [busy, setBusy] = useState(false);
  // the key whose read failed, and how often it was asked again
  const [unread, setUnread] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    setError("");
    setSaved("");
    setUnread("");
    if (!apiKey) return;
    let current = true;
    api
      .mailSchedule()
      .then((state) => {
        if (current) setRead({ key: apiKey, state });
      })
      .catch((err: unknown) => {
        // a server without this address has nothing to offer here, and the rest of the page says when the key is wrong
        if (current && unanswered(err)) setUnread(apiKey);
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
          <button type="button" className="linkish" aria-label="Try again to load the monthly email" onClick={() => setAttempt((n) => n + 1)}>
            Try again
          </button>
        </p>
      </section>
    );
  if (!apiKey || !state?.available) return null;
  const { schedule, mail_set: mailSet, last_sent: lastSent } = state;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !apiKey) return;
    const data = new FormData(event.currentTarget);
    const email = String(data.get("email") ?? "").trim();
    if (!/^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/.test(email)) return setError("Type one email address.");
    setBusy(true);
    setError("");
    setSaved("");
    try {
      const next = await api.saveMailSchedule({ email, day_of_month: Number(data.get("day")), enabled: data.get("enabled") === "on" });
      setRead({ key: apiKey, state: { ...(read as { state: MailScheduleState }).state, schedule: next } });
      const said = next.enabled ? `Saved. Each month's report goes to ${next.email}.` : "Saved. The monthly email is off.";
      setSaved(said);
      announce(said);
    } catch (err) {
      setError(errorText(err, UNREACHED));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="email-heading">
      <h2 id="email-heading">Monthly email</h2>
      <p className="muted small">Last month&apos;s report as a slide deck, sent once a month.</p>
      {!mailSet ? <p className="muted small">This server cannot send mail yet.</p> : null}
      {writer ? (
        <form className="signing-form" onSubmit={(e) => void save(e)} noValidate>
          <label className="field">
            Send to
            <input type="email" name="email" autoComplete="off" maxLength={254} defaultValue={schedule?.email ?? ""} />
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
          <button type="submit" className="primary" aria-disabled={busy || undefined}>
            Save email
          </button>
        </form>
      ) : (
        <p className="muted">{schedule?.enabled ? `Sent to ${schedule.email}.` : "Switched off."}</p>
      )}
      {lastSent ? <p className="muted small">Last sent: {monthName(lastSent)}.</p> : null}
      {error ? (
        <p className="bad small" role="alert">
          {error}
        </p>
      ) : null}
      {saved ? <p className="ok-note">{saved}</p> : null}
    </section>
  );
}
