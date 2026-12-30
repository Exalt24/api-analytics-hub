"use client";

import { accountAction } from "@/app/account-actions";
import { exportCsvAction, exportPdfAction, exportXlsxAction } from "@/app/reports/actions";
import { KeyGate } from "@/components/KeyGate";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { PresetsPanel } from "@/components/PresetsPanel";
import { ReportForm } from "@/components/ReportForm";
import { ReportsProvider, useReports, type ExportActions } from "@/components/ReportsProvider";
import { mayWrite, useAccount, type Account } from "@/lib/account";

const ACTIONS: ExportActions = { csv: exportCsvAction, xlsx: exportXlsxAction, pdf: exportPdfAction };

const checkKey = (apiKey: string): Promise<Account> => accountAction({ apiKey });

/** The key bar writes the key into the Reports context; the form reads it from there at submit. What the server said of the key is shared with the presets. */
function ReportsBody() {
  const { state, setTenantKey } = useReports();
  const account = useAccount(state.tenantKey, checkKey, state.lastExport);
  return (
    <>
      <KeyGate onSet={setTenantKey} next="Pick a month and a format, then press Export report." account={account} />
      <ReportForm />
      <PresetsPanel account={account} />
      <MonthlyEmail apiKey={state.tenantKey} writer={mayWrite(account)} />
    </>
  );
}

/** The key bar, the export form and the saved presets, sharing one ReportsProvider. */
export function ReportsPanel() {
  return (
    <ReportsProvider actions={ACTIONS}>
      <ReportsBody />
    </ReportsProvider>
  );
}
