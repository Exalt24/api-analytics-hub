"use client";

import { type FormEvent, useState } from "react";
import { api, ApiError, type Tool } from "@/lib/api";
import { boxNote, emptier } from "@/lib/boxes";
import { changed, useChangedElsewhere } from "@/lib/changed";
import { cleanKey } from "@/lib/clean-key";
import { Said, useChange, useLoaded } from "./shared";
import { draft } from "@/lib/drafts";

const BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

/** The tools the hub acts through, drawn from what the server says each one asks for. */
export function ToolsSection() {
  const { data, error, reload } = useLoaded(api.tools);
  useChangedElsewhere("tools", reload);
  // what is typed in the box a tool's link is made from, by tool
  const [typed, setTyped] = useState<Record<string, string>>({});
  // a connected or removed tool changes what the other sections can do: they read again, and what is typed in them stays
  const change = useChange(async () => {
    await reload();
    changed("connected");
  });

  function connect(event: FormEvent<HTMLFormElement>, tool: Tool) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    const values: Record<string, string> = {};
    const missing: string[] = [];
    const unfilled: string[] = [];
    for (const f of tool.fields) {
      const raw = String(filled.get(f.key) ?? "");
      const value = f.secret ? cleanKey(raw) : raw.trim();
      if (value) values[f.key] = value;
      // connected again, a plain box left empty stays as the server holds it
      else if (!f.optional && (f.secret || !tool.connected)) {
        missing.push(f.label);
        unfilled.push(f.key);
      }
    }
    void change.run(`Checking with ${tool.label}`, async () => {
      const empty = emptier(form);
      if (missing.length) throw new ApiError(422, `Give ${missing.join(", ")}.`, unfilled);
      const answer = await api.connectTool(tool.tool, values);
      empty();
      setTyped((held) => ({ ...held, [tool.tool]: "" }));
      return `${tool.label} is connected (${answer.account}).`;
    });
  }

  return (
    <section data-focus-home aria-labelledby="tools-heading">
      <h2 id="tools-heading" tabIndex={-1}>Connected tools</h2>
      <ul className="signing-list">
        {data?.tools.map((tool) => (
          <li key={tool.tool}>
            <strong>{tool.label}</strong> ({tool.connected ? tool.connected.account : "not connected"})
            <div className="muted small">It {tool.does}.</div>
            {tool.connected?.problem ? <div className="bad small">{tool.connected.problem}</div> : null}
            {tool.connected?.notice ? <p className="notice small">{tool.connected.notice}</p> : null}
            {tool.connected?.hook_path ? (
              <div className="muted small">
                Webhook address: <code>{BASE + tool.connected.hook_path}</code>
              </div>
            ) : null}
            <details className="ask">
              <summary aria-label={`${tool.connected ? "Replace credentials of" : "Connect"} ${tool.label}`}>{tool.connected ? "Replace credentials" : "Connect"}</summary>
              {tool.steps?.length ? (
                <ol className="small">
                  {tool.steps.map((step) => (
                    <li key={step}>{step}</li>
                  ))}
                </ol>
              ) : null}
              <form ref={draft(`tool-${tool.tool}`)} className="signing-form" aria-label={tool.label} onSubmit={(e) => connect(e, tool)} noValidate>
                {tool.fields.map((f) => (
                  <div className="field-box" key={f.key}>
                    <label className="field">
                      {f.label}
                      {boxNote(f, Boolean(tool.connected))}
                      <input
                        type={f.secret ? "password" : "text"}
                        name={f.key}
                        autoComplete="off"
                        maxLength={4000}
                        aria-describedby={f.hint ? `hint-${tool.tool}-${f.key}` : undefined}
                        onChange={tool.link?.field === f.key ? (e) => setTyped((held) => ({ ...held, [tool.tool]: e.target.value.trim() })) : undefined}
                      />
                    </label>
                    {f.hint ? (
            <p className="muted small" id={`hint-${tool.tool}-${f.key}`}>
              {f.hint}
            </p>
          ) : null}
                    {tool.link?.field === f.key ? (
                      <p className="small">
                        {typed[tool.tool] ? (
                          <a href={tool.link.url.replace("{value}", encodeURIComponent(typed[tool.tool]))} rel="noreferrer" target="_blank">
                            {tool.link.text}
                          </a>
                        ) : (
                          <span className="muted">
                            {tool.link.text}: the link appears once {f.label} is typed.
                          </span>
                        )}
                      </p>
                    ) : null}
                  </div>
                ))}
                <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
                  Save
                </button>
              </form>
            </details>
            {tool.connected ? (
              <details className="ask">
                <summary aria-label={`Disconnect ${tool.label}`}>Disconnect</summary>
                <p>
                  Its credentials are removed. What it already did is kept.
                  {tool.tool === "meta_page" ? " Comments still waiting for an answer leave the queue, and come back if the same Page is connected again." : ""}
                </p>
                <button
                  type="button"
                  className="linkish"
                  aria-label={`Yes, disconnect it: ${tool.label}`}
                  onClick={() => void change.run("Disconnecting", async () => (await api.disconnectTool(tool.tool), `${tool.label} is disconnected.`))}
                >
                  Yes, disconnect it
                </button>
              </details>
            ) : null}
          </li>
        ))}
      </ul>
      <Said change={change} loadError={error} />
    </section>
  );
}
