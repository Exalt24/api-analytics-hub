"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { KeyGate } from "@/components/KeyGate";
import { mayDownload, useAccount, type Account } from "@/lib/account";
import { ApiError, api } from "@/lib/api";
import { AdsSection } from "./AdsSection";
import { CommentsSection } from "./CommentsSection";
import { DisputesSection } from "./DisputesSection";
import { FirstReads } from "./shared";
import { ReceiptsSection } from "./ReceiptsSection";
import { ShipmentsSection } from "./ShipmentsSection";
import { ToolsSection } from "./ToolsSection";

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug, downloads: me.downloads };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

/** The flows that act: what each one has done, and the presses that run it. Buttons the key's role would be refused are not offered. */
export function OperationsPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const account = useAccount(apiKey, checkKey);
  // a connected or removed tool changes what the other sections can do
  const [toolsChanged, setToolsChanged] = useState(0);
  const keyChanged = useCallback((key: string | null) => setApiKey(key), []);
  // the section named in the address has been gone to; a change of key does not go there again
  const arrived = useRef(false);

  useEffect(() => setApiKey(window.localStorage.getItem("apiKey")), []);

  const role = account.state === "ok" ? account.role : null;
  const unchecked = account.state === "unchecked";
  const canRun = unchecked || role === "operator" || role === "admin";
  const admin = unchecked || role === "admin";
  const seen = apiKey && account.state !== "refused" && account.state !== "checking";

  return (
    <>
      <KeyGate onSet={keyChanged} next="Connect a tool, then use its section." account={account} readOnly="A viewer key can read these pages. Running anything needs an operator or admin key." />
      {seen ? (
        <FirstReads key={apiKey} arrived={arrived}>
          <nav aria-label="Sections of this page" className="jumps">
            {admin ? <a href="#tools-heading">Connected tools</a> : null}
            <a href="#shipments-heading">Shipments</a>
            <a href="#disputes-heading">Payment disputes</a>
            <a href="#receipts-heading">Receipts</a>
            <a href="#ads-heading">Ad plan</a>
            <a href="#comments-heading">Page comments</a>
          </nav>
          {admin ? <ToolsSection onChanged={() => setToolsChanged((n) => n + 1)} /> : null}
          <div key={toolsChanged}>
            <ShipmentsSection canRun={canRun} />
            <DisputesSection canRun={canRun} />
            <ReceiptsSection canRun={canRun} files={mayDownload(account)} />
            <AdsSection canRun={canRun} canWrite={admin} />
            <CommentsSection canRun={canRun} canSetUp={admin} />
          </div>
        </FirstReads>
      ) : null}
    </>
  );
}
