"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import Page from "@/components/page";
import { api, orgId, type Workspace } from "@/lib/api";

type Contract = {
  id: string; contract_number: string; title: string; client_id: string;
  status: string; terms_snapshot: Record<string, unknown>;
};
type SupportCase = {
  id: string; workspace_id: string; client_id: string; contract_id: string;
  project_id: string | null; task_id: string | null; title: string; description: string;
  category: string; priority: string; status: string; assigned_to_user_id: string | null;
  escalation_level: number; escalation_reason: string; escalated_at: string | null;
  escalated_by_user_id: string | null; response_sla_hours: number | null;
  response_due_at: string | null; first_response_at: string | null;
  resolved_at: string | null; closed_at: string | null; resolution_note: string;
  created_at: string; updated_at: string;
};
type SupportAssignee = { id: string; display_name: string; role: string };

type CaseMessage = {
  id: string; case_id: string; kind: string; body: string;
  delivery_status: string; external_reference: string | null;
  sent_at: string | null; created_at: string;
};
type HistoryEvent = {
  id: string; event_type: string; actor_user_id: string | null;
  payload: Record<string, unknown>; created_at: string;
};

const statuses = ["open", "in_progress", "waiting_on_client", "resolved", "closed"];
const nextStatuses: Record<string, string[]> = {
  open: ["in_progress", "waiting_on_client"],
  in_progress: ["waiting_on_client", "resolved"],
  waiting_on_client: ["in_progress", "resolved"],
  resolved: ["in_progress", "closed"],
  closed: [],
};

function date(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—";
}

function isOverdue(item: SupportCase) {
  return !!item.response_due_at && !item.first_response_at &&
    new Date(item.response_due_at).getTime() < Date.now() &&
    !["closed", "resolved"].includes(item.status);
}

export default function SupportPage() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspace, setWorkspace] = useState("");
  const [contracts, setContracts] = useState<Contract[]>([]);
  const [cases, setCases] = useState<SupportCase[]>([]);
  const [assignees, setAssignees] = useState<SupportAssignee[]>([]);
  const [selected, setSelected] = useState("");
  const [messages, setMessages] = useState<CaseMessage[]>([]);
  const [history, setHistory] = useState<HistoryEvent[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [contractId, setContractId] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [category, setCategory] = useState("incident");
  const [priority, setPriority] = useState("normal");
  const [messageKind, setMessageKind] = useState("internal_note");
  const [messageBody, setMessageBody] = useState("");
  const [externalReference, setExternalReference] = useState("");
  const [resolutionNote, setResolutionNote] = useState("");
  const [escalationReason, setEscalationReason] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const loadCases = useCallback(async () => {
    if (!workspace || !orgId()) return;
    const rows = await api<SupportCase[]>(
      `/v1/orgs/${orgId()}/operations/support-cases?workspace_id=${encodeURIComponent(workspace)}`
    );
    setCases(rows);
    if (selected && !rows.some(row => row.id === selected)) setSelected("");
  }, [workspace, selected]);

  const loadMessages = useCallback(async () => {
    if (!workspace || !selected || !orgId()) {
      setMessages([]);
      return;
    }
    const rows = await api<CaseMessage[]>(
      `/v1/orgs/${orgId()}/operations/support-cases/${selected}/messages?workspace_id=${encodeURIComponent(workspace)}`
    );
    setMessages(rows);
  }, [workspace, selected]);

  useEffect(() => {
    async function initialize() {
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
    void initialize();
  }, []);

  useEffect(() => {
    if (!workspace || !orgId()) return;
    let active = true;
    setCases([]);
    setContracts([]);
    setAssignees([]);
    setSelected("");
    setMessages([]);
    setLoading(true);
    setError("");
    Promise.all([
      api<Contract[]>(`/v1/orgs/${orgId()}/operations/contracts?workspace_id=${encodeURIComponent(workspace)}&status=executed`),
      api<SupportCase[]>(`/v1/orgs/${orgId()}/operations/support-cases?workspace_id=${encodeURIComponent(workspace)}`),
      api<SupportAssignee[]>(`/v1/orgs/${orgId()}/operations/support-cases/assignees?workspace_id=${encodeURIComponent(workspace)}`),
    ]).then(([contractRows, caseRows, assigneeRows]) => {
      if (!active) return;
      setContracts(contractRows);
      setCases(caseRows);
      setAssignees(assigneeRows);
      setContractId(contractRows[0]?.id || "");
    }).catch(e => {
      if (active) setError((e as Error).message);
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [workspace]);

  useEffect(() => { void loadMessages().catch(e => setError((e as Error).message)); }, [loadMessages]);

  async function createCase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!workspace || !contractId) return;
    setSaving(true); setError("");
    try {
      const item = await api<SupportCase>(`/v1/orgs/${orgId()}/operations/support-cases`, {
        method: "POST",
        body: JSON.stringify({
          workspace_id: workspace, contract_id: contractId, title: title.trim(),
          description: description.trim(), category, priority,
        }),
      });
      setTitle(""); setDescription("");
      await loadCases();
      setSelected(item.id);
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }

  async function assignCase(assigneeUserId: string) {
    if (!selected) return;
    setSaving(true); setError("");
    try {
      await api<SupportCase>(`/v1/orgs/${orgId()}/operations/support-cases/${selected}/assignee`, {
        method: "PATCH",
        body: JSON.stringify({ workspace_id: workspace, assignee_user_id: assigneeUserId || null }),
      });
      await loadCases();
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }

  async function escalateCase() {
    if (!selected || !activeCase || activeCase.escalation_level >= 3) return;
    setSaving(true); setError("");
    try {
      await api<SupportCase>(`/v1/orgs/${orgId()}/operations/support-cases/${selected}/escalate`, {
        method: "POST",
        body: JSON.stringify({
          workspace_id: workspace,
          level: activeCase.escalation_level + 1,
          reason: escalationReason.trim(),
        }),
      });
      setEscalationReason("");
      await loadCases();
      if (historyOpen) {
        const rows = await api<HistoryEvent[]>(
          `/v1/orgs/${orgId()}/operations/support-cases/${selected}/history?workspace_id=${encodeURIComponent(workspace)}`
        );
        setHistory(rows);
      }
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }

  async function transition(status: string) {
    if (!selected) return;
    setSaving(true); setError("");
    try {
      await api<SupportCase>(`/v1/orgs/${orgId()}/operations/support-cases/${selected}/status`, {
        method: "PATCH",
        body: JSON.stringify({ workspace_id: workspace, status, note: resolutionNote.trim() }),
      });
      setResolutionNote("");
      await loadCases();
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }

  async function addMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || !messageBody.trim()) return;
    setSaving(true); setError("");
    try {
      await api<CaseMessage>(`/v1/orgs/${orgId()}/operations/support-cases/${selected}/messages`, {
        method: "POST",
        body: JSON.stringify({
          workspace_id: workspace, kind: messageKind, body: messageBody.trim(),
          ...(messageKind === "outbound_sent" ? {
            external_reference: externalReference.trim(),
            sent_at: new Date().toISOString(),
          } : {}),
        }),
      });
      setMessageBody(""); setExternalReference("");
      await loadMessages(); await loadCases();
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }

  async function toggleHistory() {
    if (!selected) return;
    if (historyOpen) { setHistoryOpen(false); return; }
    try {
      const rows = await api<HistoryEvent[]>(
        `/v1/orgs/${orgId()}/operations/support-cases/${selected}/history?workspace_id=${encodeURIComponent(workspace)}`
      );
      setHistory(rows); setHistoryOpen(true);
    } catch (e) { setError((e as Error).message); }
  }

  const activeCase = cases.find(item => item.id === selected) || null;
  const openCount = cases.filter(item => !["resolved", "closed"].includes(item.status)).length;
  const overdueCount = cases.filter(isOverdue).length;
  const unansweredCount = cases.filter(item => !item.first_response_at && !["resolved", "closed"].includes(item.status)).length;

  return (
    <Page eyebrow="CLIENT SUCCESS" title="Support & service desk" description="Track client issues against executed agreements, response commitments, communication records and operational history.">
      <div className="notice">This workspace records support work; it does not send email or messages. Response deadlines use elapsed hours from the executed contract snapshot, not business-hour calendars. Record an outbound message as sent only after it was actually sent through an approved channel.</div>
      {error && <div className="error">{error}</div>}
      <section className="panel">
        <div className="panel-head">
          <div><div className="panel-title">Workspace</div><div className="activity-meta">Support records are isolated by workspace.</div></div>
          <select className="field" value={workspace} onChange={e => setWorkspace(e.target.value)} disabled={!workspaces.length}>
            {workspaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </div>
        <div className="stats" style={{ gridTemplateColumns: "repeat(3, minmax(0, 1fr))" }}>
          <div className="stat"><div className="stat-label">Open cases</div><div className="stat-value">{openCount}</div></div>
          <div className="stat"><div className="stat-label">Awaiting first response</div><div className="stat-value">{unansweredCount}</div></div>
          <div className="stat"><div className="stat-label">Overdue response</div><div className="stat-value">{overdueCount}</div></div>
        </div>
      </section>

      <section className="panel">
        <div className="panel-head"><div className="panel-title">Register support case</div><span className="status">Executed contract required</span></div>
        {!contracts.length ? <div className="empty">No executed contracts are available in this workspace. Support cases cannot be opened against draft or unexecuted agreements.</div> : (
          <form onSubmit={createCase} className="form-grid">
            <label >Executed contract
              <select className="field" value={contractId} onChange={e => setContractId(e.target.value)} required>
                {contracts.map(item => <option key={item.id} value={item.id}>{item.contract_number} · {item.title}</option>)}
              </select>
            </label>
            <label className="field-label">Case title
              <input className="field" value={title} onChange={e => setTitle(e.target.value)} minLength={3} maxLength={240} required placeholder="Describe the issue briefly" />
            </label>
            <label className="field-label">Category
              <select className="field" value={category} onChange={e => setCategory(e.target.value)}>
                {["incident", "request", "question", "access", "billing", "other"].map(value => <option key={value}>{value}</option>)}
              </select>
            </label>
            <label className="field-label">Priority
              <select className="field" value={priority} onChange={e => setPriority(e.target.value)}>
                {["low", "normal", "high", "urgent"].map(value => <option key={value}>{value}</option>)}
              </select>
            </label>
            <label className="wide">Description
              <textarea className="field" value={description} onChange={e => setDescription(e.target.value)} minLength={10} maxLength={12000} rows={4} required placeholder="Impact, affected workflow, symptoms and relevant context" />
            </label>
            <div className="wide"><button className="button primary" disabled={saving || !contractId}>{saving ? "Saving…" : "Create support case"}</button></div>
          </form>
        )}
      </section>

      <div className="dashboard-grid">
        <section className="panel">
          <div className="panel-head"><div className="panel-title">Case queue</div><button className="button secondary" type="button" onClick={() => void loadCases().catch(e => setError((e as Error).message))}>Refresh</button></div>
          {loading ? <div className="empty">Loading support cases…</div> : !cases.length ? <div className="empty">No support cases recorded in this workspace.</div> : (
            <div className="activity">
              {cases.map(item => (
                <button type="button" key={item.id} className="activity-row" style={{ width: "100%", border: 0, background: "transparent", color: "inherit", textAlign: "left", cursor: "pointer" }} onClick={() => { setSelected(item.id); setHistoryOpen(false); }}>
                  <span className="activity-dot" />
                  <span style={{ display: "grid", minWidth: 0, flex: 1 }}>
                    <strong>{item.title}</strong>
                    <span className="activity-meta">{item.category} · {item.priority} · {item.status} · {assignees.find(person => person.id === item.assigned_to_user_id)?.display_name || "Unassigned"} · Escalation L{item.escalation_level}</span>
                    <span className="activity-meta">Response due {date(item.response_due_at)} {item.response_sla_hours ? `· ${item.response_sla_hours}h elapsed SLA` : "· No response SLA in contract"}</span>
                  </span>
                  {isOverdue(item) && <span className="status rejected">Overdue</span>}
                </button>
              ))}
            </div>
          )}
        </section>

        <section className="panel">
          {!activeCase ? <div className="empty"><strong>Select a support case</strong>Case details, recorded communications and audit history will appear here.</div> : (
            <>
              <div className="panel-head">
                <div><div className="panel-title">{activeCase.title}</div><div className="activity-meta">Case {activeCase.id}</div></div>
                <span className="status">{activeCase.status}</span>
              </div>
              <p>{activeCase.description}</p>
              <div className="form-grid">
                <label className="field-label">Assigned owner
                  <select className="field" value={activeCase.assigned_to_user_id || ""} onChange={e => void assignCase(e.target.value)} disabled={saving}>
                    <option value="">Unassigned</option>
                    {assignees.map(person => <option key={person.id} value={person.id}>{person.display_name} · {person.role}</option>)}
                  </select>
                </label>
              </div>
              <div className="two-col">
                <div><span className="activity-meta">Priority</span><strong>{activeCase.priority}</strong></div>
                <div><span className="activity-meta">Escalation</span><strong>Level {activeCase.escalation_level} / 3</strong></div>
                <div><span className="activity-meta">Last escalation</span><strong>{date(activeCase.escalated_at)}</strong></div>
                <div><span className="activity-meta">Response SLA</span><strong>{activeCase.response_sla_hours ? `${activeCase.response_sla_hours} elapsed hours` : "Not specified"}</strong></div>
                <div><span className="activity-meta">First response</span><strong>{date(activeCase.first_response_at)}</strong></div>
                <div><span className="activity-meta">Resolved</span><strong>{date(activeCase.resolved_at)}</strong></div>
              </div>
              {activeCase.status !== "closed" && activeCase.escalation_level < 3 && (
                <div className="panel" style={{ marginTop: 16 }}>
                  <div className="panel-title">Manual escalation</div>
                  <div className="activity-meta">Escalation is an explicit, audited action. SLA overdue status does not automatically escalate or notify anyone.</div>
                  <label className="field-label">Reason for level {activeCase.escalation_level + 1}
                    <textarea className="field" rows={3} minLength={10} maxLength={4000} value={escalationReason} onChange={e => setEscalationReason(e.target.value)} placeholder="Explain why this case needs a higher level of intervention." />
                  </label>
                  <button type="button" className="button secondary" disabled={saving || escalationReason.trim().length < 10} onClick={() => void escalateCase()}>Escalate to level {activeCase.escalation_level + 1}</button>
                  {activeCase.escalation_level > 0 && <div className="activity-meta">Latest reason: {activeCase.escalation_reason}</div>}
                </div>
              )}
              {nextStatuses[activeCase.status].length > 0 && (
                <div className="form-grid">
                  {nextStatuses[activeCase.status].includes("resolved") && <label className="field-label full">Resolution evidence
                    <textarea className="field" rows={3} value={resolutionNote} onChange={e => setResolutionNote(e.target.value)} placeholder="Describe the fix and how the result was verified (minimum 10 characters)" />
                  </label>}
                  <div className="button-row full">
                    {nextStatuses[activeCase.status].map(status => <button key={status} type="button" className="button secondary" disabled={saving} onClick={() => void transition(status)}>{status.replaceAll("_", " ")}</button>)}
                  </div>
                </div>
              )}
              <div className="panel-head"><div className="panel-title">Communication record</div></div>
              <div className="activity">
                {messages.map(message => <div className="activity-row" key={message.id}>
                  <span className="activity-dot" />
                  <div><strong>{message.kind.replaceAll("_", " ")}</strong><div>{message.body}</div><div className="activity-meta">{message.delivery_status} · {date(message.sent_at || message.created_at)}{message.external_reference ? ` · ${message.external_reference}` : ""}</div>{message.kind === "outbound_sent" && <div className="activity-meta">Operator-recorded evidence; provider delivery is not independently verified.</div>}</div>
                </div>)}
                {!messages.length && <div className="empty">No messages or internal notes recorded.</div>}
              </div>
              {activeCase.status !== "closed" && (
                <form onSubmit={addMessage} className="form-grid">
                  <label className="field-label">Record type
                    <select className="field" value={messageKind} onChange={e => setMessageKind(e.target.value)}>
                      <option value="internal_note">Internal note</option>
                      <option value="client_inbound">Client inbound message</option>
                      <option value="outbound_draft">Outbound draft (not sent)</option>
                      <option value="outbound_sent">Record outbound message already sent (manual evidence)</option>
                    </select>
                  </label>
                  {messageKind === "outbound_sent" && <div className="activity-meta full">This records operator-supplied evidence only. The OS does not independently verify provider delivery.</div>}
                  {messageKind === "outbound_sent" && <label className="field-label">External message reference
                    <input className="field" value={externalReference} onChange={e => setExternalReference(e.target.value)} required maxLength={240} placeholder="Provider/message ID or approved evidence reference" />
                  </label>}
                  <label className="field-label full">Message / note
                    <textarea className="field" rows={3} value={messageBody} onChange={e => setMessageBody(e.target.value)} required maxLength={12000} />
                  </label>
                  <div className="full"><button className="button secondary" disabled={saving}>{saving ? "Saving…" : "Save record"}</button></div>
                </form>
              )}
              <div className="panel-head"><button className="button secondary" type="button" onClick={() => void toggleHistory()}>{historyOpen ? "Hide audit history" : "Show audit history"}</button></div>
              {historyOpen && <div className="activity">{history.map(event => <div className="activity-row" key={event.id}><span className="activity-dot" /><div><strong>{event.event_type}</strong><div className="activity-meta">{date(event.created_at)} · {event.actor_user_id || "System"}</div></div></div>)}</div>}
            </>
          )}
        </section>
      </div>
    </Page>
  );
}
