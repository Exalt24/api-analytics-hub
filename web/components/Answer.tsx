"use client";

/** What became of a press, said beside the form or button it came from. `at` names the place; only that place shows it. */
import { Waiting } from "@/components/Waiting";

export type Answered = { at: string; doing?: string; error?: string; done?: string } | null;

/** The id of the error at a place, which a marked box points to. */
export const answerId = (at: string) => `answer-${at.replace(/[^A-Za-z0-9_-]/g, "_")}`;

export function Answer({ answer, at }: { answer: Answered; at: string }) {
  if (!answer || answer.at !== at) return null;
  if (answer.doing) return <Waiting what={answer.doing} />;
  if (answer.error) {
    return (
      <div className="error" role="alert" id={answerId(at)}>
        {answer.error}
      </div>
    );
  }
  // when the form that was pressed is gone after it worked, the focus keeper brings the keyboard here
  return (
    <p className="ok-note" data-focus-target>
      {answer.done}
    </p>
  );
}
