"use client";

/** What became of a press, said beside the form or button it came from. `at` names the place; only that place shows it. */
import { Waiting } from "@/components/Waiting";

/** `missed`: the place of a press made while another was on its way. `list` and `place`: where in a list the pressed row stood. */
export type Answered = { at: string; doing?: string; error?: string; done?: string; missed?: string; list?: string; place?: number } | null;

export const MISSED = "That press was not taken, because the one before it was still on its way. Press again.";

/** The id of the error at a place, which a marked box points to. */
export const answerId = (at: string) => `answer-${at.replace(/[^A-Za-z0-9_-]/g, "_")}`;

/** The rows to draw, with an empty place where the answered row stood once it has left the list, so that the answer and the keyboard stay there. */
export function withGap<T>(rows: T[], list: string, at: (row: T) => string, answer: Answered): (T | undefined)[] {
  if (answer?.list !== list || answer.place === undefined || rows.some((row) => at(row) === answer.at)) return rows;
  return [...rows.slice(0, answer.place), undefined, ...rows.slice(answer.place)];
}

export function Answer({ answer, at }: { answer: Answered; at: string }) {
  if (!answer) return;
  const here = answer.at === at;
  return (
    <>
      {here && answer.doing ? <Waiting what={answer.doing} /> : undefined}
      {here && answer.error ? (
        // when the row that was pressed has gone, the keyboard comes here and not to the row beside it
        <div className="error" role="alert" id={answerId(at)} data-focus-target>
          {answer.error}
        </div>
      ) : undefined}
      {here && answer.done ? (
        // when the form that was pressed is gone after it worked, the focus keeper brings the keyboard here
        <p className="ok-note" data-focus-target>
          {answer.done}
        </p>
      ) : undefined}
      {answer.missed === at ? <p className="bad small">{MISSED}</p> : undefined}
    </>
  );
}
