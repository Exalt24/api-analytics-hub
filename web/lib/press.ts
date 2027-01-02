/** One press at a time on a page, and what became of it (components/Answer.tsx shows it). */
import { useRef, useState } from "react";
import { answerId, MISSED, type Answered } from "@/components/Answer";
import { announce } from "@/lib/announce";
import { ApiError, errorText, unanswered } from "@/lib/api";
import { clearMarks } from "@/lib/boxes";
import { holdPlace } from "@/lib/focus";
import { dropDraft, redraft, settle as settleDraft } from "@/lib/drafts";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

/** What a form holds, as one string: two presses that send the same thing are one press. */
export const written = (form: HTMLFormElement | null) => (form ? JSON.stringify([...new FormData(form)]) : "");

/** Where the row a press was made on stands in its list, for an answer that stays there when the row goes (`withGap`). */
export type Place = { list: string; place: number };

/** `whose` names the account the presses are made on. A press whose account has since been switched away from is dropped: nothing it says belongs here. */
export function usePress(after: () => Promise<unknown>, whose?: string | null) {
  const [answer, setAnswer] = useState(null as Answered);
  const now = useRef(whose);
  now.current = whose;
  const running = useRef(null as { at: string; what: string; form: HTMLFormElement | null; sent: string; whose: string | null | undefined } | null);

  /** `refused` marks the box a refusal is about; what it returns is said in place of the usual words. */
  async function press(at: string, form: HTMLFormElement | null, what: string, work: () => Promise<string>, refused?: (err: unknown) => string | void, place?: Place) {
    const mine = now.current;
    const before = running.current?.whose === mine ? running.current : null;
    if (before) {
      // the same press twice is one press; anything else is answered, so that nobody takes it for done
      if (before.at !== at || before.what !== what || before.form !== form || before.sent !== written(form)) {
        setAnswer((shown) => shown && { ...shown, missed: at });
        announce(MISSED);
      }
      return;
    }
    const entry = { at, what, form, sent: written(form), whose: mine };
    running.current = entry;
    const settle = holdPlace();
    let read = false;
    if (form) clearMarks(form);
    dropDraft(form);
    if (answer) clearMarks(document.body, answerId(answer.at));
    setAnswer({ at, doing: what, ...place });
    try {
      const said = await work();
      if (now.current !== mine) return;
      // emptied by now where it went; a page moved on from keeps nothing
      if (form?.isConnected) settleDraft(form);
      setAnswer((shown) => ({ at, done: said, missed: shown?.missed, ...place }));
      announce(said);
    } catch (err) {
      if (now.current !== mine) return;
      redraft(form);
      const own = refused?.(err);
      const error = own || (unanswered(err) ? "No answer came back. Look at the lists on this page before trying again." : errorText(err, UNREACHED));
      // changed or gone elsewhere: the lists are read first, so the words are written once, where the row then is, and not again as it moves
      if (err instanceof ApiError && (err.status === 409 || err.status === 404)) {
        await after();
        read = true;
        if (now.current !== mine) return;
      }
      setAnswer((shown) => ({ at, error, missed: shown?.missed, ...place }));
    } finally {
      if (now.current === mine) {
        if (!read) await after();
        settle();
      }
      // a newer press may hold the lock by now
      if (running.current === entry) running.current = null;
    }
  }

  return { answer, setAnswer, press };
}
