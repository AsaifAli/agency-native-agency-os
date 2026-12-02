"use client";

import { useEffect, useRef, useState } from "react";
import Page from "@/components/page";
import Notice from "@/components/notice";
import Stat from "@/components/stat";
import { api, orgId, type Workspace } from "@/lib/api";

type ProviderSpendPolicy = {
  provider: "claude_managed_agents";
  currency: "USD";
  period_kind: "calendar_month";
  enabled: boolean;
  limit_minor: number | null;
  dispatch_enabled: boolean;
  version: number;
};

type ProviderSpendSummary = ProviderSpendPolicy & {
  period_start: string;
  period_end: string;
  reserved_minor: number;
  settled_minor: number;
  unknown_minor: number;
  committed_minor: number;
  remaining_minor: number | null;
};

type SpendAuditEvent = {
  id: string;
  event_type: string;
  resource_type: string;
  resource_id: string;
  actor_user_id: string | null;
  payload: { before?: Record<string, unknown>; after?: Record<string, unknown> };
  created_at: string;
};

const base = () => `/v1/orgs/${orgId()}`;
const money = (minor: number | null | undefined) =>
  minor === null || minor === undefined
    ? "No cap"
    : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(minor / 100);

export default function Budgets() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspace, setWorkspace] = useState("");
  const [policy, setPolicy] = useState<ProviderSpendPolicy | null>(null);
  const [summary, setSummary] = useState<ProviderSpendSummary | null>(null);
  const [history, setHistory] = useState<SpendAuditEvent[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [limitUsd, setLimitUsd] = useState("");
  const [dispatchEnabled, setDispatchEnabled] = useState(true);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [policyError, setPolicyError] = useState("");
  const [summaryError, setSummaryError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const loadGeneration = useRef(0);

  async function loadWorkspace(workspaceId: string) {
    if (!workspaceId) return;
    const generation = ++loadGeneration.current;
    setLoading(true);
    setError("");
    setPolicyError("");
    setSummaryError("");
    setHistoryError("");

    const [policyResult, summaryResult, historyResult] = await Promise.allSettled([
      api<ProviderSpendPolicy>(`${base()}/workspaces/${encodeURIComponent(workspaceId)}/provider-spend/policy`),
      api<ProviderSpendSummary>(`${base()}/workspaces/${encodeURIComponent(workspaceId)}/provider-spend/summary`),
      api<SpendAuditEvent[]>(`${base()}/audit?workspace_id=${encodeURIComponent(workspaceId)}&limit=200`),
    ]);
    if (generation !== loadGeneration.current) return;

    if (policyResult.status === "fulfilled") {
      setPolicy(policyResult.value);
      setEnabled(policyResult.value.enabled);
      setLimitUsd(policyResult.value.limit_minor === null ? "" : (policyResult.value.limit_minor / 100).toFixed(2));
      setDispatchEnabled(policyResult.value.dispatch_enabled);
    } else {
      setPolicy(null);
      setPolicyError((policyResult.reason as Error).message);
    }

    if (summaryResult.status === "fulfilled") setSummary(summaryResult.value);
    else { setSummary(null); setSummaryError((summaryResult.reason as Error).message); }

    if (historyResult.status === "fulfilled") {
      setHistory(historyResult.value.filter((event) => event.event_type === "provider_spend.policy_updated"));
    } else { setHistory([]); setHistoryError((historyResult.reason as Error).message); }
    setLoading(false);
  }

  useEffect(() => {
    if (!orgId()) { setError("Set NEXT_PUBLIC_ORG_ID in frontend/.env.local first."); return; }
    api<Workspace[]>(`${base()}/workspaces`)
      .then((rows) => { setWorkspaces(rows); setWorkspace(rows[0]?.id ?? ""); })
      .catch((reason) => setError((reason as Error).message));
  }, []);

  useEffect(() => {
    if (workspace) void loadWorkspace(workspace);
    return () => { loadGeneration.current += 1; };
  }, [workspace]);

  async function savePolicy(nextDispatchEnabled = dispatchEnabled) {
    if (!workspace || !policy) return;
    const parsedLimit = limitUsd.trim() === "" ? null : Number(limitUsd);
    if (enabled && (!Number.isFinite(parsedLimit) || parsedLimit === null || parsedLimit <= 0)) {
      setError("Enter a positive monthly USD cap before enabling the cap.");
      return;
    }
    if (parsedLimit !== null && (!Number.isFinite(parsedLimit) || parsedLimit <= 0)) {
      setError("Monthly USD cap must be a positive amount or left blank.");
      return;
    }

    setSaving(true);
    setError("");
    setNotice("");
    try {
      const updated = await api<ProviderSpendPolicy>(
        `${base()}/workspaces/${encodeURIComponent(workspace)}/provider-spend/policy`,
        {
          method: "PATCH",
          body: JSON.stringify({
            expected_version: policy.version,
            enabled,
            limit_minor: parsedLimit === null ? null : Math.round(parsedLimit * 100),
            dispatch_enabled: nextDispatchEnabled,
          }),
        },
      );
      setNotice(`Policy saved. Version ${updated.version} is now active.`);
      await loadWorkspace(workspace);
    } catch (reason) {
      const draftEnabled = enabled;
      const draftLimitUsd = limitUsd;
      setError((reason as Error).message);
      // Refresh the policy version after any failed write without discarding
      // the founder's unsaved form values.
      await loadWorkspace(workspace);
      setEnabled(draftEnabled);
      setLimitUsd(draftLimitUsd);
    } finally {
      setSaving(false);
    }
  }

  async function toggleDispatch() {
    if (!policy) return;
    const next = !policy.dispatch_enabled;
    const message = next
      ? "Enable creation of new Claude Managed Agents sessions for this workspace?"
      : "Emergency stop: block new Claude Managed Agents session creation for this workspace? Already committed reservations and requests cannot be recalled.";
    if (!window.confirm(message)) return;

    // The stop uses the last persisted policy, not unsaved form edits.
    const parsedLimit = policy.limit_minor;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const updated = await api<ProviderSpendPolicy>(
        `${base()}/workspaces/${encodeURIComponent(workspace)}/provider-spend/policy`,
        {
          method: "PATCH",
          body: JSON.stringify({
            expected_version: policy.version,
            enabled: policy.enabled,
            limit_minor: parsedLimit,
            dispatch_enabled: next,
          }),
        },
      );
      setNotice(next ? "Claude dispatch enabled for new sessions." : "Emergency stop active. New Claude sessions are blocked.");
      setPolicy(updated);
      setDispatchEnabled(updated.dispatch_enabled);
      await loadWorkspace(workspace);
    } catch (reason) {
      const draftEnabled = enabled;
      const draftLimitUsd = limitUsd;
      setError((reason as Error).message);
      await loadWorkspace(workspace);
      setEnabled(draftEnabled);
      setLimitUsd(draftLimitUsd);
    } finally {
      setSaving(false);
    }
  }

  const usagePercent = summary?.enabled && summary.limit_minor
    ? Math.min(100, (summary.committed_minor / summary.limit_minor) * 100)
    : 0;

  return (
    <Page eyebrow="FOUNDER FINANCE" title="Provider spend controls" description="Review Claude Managed Agents monthly commitments, configure a workspace cap and stop new session dispatch.">
      <Notice>
        These controls govern new Claude Managed Agents session creation. A committed spend reservation is durable authorization for its provider-create request; an emergency stop blocks subsequent reservations but cannot recall a request already authorized. Amounts are USD cents from persisted Agency OS accounting records, not a negotiated invoice or provider billing statement.
      </Notice>

      {error && <div className="error" role="alert">{error}</div>}
      {notice && <div className="success" role="status">{notice}</div>}

      <section className="panel">
        <div className="form-grid">
          <label>Workspace
            <select className="field" value={workspace} onChange={(event) => setWorkspace(event.target.value)} disabled={!workspaces.length || saving}>
              {workspaces.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <div style={{ display: "flex", alignItems: "end", gap: 9 }}>
            <button className="button secondary" type="button" onClick={() => void loadWorkspace(workspace)} disabled={!workspace || loading || saving}>
              {loading ? "Refreshing…" : "Refresh controls"}
            </button>
          </div>
        </div>
      </section>

      <div style={{ height: 16 }} />

      {policyError ? <div className="error" role="alert">Provider spend policy unavailable: {policyError}</div> : null}
      {summaryError ? <div className="error" role="alert">Monthly summary unavailable: {summaryError}</div> : null}

      <div className="grid stats">
        <Stat label="Committed this month" value={money(summary?.committed_minor)} foot="Reserved + settled + unknown holds" icon="$" />
        <Stat label="Monthly cap" value={summary?.enabled ? money(summary.limit_minor) : "Not enabled"} foot="Founder-configured workspace limit" icon="⌁" />
        <Stat label="Remaining cap" value={summary?.enabled ? money(summary.remaining_minor) : "—"} foot="After all committed amounts" icon="↗" />
        <Stat label="Policy version" value={policy?.version ?? "—"} foot="Optimistic concurrency control" icon="#" />
      </div>

      <section className="panel">
        <div className="panel-head">
          <div className="panel-title">Monthly Claude spend</div>
          {summary && <span className="panel-note">{new Date(summary.period_start).toLocaleDateString()} – {new Date(summary.period_end).toLocaleDateString()}</span>}
        </div>
        {summary?.enabled && summary.limit_minor ? (
          <>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 12, marginBottom: 9, fontSize: 12 }}>
              <strong>{money(summary.committed_minor)} committed</strong><span className="panel-note">{money(summary.limit_minor)} cap</span>
            </div>
            <div role="progressbar" aria-label="Monthly provider spend cap usage" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(usagePercent)} style={{ height: 9, overflow: "hidden", borderRadius: 99, background: "var(--surface-soft)" }}>
              <div style={{ width: `${usagePercent}%`, height: "100%", borderRadius: 99, background: usagePercent >= 90 ? "var(--red)" : "var(--accent)" }} />
            </div>
            <div className="panel-note" style={{ marginTop: 8 }}>{usagePercent.toFixed(1)}% of the configured cap committed</div>
          </>
        ) : <div className="empty">Monthly cap is not enabled. You can still monitor reserved, settled and unknown amounts below.</div>}
        <div className="grid stats" style={{ marginTop: 16, marginBottom: 0 }}>
          <Stat label="Reserved" value={money(summary?.reserved_minor)} foot="Awaiting provider usage settlement" icon="◷" />
          <Stat label="Settled" value={money(summary?.settled_minor)} foot="Provider-reported usage reconciled" icon="✓" />
          <Stat label="Unknown hold" value={money(summary?.unknown_minor)} foot="Uncertain outcomes remain reserved" icon="!" />
          <Stat label="Remaining" value={money(summary?.remaining_minor)} foot="Available under active cap" icon="↘" />
        </div>
      </section>

      <div style={{ height: 16 }} />

      <section className="panel">
        <div className="panel-head">
          <div className="panel-title">Monthly budget policy</div>
          {policy && <span className={`status ${policy.enabled ? "succeeded" : "pending"}`}>{policy.enabled ? "Cap enabled" : "Cap disabled"}</span>}
        </div>
        <p className="panel-note">Full policy replacement is protected by the version currently displayed. A stale update is rejected and must be reloaded before saving.</p>
        <div className="form-grid">
          <label className="wide">Monthly USD limit
            <input className="field" type="number" min="0.01" step="0.01" inputMode="decimal" value={limitUsd} onChange={(event) => setLimitUsd(event.target.value)} placeholder="e.g. 100.00" disabled={!policy || saving} />
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 9 }}>
            <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} disabled={!policy || saving} /> Enable monthly cap
          </label>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10, marginTop: 15 }}>
          <button className="button" type="button" onClick={() => void savePolicy()} disabled={!policy || saving || loading}>
            {saving ? "Saving…" : "Save budget policy"}
          </button>
          <span className="panel-note">Current version: {policy?.version ?? "—"}</span>
        </div>
      </section>

      <div style={{ height: 16 }} />

      <section className="panel">
        <div className="panel-head">
          <div className="panel-title">Claude dispatch emergency stop</div>
          {policy && <span className={`status ${policy.dispatch_enabled ? "succeeded" : "failed"}`}>
            {policy.dispatch_enabled ? "New sessions allowed" : "New session dispatch stopped"}
          </span>}
        </div>
        <p className="panel-note">This switch controls only creation of new Claude Managed Agents sessions in the selected workspace. It does not terminate existing provider sessions or cancel requests with committed reservations.</p>
        <button className={`button ${policy?.dispatch_enabled ? "secondary" : ""}`} type="button" onClick={() => void toggleDispatch()} disabled={!policy || saving || loading}>
          {policy?.dispatch_enabled ? "Emergency stop new Claude sessions" : "Re-enable new Claude sessions"}
        </button>
      </section>

      <div style={{ height: 16 }} />

      <section className="panel">
        <div className="panel-head">
          <div className="panel-title">Policy change history</div>
          <span className="panel-note">{history.length} recorded changes</span>
        </div>
        {historyError && <div className="notice">Audit history unavailable: {historyError}</div>}
        <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th>Time</th><th>Version</th><th>Monthly cap</th><th>New dispatch</th><th>Actor</th></tr></thead>
            <tbody>
              {history.map((event) => {
                const beforeVersion = event.payload.before?.version;
                const after = event.payload.after ?? {};
                return <tr key={event.id}>
                  <td>{new Date(event.created_at).toLocaleString()}</td>
                  <td>{String(beforeVersion ?? "0")} → {String(after.version ?? "?")}</td>
                  <td>{after.enabled === true ? money(typeof after.limit_minor === "number" ? after.limit_minor : null) : "Disabled"}</td>
                  <td><span className={`status ${after.dispatch_enabled === true ? "succeeded" : "failed"}`}>{after.dispatch_enabled === true ? "Allowed" : "Stopped"}</span></td>
                  <td>{event.actor_user_id ? `${event.actor_user_id.slice(0, 8)}…` : "System"}</td>
                </tr>;
              })}
            </tbody>
          </table>
        </div>
        {!history.length && !historyError && <div className="empty">No founder spend policy changes recorded for this workspace.</div>}
      </section>
    </Page>
  );
}
