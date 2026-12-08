import { useMemo, useState } from 'react';
import {
  Activity, Check, Clock3, Code2, LoaderCircle, Search, ShieldCheck, Square, Terminal, X,
} from 'lucide-react';

type WorkflowEvent = {
  node: string;
  status: string;
  iteration?: number;
  detail?: string;
  role?: string;
  duration_seconds?: number;
  output_summary?: Record<string, unknown>;
};

type Props = {
  run: any;
  steps: WorkflowEvent[];
  busy: boolean;
  onCancel: () => void;
  onOpenReview: () => void;
};

const nodeLabel: Record<string, string> = {
  environment: 'Préparation environnement', dependencies: 'Dépendances', baseline: 'Tests de référence',
  analyze: 'Inspection', analyst: 'Analyste-Couverture', generator: 'Générateur-Tests',
  validation: 'Exécuteur Docker', critic: 'Critique-Pertinence', retry: 'Itération suivante',
  repair: 'Réparation ciblée', problem_router: 'Problem Ledger', finalize: 'Rapport final',
};

function eventState(status: string) {
  if (status === 'started' || status === 'running') return 'running';
  if (status === 'partial' || status === 'completed') return 'completed';
  return status;
}

function eventLabel(event: WorkflowEvent) {
  if (event.status === 'partial') {
    const outcome = event.output_summary?.execution_status;
    return typeof outcome === 'string' ? `Terminé · ${outcome}` : 'Terminé avec réserves';
  }
  if (event.status === 'started' || event.status === 'running') return 'En cours';
  if (event.status === 'completed') return 'Terminé';
  if (event.status === 'failed') return 'Erreur';
  return event.status;
}

const agents = [
  { id: 'analyst', label: 'Analyste', role: 'Cartographie le projet et les zones à tester', icon: <Search size={18}/>, color: 'blue', nodes: ['analyst', 'analyze'] },
  { id: 'generator', label: 'Générateur', role: 'Propose ou répare les tests', icon: <Code2 size={18}/>, color: 'violet', nodes: ['generator'] },
  { id: 'validation', label: 'Exécuteur', role: 'Valide les tests dans Docker', icon: <Terminal size={18}/>, color: 'cyan', nodes: ['validation'] },
  { id: 'critic', label: 'Critique', role: 'Évalue les résultats et décide de la suite', icon: <ShieldCheck size={18}/>, color: 'amber', nodes: ['critic'] },
];

export default function AIWorkflowView({ run, steps, busy, onCancel, onOpenReview }: Props) {
  const summary = run?.report || {};
  const [selected, setSelected] = useState('analyst');
  const activeAgents = useMemo(() => agents.map(agent => {
    const event = [...steps].reverse().find(item => agent.nodes.includes(item.node));
    const calls = (summary.llm_usage?.calls || []).filter((call: any) => call.agent === agent.id).length;
    return { ...agent, event, state: event ? eventState(event.status) : 'idle', calls };
  }), [steps, summary.llm_usage?.calls]);
  const selectedAgent = activeAgents.find(agent => agent.id === selected) || activeAgents[0];
  const hasRepairLoop = steps.some(event => ['retry', 'repair'].includes(event.node));

  return <section className="workflow-page">
    <div className="page-heading">
      <div><span className="eyebrow"><span className={busy ? 'live-dot pulse' : 'live-dot'}/> AGENT ORCHESTRATION · LANGGRAPH</span><h1>AI <em>Workflow</em></h1><p>La visualisation suit les événements réels du run, avec les boucles de réparation observées.</p></div>
      {busy && <button className="button danger-ghost" onClick={onCancel}><Square size={13}/> Interrompre</button>}
    </div>

    <div className="agent-flow" aria-label="Pipeline multi-agent">
      {activeAgents.map((agent, index) => {
        const duration = agent.event?.duration_seconds;
        const statusLabel = agent.event ? eventLabel(agent.event) : 'En attente d’événement';
        return <div className="agent-flow-unit" key={agent.id}>
          <button className={`agent-card ${agent.color} ${agent.state} ${selected === agent.id ? 'selected' : ''}`} aria-pressed={selected === agent.id} onClick={() => setSelected(agent.id)}>
            <span className="agent-card-heading"><span className="agent-card-icon">{agent.icon}</span><span className={`agent-state ${agent.state}`}><i/>{statusLabel}</span></span>
            <span className="agent-card-copy"><b>{agent.label}</b><small>{agent.role}</small></span>
            {agent.event ? <span className="agent-card-meta"><span>{typeof duration === 'number' ? `${duration.toFixed(2)} s` : 'Durée non consignée'}</span><span>{agent.calls || 'Appels LLM non consignés'}</span></span> : <span className="agent-card-meta quiet">Aucune activité enregistrée</span>}
          </button>
          {index < activeAgents.length - 1 && <span className={`agent-connector ${activeAgents[index + 1].event ? 'active' : ''}`} aria-hidden="true"><i/></span>}
        </div>;
      })}
      <div className={`repair-loop ${hasRepairLoop ? 'observed' : ''}`}><span>↶</span><div><b>{hasRepairLoop ? 'Boucle de réparation observée' : 'Boucle de feedback'}</b><small>{hasRepairLoop ? `${steps.filter(event => event.node === 'retry' || event.node === 'repair').length} transition(s) enregistrée(s)` : 'S’active si le critique demande une correction'}</small></div></div>
    </div>

    <div className="workflow-summary"><div><span>ÉTAT DU RUN</span><b className={`run-status ${run?.status || 'pending'}`}>{run?.status || 'En préparation'}</b></div><div><span>COUVERTURE</span><b>{summary.coverage_after != null ? `${Number(summary.coverage_after).toFixed(1)}%` : '—'}</b></div><div><span>TESTS GÉNÉRÉS</span><b>{summary.critic?.test_functions ?? '—'}</b></div><div><span>CRITIQUE</span><b>{summary.critic?.score ?? '—'}{summary.critic?.score != null ? '/100' : ''}</b></div></div>

    <div className="workflow-content">
      <div className="workflow-detail-column">
        <div className="agent-inspector glass-surface">
          <div className={`inspector-icon ${selectedAgent.color}`}>{selectedAgent.icon}</div>
          <div className="inspector-main"><span className="eyebrow">AGENT INSPECTOR</span><h2>{selectedAgent.label}</h2><p>{selectedAgent.role}</p>
            <div className="inspector-facts"><span>Statut<b>{selectedAgent.event ? eventLabel(selectedAgent.event) : 'Aucun événement observé'}</b></span><span>Itération<b>{selectedAgent.event?.iteration == null ? '—' : Number(selectedAgent.event.iteration) + 1}</b></span><span>Appels LLM<b>{selectedAgent.calls || 'Non disponible'}</b></span><span>Dernière action<b>{selectedAgent.event?.detail || 'Pas encore exécuté'}</b></span></div>
            {selectedAgent.event?.output_summary && <details><summary>Résultat de l’agent</summary><pre>{JSON.stringify(selectedAgent.event.output_summary, null, 2)}</pre></details>}
          </div>
        </div>
        <div className="timeline-heading"><div><span className="eyebrow">PERSISTED EVENT LOG</span><h2>Chronologie d’exécution</h2></div><span>{steps.length} événement(s)</span></div>
        <div className="timeline">{steps.map((step, index) => { const state = eventState(step.status); return <article className="timeline-row" key={`${step.node}-${step.iteration}-${index}`}><div className="timeline-track"><span className={`timeline-node ${state}`}>{state === 'running' ? <LoaderCircle size={15} className="spin"/> : state === 'completed' ? <Check size={14}/> : state === 'failed' ? <X size={14}/> : <Clock3 size={13}/>}</span>{index < steps.length - 1 && <i/>}</div><div className="timeline-card"><div><b>{nodeLabel[step.node] || step.node}</b><span className={`mini-state ${state}`}>{eventLabel(step)}</span></div><p>{step.role || step.detail || `Étape ${step.node} du graphe LangGraph.`}</p><small>{step.output_summary ? JSON.stringify(step.output_summary) : step.detail || `Itération ${step.iteration ?? 0}`}</small></div></article>; })}{!steps.length && <div className="empty-editor"><Activity size={28}/><h3>Aucune étape pour l’instant</h3><p>Lance un run pour suivre les vrais agents et leurs événements.</p></div>}</div>
      </div>
      <aside className="workflow-evidence"><h3>Run evidence</h3><div className="evidence-item"><span>Problem Ledger</span><b>{run?.ledger?.length ?? 'Non disponible'} problème(s)</b></div><div className="evidence-item"><span>Historique itérations</span><b>{run?.iteration_history?.length ?? 'Non disponible'}</b></div><div className="evidence-item"><span>Ollama / Docker</span><b>{run?.report?.configuration?.model || 'Modèle non consigné'} · {run?.report?.execution?.execution_status || 'statut runtime non consigné'}</b></div><OllamaCallEvidence calls={summary.llm_usage?.calls || []}/><div className="evidence-item"><span>Raison d’arrêt</span><b>{summary.stop_reason || 'Non disponible'}</b></div>{run?.proposals?.length > 0 && <button className="button primary-button full-button" onClick={onOpenReview}><Code2 size={14}/> Examiner les propositions</button>}</aside>
    </div>
  </section>;
}

function OllamaCallEvidence({ calls }: { calls: any[] }) {
  return <>{calls.map((call, index) => <div className="evidence-item" key={`ollama-${index}`}><span>Ollama · {call.agent}</span><b>{call.duration_seconds == null ? call.outcome : `${call.duration_seconds}s · ${call.prompt_chars ?? 0} → ${call.response_chars ?? 0} chars`}</b></div>)}</>;
}
