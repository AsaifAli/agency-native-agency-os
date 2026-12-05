"use client";

import { useEffect, useMemo, useState } from "react";
import Page from "@/components/page";
import { api, orgId, type Workspace, type Agent, type Task } from "@/lib/api";

const LENSES = ["contrarian", "first_principles", "expansionist", "outsider", "executor"] as const;
type Lens = typeof LENSES[number];
type CouncilSummary = {
  id: string; stage: string; status: string; source_task_id: string;
  created_at: string; completed_at: string | null; participant_count: number;
};
type Participant = {
  wave: string; lens: string; anonymous_label: string | null; agent_id: string;
  agent_version_id: string; execution_id: string; status: string; result_sha256: string | null;
};
type CouncilDetail = {
  session_id: string; stage: string; status: string; source_task_id: string;
  created_at: string; completed_at: string | null; participants: Participant[];
};

export default function CouncilPage() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspace, setWorkspace] = useState("");
  const [agents, setAgents] = useState<Agent[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [sessions, setSessions] = useState<CouncilSummary[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState("");
  const [detail, setDetail] = useState<CouncilDetail | null>(null);
  const [sourceTaskId, setSourceTaskId] = useState("");
  const [question, setQuestion] = useState("");
  const [advisorIds, setAdvisorIds] = useState<Record<Lens, string>>({
    contrarian: "", first_principles: "", expansionist: "", outsider: "", executor: "",
  });
  const [chairmanId, setChairmanId] = useState("");
  const [grants, setGrants] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const selectedAgents = useMemo(() => [
    ...LENSES.map(lens => advisorIds[lens]).filter(Boolean),
    chairmanId,
  ].filter(Boolean), [advisorIds, chairmanId]);
  const selectedRows = selectedAgents.map(id => agents.find(agent => agent.id === id)).filter(Boolean) as Agent[];
  const dataClasses = new Set(selectedRows.map(agent => agent.data_class));
  const commercial = dataClasses.has("commercial");
  const validRoster = selectedAgents.length === 6
    && new Set(selectedAgents).size === 6
    && selectedRows.length === 6
    && dataClasses.size === 1
    && selectedRows.every(agent => agent.runtime === "claude_managed_agents" && agent.enabled);

  async function loadWorkspace(wid?: string) {
    setError("");
    const available = await api<Workspace[]>(`/v1/orgs/${orgId()}/workspaces`);
    setWorkspaces(available);
    const selected = wid || workspace || available[0]?.id || "";
    if (!selected) {
      setWorkspace(""); setAgents([]); setTasks([]); setSessions([]); setDetail(null);
      return;
    }
    setWorkspace(selected);
    const [agentRows, taskRows, sessionRows] = await Promise.all([
      api<Agent[]>(`/v1/orgs/${orgId()}/agents?workspace_id=${encodeURIComponent(selected)}`),
      api<Task[]>(`/v1/orgs/${orgId()}/tasks?workspace_id=${encodeURIComponent(selected)}`),
      api<CouncilSummary[]>(`/v1/orgs/${orgId()}/council/sessions?workspace_id=${encodeURIComponent(selected)}`),
    ]);
    setAgents(agentRows);
    setTasks(taskRows);
    setSessions(sessionRows);
    setSelectedSessionId(current => sessionRows.some(item => item.id === current) ? current : (sessionRows[0]?.id || ""));
    setSourceTaskId(current => taskRows.some(item => item.id === current) ? current : (taskRows[0]?.id || ""));
  }

  async function loadDetail(id = selectedSessionId) {
    if (!id || !workspace) { setDetail(null); return; }
    const result = await api<CouncilDetail>(
      `/v1/orgs/${orgId()}/council/sessions/${id}?workspace_id=${encodeURIComponent(workspace)}`
    );
    setDetail(result);
  }

  useEffect(() => {
    if (!orgId()) { setError("Set NEXT_PUBLIC_ORG_ID first."); return; }
    loadWorkspace().catch(e => setError((e as Error).message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (selectedSessionId && workspace) loadDetail(selectedSessionId).catch(e => setError((e as Error).message));
    else setDetail(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedSessionId, workspace]);

  function setAdvisor(lens: Lens, agentId: string) {
    setAdvisorIds(current => ({ ...current, [lens]: agentId }));
  }

  async function startCouncil() {
    if (!workspace || !sourceTaskId || question.trim().length < 20 || !validRoster) return;
    const clientGrants = commercial
      ? Object.fromEntries(selectedAgents.map(id => [id, (grants[id] || "").trim()]))
      : {};
    if (commercial && Object.values(clientGrants).some(value => value.length !== 36)) {
      setError("Enter a separate founder-approved client runtime grant ID for each of the six agents.");
      return;
    }
    setBusy(true); setError("");
    try {
      const result = await api<{ session_id: string }>(`/v1/orgs/${orgId()}/council/sessions`, {
        method: "POST",
        body: JSON.stringify({
          workspace_id: workspace, source_task_id: sourceTaskId,
          question: question.trim(),
          advisors: LENSES.map(lens => ({ agent_id: advisorIds[lens], lens })),
          chairman_agent_id: chairmanId,
          client_runtime_authorizations: clientGrants,
        }),
      });
      setQuestion("");
      await loadWorkspace(workspace);
      setSelectedSessionId(result.session_id);
      await loadDetail(result.session_id);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function advance() {
    if (!detail) return;
    setBusy(true); setError("");
    try {
      await api(`/v1/orgs/${orgId()}/council/sessions/${detail.session_id}/advance?workspace_id=${encodeURIComponent(workspace)}`, { method: "POST" });
      await loadWorkspace(workspace);
      await loadDetail(detail.session_id);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function cancel() {
    if (!detail || !window.confirm("Request cancellation of all active Council executions? Running provider work will stop cooperatively at a safe boundary.")) return;
    setBusy(true); setError("");
    try {
      await api(`/v1/orgs/${orgId()}/council/sessions/${detail.session_id}/cancel?workspace_id=${encodeURIComponent(workspace)}`, { method: "POST" });
      await loadWorkspace(workspace);
      await loadDetail(detail.session_id);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  const agentOptions = agents.filter(agent => agent.enabled && agent.runtime === "claude_managed_agents");
  const agentName = (id: string) => agents.find(agent => agent.id === id)?.name || id;

  return (
    <Page eyebrow="DECISION INTELLIGENCE" title="LLM Council" description="A founder-governed advisory workflow: five independent advisor executions, anonymous peer review, then a separate chairman synthesis.">
      <div className="notice">The Council is advisory only. It cannot approve actions, change permissions, or bypass founder approval gates. Each participant runs as a separately persisted OS Execution.</div>
      <div className="panel">
        <div className="panel-head"><div className="panel-title">Convene a Council</div><span className="panel-note">Founder authority required</span></div>
        <div className="form-grid">
          <label className="wide">Workspace
            <select className="field" value={workspace} onChange={e => loadWorkspace(e.target.value).catch(err => setError(err.message))}>
              {workspaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <label className="wide">Source task / scope
            <select className="field" value={sourceTaskId} onChange={e => setSourceTaskId(e.target.value)}>
              {tasks.map(task => <option key={task.id} value={task.id}>{task.title} · {task.status}</option>)}
            </select>
          </label>
          <label className="wide">Decision question
            <textarea className="field" rows={4} maxLength={3000} value={question} onChange={e => setQuestion(e.target.value)} placeholder="State the consequential decision, alternatives, constraints and cost of error (minimum 20 characters)." />
          </label>
          {LENSES.map(lens => (
            <label key={lens}>{lens.replaceAll("_", " ")}
              <select className="field" value={advisorIds[lens]} onChange={e => setAdvisor(lens, e.target.value)}>
                <option value="">Choose advisor</option>
                {agentOptions.map(agent => <option key={agent.id} value={agent.id}>{agent.name} · {agent.data_class}</option>)}
              </select>
            </label>
          ))}
          <label>Chairman (distinct agent)
            <select className="field" value={chairmanId} onChange={e => setChairmanId(e.target.value)}>
              <option value="">Choose chairman</option>
              {agentOptions.map(agent => <option key={agent.id} value={agent.id}>{agent.name} · {agent.data_class}</option>)}
            </select>
          </label>
        </div>
        {commercial && (
          <div className="panel" style={{ marginTop: 14 }}>
            <div className="panel-title">Client-scoped authorizations</div>
            <div className="activity-meta">Commercial Council requires one active founder-approved grant per agent machine identity, all bound to the same client and workspace.</div>
            {selectedAgents.map(id => (
              <label className="wide" key={id}>{agentName(id)} · authorization ID
                <input className="field" value={grants[id] || ""} onChange={e => setGrants(current => ({ ...current, [id]: e.target.value }))} placeholder="ClientRuntimeAuthorization UUID" />
              </label>
            ))}
          </div>
        )}
        <div style={{ marginTop: 14, display: "flex", gap: 10, flexWrap: "wrap" }}>
          <button className="button" onClick={startCouncil} disabled={busy || !validRoster || !sourceTaskId || question.trim().length < 20}>Start five advisors</button>
          <span className="activity-meta">{validRoster ? `Roster ready · ${[...dataClasses][0]} data` : "Choose six distinct enabled Claude agents with one shared data class."}</span>
        </div>
        {error && <div className="error">{error}</div>}
      </div>

      <div style={{ height: 16 }} />
      <div className="panel">
        <div className="panel-head"><div className="panel-title">Council sessions</div><span className="panel-note">{sessions.length} sessions</span></div>
        <div className="form-grid">
          <label className="wide">Selected session
            <select className="field" value={selectedSessionId} onChange={e => setSelectedSessionId(e.target.value)}>
              <option value="">Choose a session</option>
              {sessions.map(item => <option key={item.id} value={item.id}>{item.id.slice(0, 8)} · {item.stage} · {item.status} · {new Date(item.created_at).toLocaleString()}</option>)}
            </select>
          </label>
        </div>
        {!sessions.length && <div className="empty">No Council sessions in this workspace yet.</div>}
        {detail && (
          <>
            <div className="panel-head" style={{ marginTop: 18 }}>
              <div><div className="panel-title">{detail.stage.replaceAll("_", " ")} · {detail.status}</div><div className="activity-meta">Session {detail.session_id}</div></div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button className="button secondary" onClick={advance} disabled={busy || ["completed", "cancelled", "failed", "partial"].includes(detail.status)}>Advance / reconcile</button>
                <button className="button secondary" onClick={cancel} disabled={busy || ["completed", "cancelled", "failed", "partial"].includes(detail.status)}>Cancel Council</button>
              </div>
            </div>
            <table className="data-table">
              <thead><tr><th>Wave</th><th>Lens</th><th>Agent</th><th>OS execution</th><th>Status</th></tr></thead>
              <tbody>{detail.participants.map(item => (
                <tr key={item.execution_id}>
                  <td>{item.wave}</td><td>{item.lens}{item.anonymous_label ? ` · ${item.anonymous_label}` : ""}</td>
                  <td>{agentName(item.agent_id)}</td>
                  <td><code>{item.execution_id}</code></td>
                  <td><span className="status">{item.status}</span></td>
                </tr>
              ))}</tbody>
            </table>
            <div className="activity-meta" style={{ marginTop: 10 }}>Advancement is deliberate: wait for every execution in the current wave to succeed, then advance. A failed participant makes the Council partial.</div>
          </>
        )}
      </div>
    </Page>
  );
}
