"use client";

import { useEffect, useRef, useState } from "react";
import Page from "@/components/page";
import Stat from "@/components/stat";
import { api, orgId, Workspace, Execution, OutboxSummary } from "@/lib/api";

export default function Monitoring() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspace, setWorkspace] = useState("");
  const [items, setItems] = useState<Execution[]>([]);
  const [outbox, setOutbox] = useState<OutboxSummary | null>(null);
  const [error, setError] = useState("");
  const [outboxError, setOutboxError] = useState("");
  const [loading, setLoading] = useState(false);
  const loadGeneration = useRef(0);

  async function load(workspaceId = workspace) {
    if (!workspaceId) return;
    const generation = ++loadGeneration.current;
    setLoading(true);
    setError("");
    setOutboxError("");
    setItems([]);
    setOutbox(null);
    const [executionResult, outboxResult] = await Promise.allSettled([
      api<Execution[]>(`/v1/orgs/${orgId()}/executions?workspace_id=${encodeURIComponent(workspaceId)}&limit=500`),
      api<OutboxSummary>(`/v1/orgs/${orgId()}/workspaces/${encodeURIComponent(workspaceId)}/outbox/summary`),
    ]);
    if (generation !== loadGeneration.current) return;
    if (executionResult.status === "fulfilled") {
      setItems(executionResult.value);
    } else {
      setError((executionResult.reason as Error).message);
    }
    if (outboxResult.status === "fulfilled") {
      setOutbox(outboxResult.value);
    } else {
      setOutboxError((outboxResult.reason as Error).message);
    }
    setLoading(false);
  }

  useEffect(() => {
    if (!orgId()) { setError("Set NEXT_PUBLIC_ORG_ID first."); return; }
    api<Workspace[]>(`/v1/orgs/${orgId()}/workspaces`).then((rows) => {
      setWorkspaces(rows);
      if (rows[0]) { setWorkspace(rows[0].id); return load(rows[0].id); }
    }).catch((e) => setError(e.message));
  }, []);

  const active = items.filter((x) => ["queued", "claimed", "running", "retry_wait"].includes(x.status)).length;
  const failed = items.filter((x) => x.status === "failed").length;
  const succeeded = items.filter((x) => x.status === "succeeded").length;
  const retries = items.reduce((sum, x) => sum + Math.max(0, x.attempt_count - 1), 0);
  const usageRows = items.filter((x) => x.provider_usage?.list_cost_minor !== undefined);
  const providerCostMinor = usageRows.reduce((sum, x) => sum + (x.provider_usage?.list_cost_minor ?? 0), 0);
  const providerCost = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(providerCostMinor / 100);
  const outboxAlertLabels: Record<string, string> = {
    pending_age_exceeded: "Pending events have exceeded the age warning threshold.",
    expired_leases_detected: "One or more processing leases have expired.",
    dead_letter_threshold_exceeded: "The dead-letter queue has reached its warning threshold.",
    exhausted_pending_detected: "Pending events have exhausted their delivery attempts.",
  };
  const pendingAge = outbox?.oldest_pending_age_seconds;
  const formatAge = (seconds: number) => {
    if (seconds < 60) return `${seconds}s`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
    return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
  };

  return <Page eyebrow="OPERATIONS" title="Monitoring" description="Operational visibility from persisted execution records. This view does not imply provider health or production readiness.">
    <div className="notice">Metrics come from persisted Agency OS execution records. Provider list cost and token counts appear only when the provider reports usage; reported list cost is aggregated across persisted attempts at Anthropic public pricing, not your negotiated invoice amount; unknown attempts remain excluded. Provider health, infrastructure metrics, logs, alert delivery and distributed tracing remain separate integrations.</div>
    <div className="panel"><div className="form-grid">
      <label>Workspace<select className="field" value={workspace} onChange={(e) => { setWorkspace(e.target.value); load(e.target.value); }}>{workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
      <div style={{display:"flex",alignItems:"end"}}><button className="button secondary" onClick={() => load()} disabled={!workspace || loading}>{loading ? "Refreshing…" : "Refresh metrics"}</button></div>
    </div>{error && <div className="error">{error}</div>}</div>
    <div style={{height:16}}/>
    <div className="grid stats">
      <Stat label="Executions" value={items.length} foot="Persisted in selected workspace" icon="↗"/>
      <Stat label="Active / waiting" value={active} foot="Queued, claimed, running or retry wait" icon="◷"/>
      <Stat label="Succeeded" value={succeeded} foot="Persisted successful outcomes" icon="✓"/>
      <Stat label="Failed" value={failed} foot="Terminal failures" icon="!"/>
      <Stat label="Reported provider list cost" value={providerCost} foot={`${usageRows.length} executions with provider-reported cost`} icon="$"/>
    </div>
    <div style={{height:16}}/>
    <section className="panel">
      <div className="panel-head">
        <div className="panel-title">Transactional outbox</div>
        {outbox && <span className={`status ${outbox.health === "healthy" ? "succeeded" : "failed"}`}>{outbox.health}</span>}
      </div>
      <p className="panel-note">Founder-only, workspace-scoped delivery health from persisted outbox records. This is an internal warning surface; it does not send notifications or activate handlers.</p>
      {outboxError && <div className="notice">Outbox health is unavailable: {outboxError}</div>}
      {outbox && <>
        <div className="grid stats">
          <Stat label="Pending" value={outbox.counts.pending} foot={pendingAge === null || pendingAge === undefined ? "No pending event" : `Oldest pending: ${formatAge(pendingAge)}`} icon="◷"/>
          <Stat label="Processing" value={outbox.counts.processing} foot={`${outbox.expired_leases} expired lease(s)`} icon="↻"/>
          <Stat label="Published" value={outbox.counts.published} foot="Persisted successful deliveries" icon="✓"/>
          <Stat label="Dead letter" value={outbox.counts.dead_letter} foot={`${outbox.exhausted_pending} exhausted pending`} icon="!"/>
        </div>
        {outbox.alerts.length > 0
          ? <div className="error" role="alert"><strong>Delivery warnings</strong><ul>{outbox.alerts.map((alert) => <li key={alert}>{outboxAlertLabels[alert] || "An outbox warning was reported."}</li>)}</ul></div>
          : <div className="notice">No outbox warning thresholds are currently exceeded.</div>}
        <p className="panel-note">Snapshot: {new Date(outbox.as_of).toLocaleString()} · Total records: {outbox.total}</p>
      </>}
      {!outbox && !outboxError && <div className="empty">Outbox health has not been loaded yet.</div>}
    </section>
    <div style={{height:16}}/>
    <section className="panel"><div className="panel-head"><div className="panel-title">Recent execution health</div><span className="panel-note">{retries} retry attempts beyond first attempt</span></div>
      <div className="table-wrap"><table className="data-table"><thead><tr><th>Execution</th><th>Status</th><th>Attempts</th><th>Reported provider list cost</th><th>In / out tokens</th><th>Error</th><th>Updated</th></tr></thead><tbody>
        {items.slice(0,30).map((x) => <tr key={x.id}><td><code>{x.id.slice(0,12)}</code></td><td><span className={`status ${["succeeded","failed","cancelled"].includes(x.status) ? x.status : "pending"}`}>{x.status}</span></td><td>{x.attempt_count}/{x.max_attempts}</td><td>{x.provider_usage?.list_cost_minor !== undefined ? new Intl.NumberFormat("en-US", {style:"currency",currency:x.provider_usage.currency??"USD"}).format(x.provider_usage.list_cost_minor/100) : "—"}</td><td>{x.provider_usage ? `${x.provider_usage.input_tokens??"—"} / ${x.provider_usage.output_tokens??"—"}` : "—"}</td><td>{x.error_code || "—"}</td><td>{new Date(x.updated_at).toLocaleString()}</td></tr>)}
      </tbody></table></div>
      {!items.length && !loading && <div className="empty">No execution telemetry is available for this workspace yet.</div>}
    </section>
  </Page>;
}
