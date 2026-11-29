"use client";

import { useEffect, useState } from "react";
import Page from "@/components/page";
import Notice from "@/components/notice";
import { api, orgId, type Workspace } from "@/lib/api";

type ExceptionItem = {
  kind: string; id: string; title: string; status: string;
  resource_id: string; created_at: string | null;
  action_type?: string; error_code?: string | null;
  error_message?: string | null; attempt_count?: number; max_attempts?: number;
};
type DeadLetterItem = {
  id: string;
  event_type: string;
  schema_version: number;
  aggregate_type: string;
  attempts: number;
  max_attempts: number;
  created_at: string;
  error_type: string;
};
type AgentMetric = {
  agent_id: string; name: string; department: string;
  executions: number; succeeded: number; failed: number; active: number; attempts: number;
};
type OperationalAlert = {
  id: string;
  source: string;
  alert_key: string;
  severity: "warning" | "critical";
  status: "active" | "acknowledged" | "resolved";
  facts: Record<string, number>;
  occurrence_count: number;
  first_observed_at: string;
  last_observed_at: string;
  acknowledged_by_user_id: string | null;
  acknowledged_at: string | null;
  resolved_at: string | null;
};
type OutboxHealth = {
  health: "healthy" | "warning";
  alerts: string[];
  thresholds: Record<string, number>;
  counts: {
    pending: number;
    processing: number;
    published: number;
    dead_letter: number;
  };
  total: number;
  oldest_pending_at: string | null;
  oldest_pending_age_seconds: number | null;
  expired_leases: number;
  exhausted_pending: number;
  as_of: string;
};

export default function OperationsPage() {
  const [workspace, setWorkspace] = useState("");
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [exceptions, setExceptions] = useState<ExceptionItem[]>([]);
  const [agents, setAgents] = useState<AgentMetric[]>([]);
  const [outbox, setOutbox] = useState<OutboxHealth | null>(null);
  const [deadLetters, setDeadLetters] = useState<DeadLetterItem[]>([]);
  const [operationalAlerts, setOperationalAlerts] = useState<OperationalAlert[]>([]);
  const [alertError, setAlertError] = useState("");
  const [acknowledgingAlertId, setAcknowledgingAlertId] = useState("");
  const [deadLetterError, setDeadLetterError] = useState("");
  const [outboxError, setOutboxError] = useState("");
  const [outboxLoading, setOutboxLoading] = useState(false);
  const [outboxRefresh, setOutboxRefresh] = useState(0);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    async function load() {
      try {
        if (!orgId()) throw new Error("Set NEXT_PUBLIC_ORG_ID in frontend/.env.local.");
        const rows = await api<Workspace[]>(`/v1/orgs/${orgId()}/workspaces`);
        setWorkspaces(rows);
        if (rows[0]) setWorkspace(rows[0].id);
        else setLoading(false);
      } catch (e) {
        setError((e as Error).message);
        setLoading(false);
      }
    }
    load();
  }, []);

  useEffect(() => {
    async function loadWorkspace() {
      if (!workspace) return;
      setLoading(true);
      setError("");
      try {
        const [inbox, performance] = await Promise.all([
          api<{items: ExceptionItem[]}>(`/v1/orgs/${orgId()}/operations/exceptions?workspace_id=${encodeURIComponent(workspace)}`),
          api<{items: AgentMetric[]}>(`/v1/orgs/${orgId()}/operations/agent-performance?workspace_id=${encodeURIComponent(workspace)}`),
        ]);
        setExceptions(inbox.items);
        setAgents(performance.items);
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setLoading(false);
      }
    }
    loadWorkspace();
  }, [workspace]);

  useEffect(() => {
    if (!workspace) return;
    let cancelled = false;
    async function loadOutbox() {
      // Never leave the previous workspace's operational data visible while
      // a new workspace snapshot is being fetched.
      setOutbox(null);
      setDeadLetters([]);
      setOperationalAlerts([]);
      setAlertError("");
      setDeadLetterError("");
      setOutboxLoading(true);
      setOutboxError("");
      try {
        const [summary, deadLetterRows, alertRows] = await Promise.all([
          api<OutboxHealth>(
            `/v1/orgs/${orgId()}/workspaces/${encodeURIComponent(workspace)}/outbox/summary`,
          ),
          api<DeadLetterItem[]>(
            `/v1/orgs/${orgId()}/workspaces/${encodeURIComponent(workspace)}/outbox/dead-letters?limit=50`,
          ),
          api<{items: OperationalAlert[]}>(
            `/v1/orgs/${orgId()}/workspaces/${encodeURIComponent(workspace)}/operational-alerts?limit=50`,
          ),
        ]);
        if (!cancelled) {
          setOutbox(summary);
          setDeadLetters(deadLetterRows);
          setOperationalAlerts(alertRows.items);
          setAlertError("");
          setDeadLetterError("");
        }
      } catch (e) {
        if (!cancelled) {
          setOutbox(null);
          setDeadLetters([]);
          setOperationalAlerts([]);
          setAlertError((e as Error).message);
          setDeadLetterError((e as Error).message);
          setOutboxError((e as Error).message);
        }
      } finally {
        if (!cancelled) setOutboxLoading(false);
      }
    }
    void loadOutbox();
    return () => { cancelled = true; };
  }, [workspace, outboxRefresh]);

  async function acknowledgeAlert(alertId: string) {
    setAcknowledgingAlertId(alertId);
    setAlertError("");
    try {
      const updated = await api<OperationalAlert>(
        `/v1/orgs/${orgId()}/workspaces/${encodeURIComponent(workspace)}/operational-alerts/${encodeURIComponent(alertId)}/acknowledge`,
        { method: "POST" },
      );
      setOperationalAlerts(current => current.map(item => item.id === alertId ? updated : item));
    } catch (e) {
      setAlertError((e as Error).message);
    } finally {
      setAcknowledgingAlertId("");
    }
  }

  const oldestPendingAge = outbox?.oldest_pending_age_seconds;
  const oldestPendingLabel = oldestPendingAge == null ? "—" : oldestPendingAge >= 3600
    ? `${Math.floor(oldestPendingAge / 3600)}h ${Math.floor((oldestPendingAge % 3600) / 60)}m`
    : oldestPendingAge >= 60 ? `${Math.floor(oldestPendingAge / 60)}m` : `${oldestPendingAge}s`;
  const outboxNeedsAttention = !!outbox && outbox.health !== "healthy";

  return (
    <Page eyebrow="FOUNDER CONTROL" title="Operations" description="Exceptions, delivery reliability and workforce execution signals.">
      <Notice>Read-only operational views. Failed executions and pending approvals require review; this screen does not retry jobs or approve protected actions.</Notice>
      <div className="panel">
        <div className="panel-head">
          <div className="panel-title">Workspace</div>
          <select className="field" value={workspace} onChange={e => setWorkspace(e.target.value)}>
            {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </div>
        {error && <div className="error">{error}</div>}
        {loading ? <div className="empty">Loading operational signals…</div> :
          exceptions.length ? <div className="activity">{exceptions.map(item =>
            <div className="activity-row" key={`${item.kind}:${item.id}`}>
              <span className="activity-dot"/>
              <div>
                <div className="activity-title">{item.title}</div>
                <div className="activity-meta">{item.kind} · {item.status} · {item.created_at ? new Date(item.created_at).toLocaleString() : "Time unavailable"}</div>
                {item.error_message && <div className="activity-meta">{item.error_code || "Execution error"}: {item.error_message}</div>}
              </div>
            </div>
          )}</div> : <div className="empty"><strong>No open exceptions</strong>Pending approvals, blocked tasks and failed or retry-wait executions will appear here.</div>}
      </div>
      <div style={{height:16}}/>
      <section className="panel">
        <div className="panel-head"><div className="panel-title">Agent execution reliability</div><span className="panel-note">Execution counts, not quality acceptance</span></div>
        {agents.length ? <div className="activity">{agents.map(a =>
          <div className="activity-row" key={a.agent_id}>
            <span className="activity-dot"/>
            <div>
              <div className="activity-title">{a.name}</div>
              <div className="activity-meta">{a.department} · {a.executions} executions · {a.succeeded} succeeded · {a.failed} failed · {a.active} active · {a.attempts} attempts</div>
            </div>
          </div>
        )}</div> : <div className="empty">No execution history is available for this workspace yet.</div>}
      </section>
      <div style={{height:16}}/>
      <section className="panel">
        <div className="panel-head">
          <div>
            <section className="panel">
        <div className="panel-head">
          <div>
            <div className="panel-title">Operational alerts</div>
            <div className="activity-meta">Durable, workspace-scoped incidents · Acknowledgement is audited</div>
          </div>
          <span className="panel-note">{operationalAlerts.filter(item => item.status !== "resolved").length} open</span>
        </div>
        {alertError ? <div className="error">{alertError}</div> : operationalAlerts.length ? (
          <div className="activity">
            {operationalAlerts.map(alert => (
              <div className="activity-row" key={alert.id}>
                <span className="activity-dot"/>
                <div style={{flex:1,minWidth:0}}>
                  <div className="activity-title">{alert.alert_key.replaceAll("_", " ")}</div>
                  <div className="activity-meta">
                    {alert.severity} · {alert.status} · {alert.occurrence_count} occurrences · Last observed {new Date(alert.last_observed_at).toLocaleString()}
                  </div>
                  <div className="activity-meta">
                    Pending age {alert.facts.oldest_pending_age_seconds ?? 0}s · Expired leases {alert.facts.expired_leases ?? 0} · Dead letters {alert.facts.dead_letter_count ?? 0} · Exhausted pending {alert.facts.exhausted_pending ?? 0}
                  </div>
                  {alert.acknowledged_at && <div className="activity-meta">Acknowledged {new Date(alert.acknowledged_at).toLocaleString()}</div>}
                </div>
                <span className={`status ${alert.status === "resolved" ? "active" : alert.status === "acknowledged" ? "pending" : "blocked"}`}>{alert.status}</span>
                {alert.status === "active" && <button
                  className="button secondary"
                  type="button"
                  disabled={acknowledgingAlertId === alert.id}
                  onClick={() => void acknowledgeAlert(alert.id)}
                >{acknowledgingAlertId === alert.id ? "Saving…" : "Acknowledge"}</button>}
              </div>
            ))}
          </div>
        ) : <div className="empty">No durable operational alerts are recorded for this workspace.</div>}
      </section>
      <div style={{height:16}}/>
      <section className="panel">
        <div className="panel-head">
          <div>
            <div className="panel-title">Transactional outbox</div>
            <div className="activity-meta">Founder-only aggregate delivery health · No event payloads or idempotency keys</div>
          </div>
          <div style={{display:"flex",alignItems:"center",gap:10}}>
            {outbox && <span className={`status ${outboxNeedsAttention ? "blocked" : "active"}`}>{outboxNeedsAttention ? "Needs attention" : "Operational"}</span>}
            <button className="button secondary" type="button" onClick={() => setOutboxRefresh(value => value + 1)} disabled={outboxLoading || !workspace}>Refresh</button>
          </div>
        </div>
        {outboxLoading ? <div className="empty">Loading outbox health…</div> : outboxError ?
          <div className="error">{outboxError}</div> : outbox ? <>
            <div className="stats" style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(125px,1fr))",gap:10}}>
              {[
                ["Pending", outbox.counts.pending],
                ["Processing", outbox.counts.processing],
                ["Expired leases", outbox.expired_leases],
                ["Dead letters", outbox.counts.dead_letter],
                ["Exhausted pending", outbox.exhausted_pending],
                ["Published", outbox.counts.published],
              ].map(([label, value]) => <div className="stat" key={label}>
                <div className="stat-label">{label}</div>
                <div className="stat-value">{value}</div>
              </div>)}
              <div className="stat">
                <div className="stat-label">Oldest pending age</div>
                <div className="stat-value">{oldestPendingLabel}</div>
              </div>
            </div>
            <div className="activity-meta">Observed {new Date(outbox.as_of).toLocaleString()}. Health: {outbox.health}. {outbox.alerts.length ? `Warnings: ${outbox.alerts.join(", ")}.` : "No configured warning thresholds exceeded."} This view is read-only; recovery and replay controls are not enabled.</div>
            <div style={{height:18}}/>
            <div className="panel-head">
              <div>
                <div className="panel-title">Dead-letter events</div>
                <div className="activity-meta">Founder-only, workspace-scoped metadata. Payloads, identifiers and raw error text are never displayed.</div>
              </div>
              <span className="panel-note">{deadLetters.length} shown · maximum 50</span>
            </div>
            {deadLetterError ? <div className="error">{deadLetterError}</div> : deadLetters.length ? (
              <div className="activity">
                {deadLetters.map(item => (
                  <div className="activity-row" key={item.id}>
                    <span className="activity-dot"/>
                    <div>
                      <div className="activity-title">{item.event_type}</div>
                      <div className="activity-meta">
                        {item.aggregate_type} · schema v{item.schema_version} · {item.attempts}/{item.max_attempts} attempts · {item.error_type} · {new Date(item.created_at).toLocaleString()}
                      </div>
                    </div>
                    <span className="status blocked">Dead letter</span>
                  </div>
                ))}
              </div>
            ) : <div className="empty">No dead-letter events in this workspace.</div>}
          </> : <div className="empty">Select a workspace to view outbox health.</div>}
      </section>
    </Page>
  );
}
