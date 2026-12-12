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
  project_discovery: 'Inspection du projet', environment_preflight: 'Configuration de test', environment: 'Préparation environnement', dependencies: 'Dépendances', baseline: 'Tests de référence',
  analyze: 'Inspection', analyst: 'Analyste-Couverture', generator: 'Générateur-Tests',
  validation: 'Exécuteur Docker', critic: 'Critique-Pertinence', retry: 'Itération suivante',
  repair: 'Réparation ciblée', problem_router: 'Problem Ledger', finalize: 'Rapport final',
};

function eventState(status: string) {
  if (['started', 'running', 'waiting_provider', 'retry_wait', 'retry', 'deterministic_repair', 'truncated', 'repair_budget_adapted'].includes(status)) return 'running';
  if (status === 'partial' || status === 'completed') return 'completed';
  return status;
}

function eventLabel(event: WorkflowEvent) {
  if (event.status === 'waiting_provider') return 'Attente fournisseur';
  if (event.status === 'retry_wait') return 'Reprise fournisseur';
  if (event.status === 'retry') return 'Nouvelle tentative Docker';
  if (event.status === 'deterministic_repair') return 'Réparation déterministe';
  if (event.status === 'truncated') return 'Réponse tronquée';
  if (event.status === 'repair_budget_adapted') return 'Budget de raisonnement adapté';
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
  const launch = run?.launch_configuration || {};
  const usage = summary.llm_usage || run?.live_llm_usage || {};
  const callsList = usage.calls || [];
  const effectiveProfiles = summary.configuration?.effective_agent_profiles || launch.agent_profiles_effective || {};
  const elapsed = launch.started_at ? Math.max(0, (Date.now() - new Date(launch.started_at).getTime()) / 1000) : null;
  const workflowDuration = summary.timings?.workflow_wall_seconds ?? elapsed;
  const [selected, setSelected] = useState('analyst');
  const activeAgents = useMemo(() => agents.map(agent => {
    const event = [...steps].reverse().find(item => agent.nodes.includes(item.node));
    const callRoles: Record<string, string[]> = { analyst: ['analyst', 'analyst_repair', 'analyst_json_repair'], generator: ['generator', 'generator_repair'], critic: ['critic', 'critic_json_repair'], validation: [] };
    const calls = callsList.filter((call: any) => (callRoles[agent.id] || [agent.id]).includes(call.agent)).length;
    const trace = (run?.traces || []).find((item: any) => item.agent === agent.id);
    const toolFirst = agent.id === 'analyst' && calls === 0 && (trace?.actions || []).some((action: string) => /deterministic|without an LLM|without LLM/i.test(action));
    return { ...agent, event, trace, toolFirst, state: event ? eventState(event.status) : 'idle', calls };
  }), [steps, callsList, run?.traces]);
  const selectedAgent = activeAgents.find(agent => agent.id === selected) || activeAgents[0];
  const hasRepairLoop = steps.some(event => ['retry', 'repair'].includes(event.node));
  const toolFirstAvoidedCalls = activeAgents.filter(agent => agent.toolFirst).length;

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
            {agent.event ? <span className="agent-card-meta"><span>{typeof duration === 'number' ? `${duration.toFixed(2)} s` : 'Durée non consignée'}</span><span>{Array.isArray(callsList) ? agent.toolFirst ? '0 appel LLM · Tool-First' : `${agent.calls} appel(s) LLM` : 'Appels LLM non consignés'}</span></span> : <span className="agent-card-meta quiet">Aucune activité enregistrée</span>}
          </button>
          {index < activeAgents.length - 1 && <span className={`agent-connector ${activeAgents[index + 1].event ? 'active' : ''}`} aria-hidden="true"><i/></span>}
        </div>;
      })}
      <div className={`repair-loop ${hasRepairLoop ? 'observed' : ''}`}><span>↶</span><div><b>{hasRepairLoop ? 'Boucle de réparation observée' : 'Boucle de feedback'}</b><small>{hasRepairLoop ? `${steps.filter(event => event.node === 'retry' || event.node === 'repair').length} transition(s) enregistrée(s)` : 'S’active si le critique demande une correction'}</small></div></div>
    </div>

    <div className="workflow-summary"><div><span>ÉTAT DU RUN</span><b className={`run-status ${run?.status || 'pending'}`}>{run?.status || 'En préparation'}</b></div><div><span>RÉSULTAT FONCTIONNEL</span><b>{summary.outcome || (busy ? 'En cours' : run?.status === 'interrupted' ? 'Interrompu · reprise explicite possible' : 'Non encore évalué')}</b></div><div><span>COUVERTURE LIGNES</span><b>{summary.coverage_after != null ? `${Number(summary.coverage_after).toFixed(1)}%` : '—'}</b></div><div><span>COUVERTURE COMBINÉE</span><b>{summary.combined_coverage_after != null ? `${Number(summary.combined_coverage_after).toFixed(1)}%` : '—'}</b></div><div><span>TESTS GÉNÉRÉS</span><b>{summary.critic?.test_functions ?? '—'}</b></div><div><span>SCORE TECHNIQUE</span><b>{summary.critic?.heuristic_score ?? '—'}{summary.critic?.heuristic_score != null ? '/100' : ''}</b></div><div><span>SCORE SÉMANTIQUE</span><b>{summary.critic?.semantic_score == null ? `Non évalué · ${summary.critic?.assessment_status || 'incertain'}` : `${summary.critic.semantic_score}/100`}</b></div></div>
    {summary.error_attribution?.category && <div className="workflow-blocker"><b>Blocage avant validation comportementale · {summary.error_attribution.category}</b><span>Étape : {summary.error_attribution.phase || 'non précisée'}</span><p>{summary.error_attribution.message || summary.error}</p></div>}

    <div className="workflow-content">
      <div className="workflow-detail-column">
        <div className="agent-inspector glass-surface">
          <div className={`inspector-icon ${selectedAgent.color}`}>{selectedAgent.icon}</div>
          <div className="inspector-main"><span className="eyebrow">AGENT INSPECTOR</span><h2>{selectedAgent.label}</h2><p>{selectedAgent.role}</p>
            <div className="inspector-facts"><span>Statut<b>{selectedAgent.event ? eventLabel(selectedAgent.event) : 'Aucun événement observé'}</b></span><span>Itération<b>{selectedAgent.event?.iteration == null ? '—' : Number(selectedAgent.event.iteration) + 1}</b></span><span>Appels LLM<b>{Array.isArray(callsList) ? selectedAgent.toolFirst ? '0 · plan déterministe Tool-First' : selectedAgent.calls : 'Non consignés'}</b></span><span>Dernière action<b>{selectedAgent.event?.detail || 'Pas encore exécuté'}</b></span></div>
            {selectedAgent.event?.output_summary && <details><summary>Résultat de l’agent</summary><pre>{JSON.stringify(selectedAgent.event.output_summary, null, 2)}</pre></details>}
          </div>
        </div>
        <div className="timeline-heading"><div><span className="eyebrow">PERSISTED EVENT LOG</span><h2>Chronologie d’exécution</h2></div><span>{steps.length} événement(s)</span></div>
        <div className="timeline">{steps.map((step, index) => { const state = eventState(step.status); return <article className="timeline-row" key={`${step.node}-${step.iteration}-${index}`}><div className="timeline-track"><span className={`timeline-node ${state}`}>{state === 'running' ? <LoaderCircle size={15} className="spin"/> : state === 'completed' ? <Check size={14}/> : state === 'failed' ? <X size={14}/> : <Clock3 size={13}/>}</span>{index < steps.length - 1 && <i/>}</div><div className="timeline-card"><div><b>{nodeLabel[step.node] || step.node}</b><span className={`mini-state ${state}`}>{eventLabel(step)}</span></div><p>{step.role || step.detail || `Étape ${step.node} du graphe LangGraph.`}</p><small>{step.output_summary ? JSON.stringify(step.output_summary) : step.detail || `Itération ${step.iteration ?? 0}`}</small></div></article>; })}{!steps.length && <div className="empty-editor"><Activity size={28}/><h3>Aucune étape pour l’instant</h3><p>Lance un run pour suivre les vrais agents et leurs événements.</p></div>}</div>
      </div>
      <aside className="workflow-evidence"><h3>Run evidence</h3><div className="evidence-item"><span>Problem Ledger</span><b>{run?.ledger?.length ?? 'Non disponible'} problème(s)</b></div><div className="evidence-item"><span>Historique itérations</span><b>{run?.iteration_history?.length ?? 'Non disponible'}</b></div><div className="evidence-item"><span>Fournisseur LLM / Docker</span><b>{summary.configuration?.llm_provider || launch.provider || 'Fournisseur non consigné'} · {summary.model || launch.model || 'Modèle non consigné'} · {summary.execution?.execution_status || 'runtime non consigné'}</b></div><div className="evidence-item"><span>Budget global demandé</span><b>{launch.requested_global_max_output_tokens ?? 'Non consigné'} tokens · délai LLM {launch.timeout_seconds ?? '—'} s</b></div><div className="evidence-item"><span>Durée du workflow</span><b>{workflowDuration == null ? 'Non consignée' : `${Number(workflowDuration).toFixed(1)} s${summary.timings?.workflow_wall_seconds == null && busy ? ' · écoulée' : ''}`}</b></div><div className="evidence-item"><span>Appels LLM consignés</span><b>{usage.total ?? callsList.length} · durée {callsList.reduce((total: number, call: any) => total + (Number(call.duration_seconds) || 0), 0).toFixed(2)} s cumulées</b></div><div className="evidence-item"><span>Appels évités attestés · Tool-First</span><b>{toolFirstAvoidedCalls}</b></div>{Object.entries(effectiveProfiles).map(([role, profile]: [string, any]) => <div className="evidence-item" key={`profile-${role}`}><span>Profil effectif · {role}</span><b>{profile.model || summary.model || launch.model || '—'} · {profile.max_output_tokens ?? '—'} tokens demandés · {profile.provider || launch.provider || '—'}{profile.reasoning_effort ? ` · raisonnement ${profile.reasoning_effort}` : ''}</b></div>)}<LLMCallEvidence calls={callsList}/><div className="evidence-item"><span>Critique sémantique</span><b>{summary.critic?.semantic_score == null ? `Non évalué · ${summary.critic?.assessment_status || 'incertain'}` : `${summary.critic.semantic_score}/100 · ${summary.critic.accepted ? 'accepté' : 'non accepté'}`}</b></div><div className="evidence-item"><span>Raison d’arrêt</span><b>{summary.stop_reason || 'Non disponible'}</b></div>{run?.proposals?.length > 0 && <button className="button primary-button full-button" onClick={onOpenReview}><Code2 size={14}/> Examiner les propositions</button>}</aside>
    </div>
  </section>;
}

function LLMCallEvidence({ calls }: { calls: any[] }) {
  return <>{calls.map((call, index) => <div className="evidence-item" key={`llm-${index}`}><span>LLM · {call.agent}</span><b>{call.duration_seconds == null ? call.outcome : `${call.duration_seconds}s · ${call.prompt_tokens ?? '—'}→${call.output_tokens ?? '—'} tokens · ${call.prompt_chars ?? 0}→${call.response_chars ?? 0} chars${call.effective_output_tokens != null && call.effective_output_tokens !== call.max_output_tokens ? ` · budget effectif ${call.max_output_tokens}→${call.effective_output_tokens}` : ''}${call.reasoning_effort ? ` · raisonnement ${call.reasoning_effort}` : ''}${call.finish_reason ? ` · fin ${call.finish_reason}${call.response_truncated ? ' (tronquée)' : ''}` : ''}${call.provider_retries ? ` · ${call.provider_retries} reprise(s) fournisseur / ${call.provider_retry_wait_seconds ?? 0}s (${Object.entries(call.provider_retry_kinds || {}).map(([kind, count]) => `${count} ${kind}`).join(', ')})` : ''}${call.error_detail ? ` · erreur : ${call.error_detail}` : ''}`}</b></div>)}</>;
}
