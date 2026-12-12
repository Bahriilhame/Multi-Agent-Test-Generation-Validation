import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DiffEditor, Editor } from '@monaco-editor/react';
import {
  Activity, AlertCircle, Check, CheckCheck, ChevronDown, ChevronLeft, ChevronRight, Code2,
  Command, FileCode2, Files, Folder, History, LayoutDashboard, LoaderCircle, Play, Plus, RefreshCw,
  Search, Settings2, ShieldCheck, Square, Sun, Moon, Terminal, ThumbsDown, ThumbsUp, X, Sparkles, Database, FlaskConical,
} from 'lucide-react';
import AIWorkflowView from './components/AIWorkflowView';
import BenchmarksView from './components/BenchmarksView';

const API = 'http://127.0.0.1:8765/api';
const desktopToken = window.smarttestDesktop?.token || '';
type Proposal = { id: string; name: string; status: string; decision: string; target: string; filename: string; original_code: string; ai_generated_code?: string; proposed_code: string; code_revision?: number; edit_history?: any[]; candidate_versions?: any[]; execution_evidence?: any[]; critic_validation?: any; test_type?: string; origin?: string; manual_edit?: boolean; source_fingerprint?: string; current_fingerprint?: string; workspace_validation_stale?: boolean; };
type EventItem = { node: string; status: string; iteration?: number; detail?: string; role?: string; duration_seconds?: number; output_summary?: Record<string, unknown>; timestamp?: string; revalidation?: boolean; error_category?: string; failure_phase?: string };
type Run = { id: string; project: string; status: string; error?: string; run_dir?: string; report?: Record<string, any>; audit?: any[]; events?: EventItem[]; human_review_events?: EventItem[]; traces?: any[]; iteration_history?: any[]; ledger?: any[]; proposals?: Proposal[]; candidate_validation?: any; logs?: string; critic_responses?: string[]; source_stale?: boolean; current_project_fingerprint?: string };
type ExecutionRecord = { id: string; run_id: string; source: string; created_at: string; proposal_ids: string[]; result: Record<string, any>; artifact?: string };
type RevalidationJob = { job_id: string; test_id?: string; status: string; phase?: string; progress?: number; prompt_chars?: number; logs?: string[]; llm_error?: string; validation?: any; duration_seconds?: number; cached?: boolean; };
type FileItem = { name: string; path: string; directory: boolean; size: number };

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, { ...init, headers: { 'Content-Type': 'application/json', ...(desktopToken ? { Authorization: `Bearer ${desktopToken}` } : {}), ...(init?.headers || {}) } });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try { const data = await response.json(); message = data.detail || message; } catch { /* readable fallback */ }
    throw new Error(message);
  }
  return response.json();
}

const nodeLabel: Record<string, string> = {
  project_discovery: 'Inspection du projet', environment_preflight: 'Configuration de test', environment: 'Préparation environnement', dependencies: 'Dépendances', baseline: 'Tests de référence', analyze: 'Analyse',
  analyst: 'Analyste-Couverture', generator: 'Générateur-Tests', validation: 'Exécuteur Docker', critic: 'Critique-Pertinence',
  retry: 'Itération suivante', repair: 'Réparation ciblée', problem_router: 'Problem Ledger', finalize: 'Rapport final',
};
const statusText: Record<string, string> = { new: 'Nouveau', modified: 'Modifié', deleted: 'Supprimé', unchanged: 'Inchangé', pending: 'En attente', accepted: 'Accepté', rejected: 'Refusé', manual: 'Édition manuelle', applied: 'Appliqué', passed: 'Réussi', failed: 'Échoué' };

function testTypeLabel(value?: string) {
  if (value === 'unit') return 'Unitaire';
  if (value === 'integration') return 'Intégration';
  return 'Type non classé';
}

function proposalIsHumanModified(proposal?: Proposal | null) {
  return Boolean(proposal?.manual_edit || (proposal?.ai_generated_code != null && proposal.proposed_code !== proposal.ai_generated_code));
}

function auditActionLabel(action: string) {
  const labels: Record<string, string> = { proposal_edit_saved: 'Code enregistré', proposal_reset: 'Code restauré', proposal_preview_finished: 'Test exécuté', proposal_critic_revalidated: 'Pertinence revalidée', proposal_decided: 'Décision', candidate_validation_finished: 'Validation du candidat global', apply_completed: 'Tests appliqués au projet', proposal_revalidation_started: 'Revalidation démarrée', proposal_revalidation_progress: 'Contrôles déterministes terminés', critic_revalidation_started: 'Critique-Pertinence en cours', proposal_revalidation_llm_unavailable: 'Fournisseur LLM indisponible · revue humaine requise', proposal_revalidation_cancelled: 'Revalidation annulée', proposal_human_relevance_confirmed: 'Pertinence confirmée par un humain', proposal_revalidation_finished: 'Revalidation terminée', proposal_revalidation_failed: 'Revalidation échouée', proposal_revalidation_stale: 'Réponse périmée ignorée' };
  return labels[action] || action;
}

function workflowEventStatus(status: string) {
  if (['started', 'running', 'waiting_provider', 'retry_wait', 'retry', 'deterministic_repair', 'truncated', 'repair_budget_adapted'].includes(status)) return 'running';
  if (status === 'partial' || status === 'completed') return 'completed';
  return status;
}

function workflowEventLabel(event: EventItem) {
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

function EventRows({ events, human = false }: { events: EventItem[]; human?: boolean }) {
  return <>{[...events].reverse().map((event, index) => <div className="event-row" key={`${event.timestamp}-${index}`}><span className={`event-mark ${event.status}`}/><time>{event.timestamp ? new Date(event.timestamp).toLocaleTimeString() : '--:--'}</time><b>{human ? 'Human-in-the-Loop' : nodeLabel[event.node] || event.node}</b><span>{human ? event.detail || event.status : event.error_category ? `Blocage infrastructure · ${event.error_category} · ${event.failure_phase || event.node} · ${event.detail || event.status}` : event.revalidation && Array.isArray(event.output_summary?.logs) ? (event.output_summary.logs as string[]).join(' · ') : event.detail || event.output_summary?.execution_status as string || event.status}</span></div>)}</>;
}

function normalizedCaseName(value: string) { return value.split('[')[0].split('::').pop() || value; }

function matchingExecution(run: Run | null, proposal?: Proposal | null, records: ExecutionRecord[] = []) {
  if (!run || !proposal) return null;
  const name = proposal.name || proposal.id.split('::').pop() || proposal.id;
  const exactPreview = [...records].filter(record => record.proposal_ids.includes(proposal.id)
    && record.result?.preview_code_fingerprints?.[proposal.id] === proposal.current_fingerprint
    && (record.result?.preview_code_revisions?.[proposal.id] ?? 0) === (proposal.code_revision || 0))
    .sort((left, right) => right.created_at.localeCompare(left.created_at));
  for (const record of exactPreview) {
    const test = (record.result?.test_cases || []).find((item: any) => item.generated && normalizedCaseName(item.name || '') === name);
    if (test) return { passed: test.status === 'passed', test, record, source: record.source };
  }
  const report = run.report || {};
  const critic = report.critic || {};
  const execution = report.execution || {};
  if (run.status === 'completed' && critic.accepted === true && execution.exit_code === 0) {
    const passed = new Set([...(critic.generated_passed_tests || []), ...(execution.generated_passed_tests || [])].map(normalizedCaseName));
    const failed = new Set([...(critic.generated_failed_tests || []), ...(execution.generated_failed_tests || [])].map(normalizedCaseName));
    if (passed.has(name) && !failed.has(name)) return { passed: true, test: { name, status: 'passed' }, record: null, source: 'workflow' };
  }
  return null;
}

function hasCurrentRelevance(run: Run | null, proposal?: Proposal | null) {
  if (!run || !proposal || run.source_stale || proposal.workspace_validation_stale) return false;
  const validation = proposal.critic_validation || {};
  const revision = proposal.code_revision || 0;
  if (validation.accepted === true && validation.revision === revision && validation.fingerprint === proposal.current_fingerprint) return true;
  const generatedUnchanged = proposal.proposed_code === (proposal.ai_generated_code ?? proposal.proposed_code) && !proposal.manual_edit;
  const critic = run.report?.critic || {};
  const execution = run.report?.execution || {};
  const passed = new Set([...(critic.generated_passed_tests || []), ...(execution.generated_passed_tests || [])].map(normalizedCaseName));
  return generatedUnchanged && run.status === 'completed' && critic.accepted === true && execution.exit_code === 0 && passed.has(proposal.name);
}

function proposalHasPassingEvidence(run: Run | null, proposal?: Proposal | null, records: ExecutionRecord[] = []) {
  return Boolean(matchingExecution(run, proposal, records)?.passed && hasCurrentRelevance(run, proposal));
}

function executionIsStale(record: ExecutionRecord, proposals: Proposal[]) {
  return record.proposal_ids.some(id => {
    const proposal = proposals.find(item => item.id === id);
    const fingerprints = record.result?.preview_code_fingerprints || {};
    const revisions = record.result?.preview_code_revisions || {};
    return Boolean(proposal && fingerprints[id] && (fingerprints[id] !== proposal.current_fingerprint || (revisions[id] ?? 0) !== (proposal.code_revision || 0)));
  });
}

function candidateValidationMatches(run: Run | null, proposals: Proposal[], requirePassed = true) {
  if (run?.source_stale) return false;
  const current = (run?.candidate_validation || {}) as any;
  const accepted = proposals.filter(item => item.decision === 'accepted' && !['unchanged', 'applied', 'deleted'].includes(item.status)).sort((a, b) => a.id.localeCompare(b.id));
  if (!accepted.length || (requirePassed && (current.status !== 'passed' || current.accepted !== true)) || (!requirePassed && !['passed', 'failed'].includes(current.status))) return false;
  const ids = [...(current.proposal_ids || [])].sort();
  if (ids.length !== accepted.length || ids.some((id: string, index: number) => id !== accepted[index].id)) return false;
  const manifest = [...(current.manifest || [])].sort((a: any, b: any) => a.id.localeCompare(b.id));
  return manifest.length === accepted.length && accepted.every((proposal, index) => {
    const row = manifest[index];
    return row.id === proposal.id && row.code_fingerprint === proposal.current_fingerprint
      && row.code_revision === (proposal.code_revision || 0) && row.target === proposal.target;
  });
}

function proposalReviewMessage(run: Run | null, proposal: Proposal, records: ExecutionRecord[]) {
  if (proposal.status === 'applied') return `Appliqué dans ${proposal.target}. Consulte la vérification Docker enregistrée après Apply.`;
  if (proposal.status === 'deleted') return 'Suppression proposée : confirmation individuelle requise avant validation groupée.';
  const execution = matchingExecution(run, proposal, records);
  if (!execution) return 'Aucune preuve Docker valide pour cette version. Action : Run Test.';
  if (!execution.passed) return `Dernière preuve Docker : ${execution.test?.status || 'échec'}. Action : corriger ou exécuter cette version de nouveau.`;
  if (!hasCurrentRelevance(run, proposal)) return 'Cette version a réussi indépendamment des autres tests. Action : Revalidate relevance avant Accept.';
  const validation = proposal.critic_validation || {};
  if (validation.accepted === true && validation.revision === (proposal.code_revision || 0) && validation.fingerprint === proposal.current_fingerprint) {
    return String(validation.method || '').includes('human')
      ? 'Docker a réussi et la pertinence a été confirmée explicitement par un humain pour cette version.'
      : 'Docker et la pertinence ont été validés individuellement pour cette version.';
  }
  if (!proposalIsHumanModified(proposal)) return 'Docker a réussi; pertinence héritée du Critique global du run initial (pas de revalidation individuelle).';
  if (proposal.decision === 'accepted') return 'Test validé individuellement et accepté. La validation groupée exacte reste requise avant Apply.';
  if (proposal.decision === 'rejected') return 'Test refusé. La preuve conservée permet de le réexaminer sans relancer pytest.';
  return 'Docker et Critique valident cette version. Action : Accept ou Reject.';
}

function reviewAction(run: Run | null, proposal: Proposal, records: ExecutionRecord[]) {
  if (proposal.status === 'applied') return 'Appliqué';
  if (proposal.decision === 'rejected') return 'Refusé';
  const execution = matchingExecution(run, proposal, records);
  if (!execution?.passed) return execution ? 'Échec · exécuter à nouveau' : 'À exécuter';
  if (!hasCurrentRelevance(run, proposal)) return 'À revalider';
  if (proposal.decision === 'accepted') return 'Accepté · validation groupée requise';
  return 'Prêt à accepter';
}

function deduplicateCases(cases: any[]) {
  const seen = new Set<string>();
  return cases.filter(test => {
    // Pytest/JUnit ids vary between retries; identify repeated outcomes by the
    // stable case identity and evidence instead of the transport id.
    const signature = JSON.stringify([
      test.classname || '', test.file || '', test.name || '', test.status || '',
      Boolean(test.generated), test.message || '',
    ]);
    if (seen.has(signature)) return false;
    seen.add(signature);
    return true;
  });
}

function App() {
  const [repoRoot, setRepoRoot] = useState('');
  const [project, setProject] = useState('');
  const [runId, setRunId] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [history, setHistory] = useState<any[]>([]);
  const [files, setFiles] = useState<FileItem[]>([]);
  const [folderPath, setFolderPath] = useState('');
  const [openedFile, setOpenedFile] = useState<{ path: string; content: string; fingerprint: string } | null>(null);
  const [workspaceDraft, setWorkspaceDraft] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [edited, setEdited] = useState('');
  const [editingEnabled, setEditingEnabled] = useState(false);
  const [view, setView] = useState<'dashboard' | 'review' | 'workflow' | 'history' | 'explorer' | 'executions' | 'coverage' | 'projects' | 'settings' | 'benchmarks'>('dashboard');
  const [themeMode, setThemeMode] = useState<'light' | 'dark' | 'system'>(() => {
    const saved = localStorage.getItem('smarttest-theme');
    return saved === 'light' || saved === 'system' ? saved : 'dark';
  });
  const [systemDark, setSystemDark] = useState(() => window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? true);
  const theme = themeMode === 'system' ? (systemDark ? 'dark' : 'light') : themeMode;
  const [backendStatus, setBackendStatus] = useState<'checking' | 'ready' | 'offline'>('checking');
  const [panel, setPanel] = useState<'terminal' | 'events' | 'critic' | 'results'>('terminal');
  const [panelOpen, setPanelOpen] = useState(false);
  const [sidePanelOpen, setSidePanelOpen] = useState(true);
  const [query, setQuery] = useState('');
  const [iterations, setIterations] = useState(2);
  const [repairs, setRepairs] = useState(2);
  const [timeoutSeconds, setTimeoutSeconds] = useState(180);
  const [model, setModel] = useState('qwen2.5-coder:7b');
  const [llmProvider, setLlmProvider] = useState<'ollama' | 'openai-compatible'>('ollama');
  const [llmBaseUrl, setLlmBaseUrl] = useState('http://localhost:11434');
  const [llmApiKey, setLlmApiKey] = useState('');
  const [llmCredentialConfigured, setLlmCredentialConfigured] = useState(false);
  const [llmTemperature, setLlmTemperature] = useState(0);
  const [llmTopP, setLlmTopP] = useState<number | ''>('');
  const [llmMaxTokens, setLlmMaxTokens] = useState(512);
  const [llmTimeout, setLlmTimeout] = useState(180);
  const [llmRpmLimit, setLlmRpmLimit] = useState<number | ''>('');
  const [llmTpmLimit, setLlmTpmLimit] = useState<number | ''>('');
  const [llmConnection, setLlmConnection] = useState('');
  const [agentProfilesJson, setAgentProfilesJson] = useState(() => localStorage.getItem('smarttest-agent-profiles') || '{}');
  const [benchmarkContext, setBenchmarkContext] = useState<any>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<any>(null);
  const [revalidationJob, setRevalidationJob] = useState<RevalidationJob | null>(null);
  const [executionResults, setExecutionResults] = useState<ExecutionRecord[]>([]);
  const [selectedExecutionId, setSelectedExecutionId] = useState<string | null>(null);
  const [cloneUrl, setCloneUrl] = useState('');
  const [cloneBusy, setCloneBusy] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);
  const [commandQuery, setCommandQuery] = useState('');
  const [activeTab, setActiveTab] = useState<'diff' | 'file'>('diff');
  const socketRef = useRef<WebSocket | null>(null);
  const editorRef = useRef<any>(null);
  const autoOpenReviewForRun = useRef(false);
  const initialRunRestore = useRef(false);

  function navigate(next: typeof view) {
    autoOpenReviewForRun.current = false;
    setView(next);
    if (next === 'workflow') setSidePanelOpen(false);
  }

  useEffect(() => { localStorage.setItem('smarttest-theme', themeMode); }, [themeMode]);
  useEffect(() => { localStorage.setItem('smarttest-agent-profiles', agentProfilesJson); }, [agentProfilesJson]);
  useEffect(() => {
    api<any>('/settings/llm').then(settings => {
      setLlmProvider(settings.provider); setModel(settings.model); setLlmBaseUrl(settings.base_url);
      setLlmTemperature(settings.temperature); setLlmTopP(settings.top_p ?? '');
      setLlmMaxTokens(settings.max_output_tokens); setLlmCredentialConfigured(Boolean(settings.credential_configured));
      setLlmTimeout(settings.timeout_seconds); setLlmRpmLimit(settings.rpm_limit ?? ''); setLlmTpmLimit(settings.tpm_limit ?? '');
    }).catch(() => undefined);
  }, []);
  useEffect(() => {
    const media = window.matchMedia?.('(prefers-color-scheme: dark)');
    if (!media) return;
    const update = () => setSystemDark(media.matches);
    media.addEventListener?.('change', update);
    return () => media.removeEventListener?.('change', update);
  }, []);

  const refreshHistory = useCallback(async () => {
    try {
      const rows = await api<any[]>('/runs');
      setHistory(rows);
      const restoreOnStartup = !initialRunRestore.current;
      initialRunRestore.current = true;
      if (restoreOnStartup && !runId) {
        const current = rows.find(item => ['running', 'queued', 'pending'].includes(String(item.status).toLowerCase()));
        if (current) {
          setRunId(current.id); setProject(current.project); setView('workflow'); setSidePanelOpen(false); setBusy(true);
        }
      }
    } catch (e) { setError((e as Error).message); }
  }, [runId]);
  const refreshRun = useCallback(async (id: string) => {
    try {
      const data = await api<Run>(`/runs/${id}`); setRun(data);
      if (data.proposals?.length && !selectedId) {
        const first = data.proposals.find(item => item.status !== 'unchanged') || data.proposals[0];
        if (first) { setSelectedId(first.id); setEdited(first.proposed_code); }
      }
      if (['completed', 'failed', 'cancelled', 'interrupted'].includes(data.status)) {
        setBusy(false);
        if (autoOpenReviewForRun.current) {
          autoOpenReviewForRun.current = false;
          if (data.proposals?.length) setView('review');
        }
        refreshHistory();
      }
    } catch (e) { setError((e as Error).message); }
  }, [refreshHistory, selectedId]);

  useEffect(() => {
    api<{ repo_root: string }>('/health').then(result => { setBackendStatus('ready'); setRepoRoot(result.repo_root); if (!project) setProject(result.repo_root); }).catch(e => { setBackendStatus('offline'); setError(`Backend indisponible: ${(e as Error).message}`); });
    refreshHistory();
  }, [refreshHistory]);

  useEffect(() => {
    if (!runId) return;
    if (run?.id === runId && ['completed', 'failed', 'cancelled', 'interrupted'].includes(run.status)) return;
    refreshRun(runId);
    const timer = window.setInterval(() => refreshRun(runId), 1400);
    const ws = new WebSocket(`ws://127.0.0.1:8765/api/runs/${runId}/stream${desktopToken ? `?token=${encodeURIComponent(desktopToken)}` : ''}`); socketRef.current = ws;
    ws.onmessage = event => { try { const msg = JSON.parse(event.data); if (msg.type === 'complete') refreshRun(runId); } catch { /* ignore malformed transient messages */ } };
    ws.onerror = () => { /* REST polling remains authoritative */ };
    return () => { window.clearInterval(timer); ws.close(); socketRef.current = null; };
  }, [runId, run?.id, run?.status, refreshRun]);

  useEffect(() => {
    if (!runId || !revalidationJob?.job_id || !['queued', 'running'].includes(revalidationJob.status)) return;
    let active = true;
    const poll = async () => {
      try {
        const job = await api<RevalidationJob>(`/runs/${runId}/revalidations/${revalidationJob.job_id}`);
        if (!active) return;
        setRevalidationJob(job);
        await refreshRun(runId);
        if (!['queued', 'running'].includes(job.status)) refreshHistory();
      } catch (e) { if (active) setError(`Revalidation: ${(e as Error).message}`); }
    };
    const timer = window.setInterval(poll, 800);
    poll();
    return () => { active = false; window.clearInterval(timer); };
  }, [runId, revalidationJob?.job_id, revalidationJob?.status, refreshRun, refreshHistory]);

  useEffect(() => {
    if (!project || !['explorer', 'review'].includes(view)) return;
    api<FileItem[]>(`/files?project=${encodeURIComponent(project)}&path=${encodeURIComponent(folderPath)}`).then(setFiles).catch(() => setFiles([]));
  }, [project, view, folderPath]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === 'p') { event.preventDefault(); setCommandOpen(true); }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'j') { event.preventDefault(); setPanelOpen(v => !v); }
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && view === 'review' && runId) { event.preventDefault(); applyAccepted(); }
      if (event.key === 'Escape') setCommandOpen(false);
    };
    window.addEventListener('keydown', onKey); return () => window.removeEventListener('keydown', onKey);
  });

  const proposalList = run?.proposals || [];
  const selected = proposalList.find(item => item.id === selectedId) || null;
  const filtered = useMemo(() => proposalList.filter(item => `${item.name} ${item.target} ${item.status}`.toLowerCase().includes(query.toLowerCase())), [proposalList, query]);
  const activeEvents = run?.events || [];
  const currentSteps = useMemo(() => {
    const steps = new Map<string, EventItem>();
    for (const event of activeEvents) steps.set(`${event.node}:${event.iteration || 0}`, event);
    return [...steps.values()];
  }, [activeEvents]);
  const latestApplyEvent = [...(run?.audit || [])].reverse().find((event: any) => event.action === 'apply_completed') || null;
  const currentCandidateValidation = candidateValidationMatches(run, proposalList, false) ? run?.candidate_validation : null;
  const acceptedProposalCount = proposalList.filter(item => item.decision === 'accepted' && !['unchanged', 'deleted'].includes(item.status)).length;
  const appliedProposalCount = proposalList.filter(item => item.status === 'applied').length;

  async function createRun() {
    setError(''); setNotice(''); setBusy(true); setRun(null); setRunId(null); setSelectedId(null); setPreview(null); autoOpenReviewForRun.current = true;
    try {
      const agent_profiles = JSON.parse(agentProfilesJson || '{}');
      if (!agent_profiles || Array.isArray(agent_profiles) || typeof agent_profiles !== 'object') throw new Error('Les profils doivent être un objet JSON indexé par rôle d’agent.');
      await saveLlmSettings();
      const created = await api<{ run_id: string }>('/runs', { method: 'POST', body: JSON.stringify({ project, model, iterations, repair_attempts: repairs, timeout: timeoutSeconds, llm_timeout: llmTimeout, agent_profiles }) });
      setRunId(created.run_id); setView('workflow'); setSidePanelOpen(false); setPanel('events'); setPanelOpen(true); setNotice(`Run ${created.run_id} démarré sur les agents réels.`); refreshHistory();
    } catch (e) { autoOpenReviewForRun.current = false; setBusy(false); setError((e as Error).message); }
  }
  async function saveLlmSettings() {
    const result = await api<any>('/settings/llm', { method: 'PUT', body: JSON.stringify({
      provider: llmProvider, model, base_url: llmBaseUrl, temperature: llmTemperature,
      top_p: llmTopP === '' ? null : Number(llmTopP), timeout_seconds: llmTimeout, max_output_tokens: llmMaxTokens,
      rpm_limit: llmRpmLimit === '' ? null : Number(llmRpmLimit), tpm_limit: llmTpmLimit === '' ? null : Number(llmTpmLimit),
    }) });
    setLlmCredentialConfigured(Boolean(result.credential_configured)); setNotice('Configuration LLM enregistrée côté backend.');
  }
  async function saveLlmCredential() {
    if (!llmApiKey) throw new Error('Saisissez une clé API avant de l’enregistrer.');
    await api('/settings/llm/credential', { method: 'PUT', body: JSON.stringify({ api_key: llmApiKey }) });
    setLlmApiKey(''); setLlmCredentialConfigured(true); setNotice('Clé enregistrée dans le coffre sécurisé du système.');
  }
  async function deleteLlmCredential() {
    await api('/settings/llm/credential/delete', { method: 'POST' });
    setLlmCredentialConfigured(false); setLlmApiKey(''); setNotice('Clé retirée du coffre sécurisé du système.');
  }
  async function checkLlmConnection() {
    await saveLlmSettings();
    const result = await api<any>('/settings/llm/test-connection', { method: 'POST' });
    setLlmConnection(`Connecté · ${result.provider} · ${result.model}`);
  }
  async function openLocalProject() {
    try {
      const path = await window.smarttestDesktop?.selectProject?.();
      if (!path) return;
      const opened = await api<{ path: string }>('/projects/local', { method: 'POST', body: JSON.stringify({ path }) });
      setProject(opened.path); setFolderPath(''); setOpenedFile(null); setNotice(`Projet local chargé : ${opened.path}`); setError(''); navigate('dashboard');
    } catch (e) { setError((e as Error).message); }
  }
  async function cloneGitHubProject() {
    setCloneBusy(true); setError(''); setNotice('');
    try {
      const cloned = await api<{ name: string; path: string }>('/projects/clone', { method: 'POST', body: JSON.stringify({ url: cloneUrl }) });
      setProject(cloned.path); setCloneUrl(''); setFolderPath(''); setOpenedFile(null); setNotice(`Dépôt ${cloned.name} cloné et chargé.`); navigate('dashboard');
    } catch (e) { setError((e as Error).message); }
    finally { setCloneBusy(false); }
  }
  async function loadRun(id: string) { autoOpenReviewForRun.current = false; setError(''); setSelectedId(null); setPreview(null); setRunId(id); setBusy(false); const [data, saved] = await Promise.all([api<Run>(`/runs/${id}`), api<ExecutionRecord[]>(`/runs/${id}/execution-results`)]); setRun(data); setProject(data.project); setExecutionResults(saved); setSelectedExecutionId(saved[0]?.id || null); const next = data.proposals?.length ? 'review' : 'workflow'; setView(next); if (next === 'workflow') setSidePanelOpen(false); }
  async function loadExecutionResults(id = runId) {
    if (!id) { setError('Sélectionnez un run pour consulter ses résultats.'); return; }
    try {
      const [data, saved] = await Promise.all([api<Run>(`/runs/${id}`), api<ExecutionRecord[]>(`/runs/${id}/execution-results`)]);
      setRunId(id); setRun(data); setProject(data.project); setExecutionResults(saved);
      setSelectedExecutionId(current => saved.some(item => item.id === current) ? current : saved[0]?.id || null);
      setPreview(null); navigate('executions');
    } catch (e) { setError((e as Error).message); }
  }
  async function decide(id: string, decision: string) {
    if (!runId) return;
    try {
      const body: any = { decision };
      if (id === selectedId && edited !== selected?.proposed_code) body.code = edited;
      if (body.code) { await api(`/runs/${runId}/proposals/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify({ code: body.code }) }); body.code = undefined; }
      await api(`/runs/${runId}/proposals/${encodeURIComponent(id)}/decision`, { method: 'POST', body: JSON.stringify(body) });
      await refreshRun(runId); setNotice(`${id}: ${statusText[decision] || decision}. Les fichiers workspace restent inchangés jusqu’à Apply.`);
    } catch (e) { setError((e as Error).message); }
  }
  async function decideAll(decision: string) {
    const candidates = proposalList.filter(item => !['unchanged', 'applied'].includes(item.status) && item.decision !== decision);
    const eligible = decision === 'accepted'
      ? candidates.filter(item => item.status !== 'deleted' && !(item.id === selectedId && edited !== item.proposed_code) && proposalHasPassingEvidence(run, item, executionResults))
      : candidates;
    for (const item of eligible) await decide(item.id, decision);
    const skipped = candidates.length - eligible.length;
    setNotice(decision === 'accepted'
      ? `${eligible.length} test(s) accepté(s) individuellement; ${skipped} ignoré(s) car preuve Docker/Critic manquante, échec, suppression ou modification non enregistrée.`
      : `${eligible.length} proposition(s) refusée(s).`);
  }
  async function applyTests() {
    if (!runId) return;
    const accepted = proposalList.filter(item => item.decision === 'accepted' && !['unchanged', 'applied', 'deleted'].includes(item.status));
    if (!accepted.length) { setError('Aucun test accepté et non appliqué à appliquer.'); return; }
    setBusy(true); setError('');
    try {
      const result = await api<any>(`/runs/${runId}/apply`, { method: 'POST' });
      const applied = result.applied_tests || [];
      const summary = applied.map((item: any) => `${item.origin === 'human_modified' ? 'Human Modified' : 'AI Generated'} · ${item.test_type || 'unclassified'} · v${item.code_revision ?? 0} · ${item.name} → ${item.destination}: ${item.status}`).join(' · ');
      const verification = result.verification || {};
      setNotice(`Apply ${result.status}: ${summary || `${result.tests?.length || 0} test(s)`}. Vérification Docker réelle: ${verification.status || 'indisponible'} · ${verification.passed ?? '—'} réussi(s), ${verification.failed ?? '—'} échec(s).`);
      const saved = await api<ExecutionRecord[]>(`/runs/${runId}/execution-results`);
      setExecutionResults(saved);
      setSelectedExecutionId(verification.result_id || null);
      setPreview(verification.result_id ? saved.find(item => item.id === verification.result_id)?.result || null : null);
      setPanel('results'); setPanelOpen(true);
      await refreshRun(runId);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  async function runPreview(all = false) {
    if (!runId) return;
    setBusy(true); setError(''); setPreview(null);
    try { const body: Record<string, unknown> = { test_ids: all ? proposalList.filter(p => p.decision !== 'rejected').map(p => p.id) : [selectedId] }; const data = await api<any>(`/runs/${runId}/preview`, { method: 'POST', body: JSON.stringify(body) }); setPreview(data); setPanel('results'); setPanelOpen(true); const saved = await api<ExecutionRecord[]>(`/runs/${runId}/execution-results`); setExecutionResults(saved); setSelectedExecutionId(data.id); await refreshRun(runId); setNotice('Résultat pytest enregistré dans l’historique de ce run.'); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  async function validateAcceptedCandidate() {
    if (!runId) return;
    setBusy(true); setError(''); setPreview(null);
    try {
      const data = await api<any>(`/runs/${runId}/candidate-validation`, { method: 'POST' });
      setPreview(data.execution || null);
      const saved = await api<ExecutionRecord[]>(`/runs/${runId}/execution-results`);
      setExecutionResults(saved);
      setSelectedExecutionId(data.execution?.id || null);
      await refreshRun(runId);
      setNotice(data.status === 'passed' ? `Candidat groupé validé · technique ${data.candidate_technical_score ?? 'n/a'} · sémantique ${data.candidate_semantic_score ?? 'n/a'} · global ${data.candidate_score ?? 'n/a'}.` : 'Validation groupée échouée; consulte les résultats pytest avant Apply.');
      return data;
    } catch (e) { setError((e as Error).message); return null; }
    finally { setBusy(false); }
  }
  async function saveSelectedEdit() { if (!runId || !selected) return; setBusy(true); setError(''); try { const saved = await api<Proposal>(`/runs/${runId}/proposals/${encodeURIComponent(selected.id)}`, { method: 'PUT', body: JSON.stringify({ code: edited }) }); setEdited(saved.proposed_code); await refreshRun(runId); setPreview(null); setNotice(`Version ${saved.code_revision} enregistrée. Les anciennes validations sont invalidées.`); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  async function resetSelectedEdit() { if (!runId || !selected) return; setBusy(true); setError(''); try { const saved = await api<Proposal>(`/runs/${runId}/proposals/${encodeURIComponent(selected.id)}/reset`, { method: 'POST' }); setEdited(saved.proposed_code); await refreshRun(runId); setPreview(null); setEditingEnabled(false); setNotice('Code restauré depuis la version originale générée.'); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  async function revalidateSelected(retry = false) { if (!runId || !selected) return; setError(''); try { const job = await api<RevalidationJob>(`/runs/${runId}/proposals/${encodeURIComponent(selected.id)}/revalidate${retry ? '?retry=true' : ''}`, { method: 'POST' }); setRevalidationJob(job); setPanel('critic'); setPanelOpen(true); setNotice(job.cached ? 'Validation sémantique existante réutilisée.' : retry ? 'Nouvelle tentative de Critique-Pertinence démarrée.' : 'Critique-Pertinence examine cette version en arrière-plan.'); } catch (e) { setError((e as Error).message); } }
  async function cancelRevalidation() { if (!runId || !revalidationJob) return; try { const job = await api<RevalidationJob>(`/runs/${runId}/revalidations/${revalidationJob.job_id}/cancel`, { method: 'POST' }); setRevalidationJob(job); await refreshRun(runId); } catch (e) { setError((e as Error).message); } }
  async function confirmHumanRelevance() { if (!runId || !revalidationJob) return; try { const job = await api<RevalidationJob>(`/runs/${runId}/revalidations/${revalidationJob.job_id}/human-validation`, { method: 'POST', body: JSON.stringify({ note: 'Pertinence confirmée manuellement dans Diff Review.' }) }); setRevalidationJob(job); await refreshRun(runId); setNotice('Pertinence confirmée par revue humaine; la preuve Docker reste obligatoire.'); } catch (e) { setError((e as Error).message); } }
  async function applyAccepted() {
    if (!runId) return;
    if (!proposalList.some(item => item.decision === 'accepted' && !['unchanged', 'applied', 'deleted'].includes(item.status))) { setError('Accepte au moins un test éligible avant Apply.'); return; }
    if (!candidateValidationMatches(run, proposalList)) {
      setNotice('Candidat modifié ou non validé · validation Docker groupée automatique avant Apply.');
      const validation = await validateAcceptedCandidate();
      if (!validation || validation.status !== 'passed') return;
    }
    await applyTests();
  }
  async function openFile(file: FileItem) {
    if (openedFile && workspaceDraft !== openedFile.content && !window.confirm('Les modifications du fichier ne sont pas enregistrées. Continuer sans les enregistrer ?')) return;
    if (file.directory) { setFolderPath(file.path); setOpenedFile(null); return; }
    try { const data = await api<{ path: string; content: string; fingerprint: string }>(`/file?project=${encodeURIComponent(project)}&path=${encodeURIComponent(file.path)}`); setOpenedFile(data); setWorkspaceDraft(data.content); setActiveTab('file'); navigate('explorer'); }
    catch (e) { setError((e as Error).message); }
  }
  async function saveWorkspaceFile() {
    if (!openedFile) return;
    try {
      const saved = await api<{ path: string; fingerprint: string; changed: boolean; source_stale_runs: string[] }>('/file', {
        method: 'PUT', body: JSON.stringify({ project, path: openedFile.path, content: workspaceDraft, expected_fingerprint: (openedFile as any).fingerprint }),
      });
      const updated = { ...openedFile, content: workspaceDraft, fingerprint: saved.fingerprint };
      setOpenedFile(updated); setWorkspaceDraft(updated.content); setFiles(current => current.map(item => item.path === updated.path ? { ...item, size: new Blob([updated.content]).size } : item));
      setNotice(saved.changed ? `Modifications enregistrées dans ${saved.path}. Les validations précédentes sont historiques; relancez le workflow pour établir une baseline à jour.` : 'Aucun changement à enregistrer.');
      if (runId && run?.project === project && saved.changed) await refreshRun(runId);
    } catch (e) { setError((e as Error).message); }
  }
  function discardWorkspaceChanges() { if (openedFile) setWorkspaceDraft(openedFile.content); }
  async function cancelRun() { if (!runId) return; try { await api(`/runs/${runId}/cancel`, { method: 'POST' }); setBusy(false); await refreshRun(runId); } catch (e) { setError((e as Error).message); } }

  const commands = [
    { label: 'Démarrer un run', action: createRun }, { label: 'Ouvrir la revue des tests', action: () => navigate('review') },
    { label: 'Accepter le test sélectionné', action: () => selected && decide(selected.id, 'accepted') },
    { label: 'Refuser le test sélectionné', action: () => selected && decide(selected.id, 'rejected') },
    { label: 'Exécuter la preview Docker', action: () => runPreview(false) }, { label: 'Appliquer les tests acceptés', action: applyAccepted },
    { label: 'Afficher le workflow', action: () => navigate('workflow') }, { label: 'Afficher la couverture', action: () => navigate('coverage') },
    { label: 'Ouvrir les paramètres', action: () => navigate('settings') }, { label: 'Afficher l’historique', action: () => navigate('history') },
    { label: 'Afficher/masquer le panneau inférieur', action: () => setPanelOpen(v => !v) },
  ].filter(item => item.label.toLowerCase().includes(commandQuery.toLowerCase()));

  return <div className={`app-shell ${theme === 'light' ? 'theme-light' : ''}`}>
    <header className="titlebar">
      <button className="brand brand-button" onClick={() => navigate('dashboard')} aria-label="SmartTest-AI accueil"><BrandMark/><span>SmartTest<span className="brand-accent">.AI</span></span><span className="desktop-tag">DESKTOP</span></button>
        <div className="top-tabs"><button className={view === 'dashboard' ? 'top-tab active' : 'top-tab'} onClick={() => navigate('dashboard')}>Workspace</button><button className={view === 'workflow' ? 'top-tab active' : 'top-tab'} onClick={() => navigate('workflow')}>Workflow</button><button className={view === 'review' ? 'top-tab active' : 'top-tab'} onClick={() => navigate('review')}>Test Review</button></div>
      <div className="system-status" aria-label="État des services"><span className={`service-chip ${backendStatus}`}><i/>{backendStatus === 'ready' ? 'Backend prêt' : backendStatus === 'offline' ? 'Backend hors ligne' : 'Backend…'}</span><span className="service-chip unknown" title="La connexion au fournisseur LLM se vérifie depuis les paramètres."><i/>LLM · non vérifié</span><span className="service-chip unknown" title="Docker n’est contrôlé qu’au démarrage d’un workflow ou d’une preview."><i/>Docker · à vérifier</span></div>
      <button className="command-trigger" onClick={() => setCommandOpen(true)}><Search size={14}/> Rechercher une commande <kbd>Ctrl ⇧ P</kbd></button>
      <button className="icon-button theme-toggle" title={`Thème actuel : ${themeMode}. Cliquer pour basculer clair/sombre.`} aria-label={theme === 'dark' ? 'Passer au thème clair' : 'Passer au thème sombre'} onClick={() => setThemeMode(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? <Sun size={16}/> : <Moon size={16}/>}</button>
      <button className="icon-button" title="Paramètres" aria-label="Paramètres" onClick={() => navigate('settings')}><Settings2 size={16}/></button>
    </header>
    <div className="work-area">
      <nav className="activity-bar" aria-label="Navigation">
        <button title="Overview" aria-label="Overview" className={view === 'dashboard' ? 'activity active' : 'activity'} onClick={() => navigate('dashboard')}><LayoutDashboard size={19}/></button>
        <button title="Projects" aria-label="Projects" className={view === 'projects' ? 'activity active' : 'activity'} onClick={() => navigate('projects')}><Folder size={19}/></button>
        <button title="Workspace explorer" aria-label="Workspace explorer" className={view === 'explorer' ? 'activity active' : 'activity'} onClick={() => navigate('explorer')}><Files size={19}/></button>
        <button title="Test Review" className={view === 'review' ? 'activity active' : 'activity'} onClick={() => navigate('review')}><Code2 size={19}/>{proposalList.filter(p => p.decision === 'pending' && p.status !== 'unchanged').length > 0 && <i/>}</button>
        <button title="AI Workflow" aria-label="AI Workflow" className={view === 'workflow' ? 'activity active' : 'activity'} onClick={() => navigate('workflow')}><Activity size={19}/></button>
        <button title="Test Execution Results" aria-label="Test Results" className={view === 'executions' ? 'activity active' : 'activity'} onClick={() => loadExecutionResults()}><CheckCheck size={19}/></button>
        <button title="Coverage Analytics" aria-label="Coverage Analytics" className={view === 'coverage' ? 'activity active' : 'activity'} onClick={() => navigate('coverage')}><Activity size={19}/></button>
        <button title="Historique des runs" aria-label="History" className={view === 'history' ? 'activity active' : 'activity'} onClick={() => { navigate('history'); refreshHistory(); }}><History size={19}/></button>
        <button title="Benchmarks" aria-label="Benchmarks" className={view === 'benchmarks' ? 'activity active' : 'activity'} onClick={() => navigate('benchmarks')}><FlaskConical size={18}/></button>
        <div className="activity-spacer"/><button title={sidePanelOpen ? 'Rétracter le panneau latéral' : 'Afficher le panneau latéral'} aria-label={sidePanelOpen ? 'Rétracter le panneau latéral' : 'Afficher le panneau latéral'} className="activity panel-toggle" onClick={() => setSidePanelOpen(value => !value)}>{sidePanelOpen ? <ChevronLeft size={17}/> : <ChevronRight size={17}/>}</button><button title="Settings" aria-label="Settings" className={view === 'settings' ? 'activity active' : 'activity'} onClick={() => navigate('settings')}><Settings2 size={18}/></button>
      </nav>
      <aside className={`side-panel ${sidePanelOpen ? '' : 'side-panel-collapsed'}`}>
        <div className="side-heading"><span>{view === 'explorer' ? 'WORKSPACE' : view === 'history' ? 'HISTORY' : view === 'review' ? 'PROPOSALS' : view === 'projects' ? 'PROJECTS' : view === 'benchmarks' ? 'BENCHMARKS' : 'SMARTTEST-AI'}</span><button className="tiny-icon" title="Actualiser" onClick={() => runId ? refreshRun(runId) : refreshHistory()}><RefreshCw size={13}/></button></div>
        {view === 'projects' ? <ProjectSidebar project={project} history={history} onSelect={(path: string) => { setProject(path); navigate('dashboard'); }} /> : view === 'history' ? <div className="history-list">{history.map(item => <button className="history-row" key={item.id} onClick={() => loadRun(item.id)}><span className={`status-dot ${item.status}`}/><span><b>{PathName(item.project)}</b><small>{item.id} · {item.status}</small></span></button>)}{!history.length && <div className="empty-small">Aucun run enregistré.</div>}</div> : view === 'review' ? <>
          <div className="review-toolbar"><div className="search-box"><Search size={13}/><input placeholder="Filtrer les tests" value={query} onChange={e => setQuery(e.target.value)}/></div><button className="tiny-icon" title="Accepter toutes les propositions" onClick={() => decideAll('accepted')}><CheckCheck size={14}/></button></div>
          <div className="proposal-list">{filtered.map(item => <button key={item.id} className={selectedId === item.id ? 'proposal-row selected' : 'proposal-row'} onClick={() => { setSelectedId(item.id); setEdited(item.proposed_code); setEditingEnabled(false); setPreview(null); setActiveTab('diff'); }}><span className={`proposal-icon ${item.status}`}><FileCode2 size={15}/></span><span className="proposal-info"><b>{item.name}</b><small>{item.target} · {testTypeLabel(item.test_type)}</small></span><span className={`mini-state ${item.decision}`}>{reviewAction(run, item, executionResults)}</span></button>)}{!filtered.length && <div className="empty-small">Les propositions agents apparaîtront ici après le run.</div>}</div>
           <div className="side-bottom"><button className="side-action" onClick={() => decideAll('accepted')}><Check size={14}/> Tout accepter</button><button className="side-action" onClick={() => decideAll('rejected')}><X size={14}/> Tout refuser</button></div>
        </> : <>
          <div className="tree-root"><ChevronDown size={13}/><Folder size={14}/><b>{PathName(project || repoRoot || 'Workspace')}</b></div>
          {folderPath && <button className="tree-item folder-item" onClick={() => setFolderPath(folderPath.includes('/') ? folderPath.slice(0, folderPath.lastIndexOf('/')) : '')}><ChevronRight size={12}/><Folder size={14}/><span>..</span></button>}
          {(files.length ? files : []).slice(0, 250).map(file => file.directory ? <button key={file.path} className="tree-item folder-item" onClick={() => { setFolderPath(file.path); setOpenedFile(null); }}><ChevronRight size={12}/><Folder size={14}/><span>{file.name}</span></button> : <button key={file.path} className={openedFile?.path === file.path ? 'tree-item file-item active' : 'tree-item file-item'} onClick={() => openFile(file)}><span className="tree-indent"/><FileCode2 size={14}/><span>{file.name}</span></button>)}
          {!files.length && <div className="empty-small">Sélectionne un dossier de projet pour parcourir ses fichiers.</div>}
      <div className="side-bottom"><small>{run?.source_stale ? 'Validations historiques' : busy ? 'Projet verrouillé pendant le run' : 'Édition locale · aucun push distant'}</small><span className="run-id-short">{runId || '—'}</span></div>
        </>}
      </aside>
      <main className="main-column">
        {error && <div className="alert error-alert"><AlertCircle size={15}/><span>{error}</span><button onClick={() => setError('')}><X size={14}/></button></div>}
        {notice && <div className="alert notice-alert"><Check size={15}/><span>{notice}</span><button onClick={() => setNotice('')}><X size={14}/></button></div>}
        {view === 'dashboard' && <Dashboard project={project} setProject={setProject} model={model} setModel={setModel} iterations={iterations} setIterations={setIterations} repairs={repairs} setRepairs={setRepairs} timeout={timeoutSeconds} setTimeout={setTimeoutSeconds} theme={themeMode} setTheme={setThemeMode} busy={busy} run={run} steps={currentSteps} onRun={createRun} onCancel={cancelRun} onOpenRun={loadRun} onOpenWorkflow={() => navigate('workflow')} history={history} onOpenLocal={openLocalProject} cloneUrl={cloneUrl} setCloneUrl={setCloneUrl} onClone={cloneGitHubProject} cloneBusy={cloneBusy} />}
        {view === 'projects' && <ProjectsView project={project} history={history} onOpenLocal={openLocalProject} cloneUrl={cloneUrl} setCloneUrl={setCloneUrl} onClone={cloneGitHubProject} cloneBusy={cloneBusy} onSelect={(path: string) => { setProject(path); navigate('dashboard'); }} />}
        {view === 'coverage' && <CoverageView run={run} history={history} onOpenHistory={() => navigate('history')} />}
        {view === 'settings' && <SettingsView theme={themeMode} setTheme={setThemeMode} model={model} setModel={setModel} provider={llmProvider} setProvider={setLlmProvider} baseUrl={llmBaseUrl} setBaseUrl={setLlmBaseUrl} apiKey={llmApiKey} setApiKey={setLlmApiKey} credentialConfigured={llmCredentialConfigured} temperature={llmTemperature} setTemperature={setLlmTemperature} topP={llmTopP} setTopP={setLlmTopP} maxTokens={llmMaxTokens} setMaxTokens={setLlmMaxTokens} llmTimeout={llmTimeout} setLlmTimeout={setLlmTimeout} rpmLimit={llmRpmLimit} setRpmLimit={setLlmRpmLimit} tpmLimit={llmTpmLimit} setTpmLimit={setLlmTpmLimit} connection={llmConnection} setConnection={setLlmConnection} saveSettings={saveLlmSettings} saveCredential={saveLlmCredential} deleteCredential={deleteLlmCredential} testConnection={checkLlmConnection} iterations={iterations} setIterations={setIterations} repairs={repairs} setRepairs={setRepairs} timeout={timeoutSeconds} setTimeout={setTimeoutSeconds} agentProfilesJson={agentProfilesJson} setAgentProfilesJson={setAgentProfilesJson} backendStatus={backendStatus} />}
        {view === 'review' && <section className="editor-workspace">
          <div className="breadcrumb"><span>Test Review</span><ChevronRight size={13}/><b>{selected?.target || 'Aucune proposition sélectionnée'}</b>{selected && <span className={`state-badge ${selected.status}`}>{statusText[selected.status] || selected.status}</span>}</div>{run?.source_stale && <div className="alert error-alert" role="status"><AlertCircle size={15}/><span>Le projet local a changé depuis ce run. Ses validations restent consultables comme historique, mais ne peuvent plus autoriser Accept ou Apply. Lancez un nouveau workflow pour établir une baseline actuelle.</span></div>}
          <div className="editor-tabs"><button className={activeTab === 'diff' ? 'editor-tab active' : 'editor-tab'} onClick={() => setActiveTab('diff')}><Code2 size={14}/> Diff Review</button>{openedFile && <button className={activeTab === 'file' ? 'editor-tab active' : 'editor-tab'} onClick={() => setActiveTab('file')}><FileCode2 size={14}/> {openedFile.path}</button>}<div className="editor-tab-actions">{selected && <span className={`review-origin ${proposalIsHumanModified(selected) ? 'human' : ''}`}>{proposalIsHumanModified(selected) ? 'Human Modified' : 'AI Generated'} · v{selected.code_revision || 0}</span>}<span className="readonly-note">Sauvegarde versionnée · exécution isolée</span></div></div>
          <div className="editor-body">{activeTab === 'diff' && selected ? <DiffEditor height="100%" language="python" theme={theme === 'light' ? 'vs' : 'vs-dark'} original={selected.ai_generated_code || selected.proposed_code || '# Nouveau test — aucun contenu existant'} modified={edited} onMount={editor => { editorRef.current = editor; editor.getModifiedEditor().onDidChangeModelContent(() => { setEdited(editor.getModifiedEditor().getValue()); }); }} options={{ readOnly: !editingEnabled, renderSideBySide: true, minimap: { enabled: false }, fontSize: 13, scrollBeyondLastLine: false, automaticLayout: true, originalEditable: false, wordWrap: 'on', padding: { top: 12 } }} /> : activeTab === 'file' && openedFile ? <Editor height="100%" language={openedFile.path.endsWith('.py') ? 'python' : 'plaintext'} theme={theme === 'light' ? 'vs' : 'vs-dark'} value={workspaceDraft} onChange={value => setWorkspaceDraft(value ?? '')} options={{ readOnly: busy, minimap: { enabled: false }, fontSize: 13, automaticLayout: true }} /> : <div className="empty-editor"><Code2 size={30}/><h3>{proposalList.length ? 'Sélectionne un test à inspecter' : 'Revue en attente du pipeline'}</h3><p>Le candidat, son contexte d'exécution et les décisions seront présentés ici.</p></div>}</div>
          {selected && <details className="proposal-evidence-card"><summary>Versions et preuves de {selected.name} · {selected.origin || (proposalIsHumanModified(selected) ? 'Human Modified' : 'AI Generated')} · {testTypeLabel(selected.test_type)} · {selected.decision || 'pending'}</summary><div className="proposal-version-list">{(selected.candidate_versions || [{revision: 0, origin: 'AI Generated', code: selected.ai_generated_code || selected.proposed_code}]).map((version: any, index: number) => <details key={`${version.revision}-${index}`}><summary>v{version.revision ?? index} · {version.origin}</summary><pre>{version.code}</pre></details>)}</div><h4>Exécutions archivées</h4>{(selected.execution_evidence || []).length ? (selected.execution_evidence || []).map((item: any, index: number) => <article key={`${item.name}-${index}`}><b>{item.status || item.outcome || 'Résultat'} · {item.phase || 'phase inconnue'} · {item.failure_category || item.category || 'catégorie inconnue'}</b>{item.duration_seconds != null && <span> · {Number(item.duration_seconds).toFixed(3)} s</span>}{(item.message || item.detail) && <pre className="case-error">{item.message || item.detail}</pre>}</article>) : <p className="empty-small">Aucune preuve d'exécution enregistrée pour ce test.</p>}</details>}
          {selected && <><details className="candidate-validation-card"><summary><strong>Révision globale du candidat</strong><span>{currentCandidateValidation ? `${currentCandidateValidation.status === 'passed' ? 'Validé' : 'Échec'} · ${Object.values(currentCandidateValidation.tests || {}).filter((test: any) => test.status === 'passed').length}/${currentCandidateValidation.proposal_ids?.length || 0} tests · score historique du run ${currentCandidateValidation.historical_run_score ?? 'n/a'} · pertinence du test sélectionné ${selected.critic_validation?.score ?? 'non évaluée'} · technique candidat ${currentCandidateValidation.candidate_technical_score ?? 'n/a'} · sémantique candidat ${currentCandidateValidation.candidate_semantic_score ?? 'non évaluée'} · global candidat ${currentCandidateValidation.candidate_score ?? 'n/a'}` : appliedProposalCount ? `Déjà appliqué · ${appliedProposalCount} test(s) · score global enregistré ${latestApplyEvent?.payload?.verification?.candidate_scores?.candidate_score ?? 'n/a'}` : 'À valider : exécute ensemble les tests acceptés avant Apply.'}</span></summary>{currentCandidateValidation?.score_note && <small>{currentCandidateValidation.score_note}</small>}<button className="button" disabled={busy || !proposalList.some(item => item.decision === 'accepted' && !['unchanged','applied','deleted'].includes(item.status))} onClick={validateAcceptedCandidate}>Valider le candidat groupé</button></details>{latestApplyEvent?.payload?.applied_tests?.length > 0 && <details className="candidate-validation-card apply-result-card"><summary><strong>Apply · résultats des fichiers appliqués</strong><span>{latestApplyEvent.payload.applied_tests.map((item: any) => `${item.origin === 'human_modified' ? 'Human Modified' : 'AI Generated'} · ${item.test_type || 'unclassified'} · v${item.code_revision ?? 0} · ${item.name} → ${item.destination}: ${item.status}`).join(' · ')} · Docker ${latestApplyEvent.payload.verification?.status || 'non vérifié'} · ${latestApplyEvent.payload.verification?.passed ?? '—'} réussi(s), ${latestApplyEvent.payload.verification?.failed ?? '—'} échec(s) · couverture ${latestApplyEvent.payload.verification?.candidate_scores?.line_coverage ?? '—'}%</span></summary><button className="button" onClick={() => { const resultId = latestApplyEvent.payload.verification?.result_id; if (resultId) { setSelectedExecutionId(resultId); setPreview(executionResults.find(item => item.id === resultId)?.result || null); setPanel('results'); setPanelOpen(true); } }}>Voir les résultats Docker</button></details>}<div className="review-footer"><div className="review-reason"><span className="footer-label">SOURCE & VALIDATION</span><span>{proposalReviewMessage(run, selected, executionResults)}</span><small>{selected.critic_validation?.summary && selected.critic_validation.revision === (selected.code_revision || 0) && selected.critic_validation.fingerprint === selected.current_fingerprint ? `Pertinence individuelle · ${selected.critic_validation.method || 'Critic'} · ${selected.critic_validation.score ?? 'n/a'}/100 · v${selected.critic_validation.revision}.` : `Rapport historique du Critique : ${run?.report?.critic?.score ?? 'n/a'}/100 · pertinence individuelle : non évaluée pour cette version.`}</small></div><div className="review-buttons" role="toolbar" aria-label="Actions de revue du test sélectionné"><button className="button" disabled={busy || selected.status === 'applied'} onClick={() => setEditingEnabled(value => !value)}><Code2 size={14}/>{editingEnabled ? 'Finir édition' : 'Edit Test'}</button><button className="button" disabled={busy || selected.status === 'applied' || edited === selected.proposed_code} onClick={saveSelectedEdit}>Save Changes</button><button className="button" disabled={busy || selected.status === 'applied' || (!proposalIsHumanModified(selected) && edited === selected.proposed_code)} onClick={resetSelectedEdit}>Reset</button><button className="button" disabled={busy || edited !== selected.proposed_code} onClick={() => runPreview(false)}><Play size={14}/> Run Test</button>{revalidationJob?.test_id === selected.id && ['queued','running'].includes(revalidationJob.status) ? <button className="button danger-ghost" onClick={cancelRevalidation}>Annuler Critic</button> : revalidationJob?.test_id === selected.id && revalidationJob.status === 'human_review_required' ? <><button className="button accept-button" onClick={confirmHumanRelevance}>Confirmer la pertinence</button><button className="button" onClick={() => revalidateSelected(true)}>Réessayer Critic</button></> : selected.status === 'applied' ? <button className="button" disabled>Déjà appliqué</button> : hasCurrentRelevance(run, selected) ? <button className="button" disabled title="La preuve individuelle de cette version est encore valide.">Pertinence validée</button> : <button className="button" disabled={busy || !matchingExecution(run, selected, executionResults)?.passed} title={!matchingExecution(run, selected, executionResults)?.passed ? 'Exécute d’abord cette version dans Docker.' : undefined} onClick={() => revalidateSelected()}>Revalidate relevance</button>}<button className="button danger-ghost" disabled={selected.status === 'applied'} onClick={() => decide(selected.id, 'rejected')}><ThumbsDown size={14}/> Refuser</button><button className="button accept-button" disabled={selected.status === 'applied' || edited !== selected.proposed_code || !proposalHasPassingEvidence(run, selected, executionResults)} title={edited !== selected.proposed_code ? 'Enregistrez la modification avant de décider.' : proposalIsHumanModified(selected) ? 'La dernière version doit réussir pytest et le Critic.' : 'Acceptation requiert la validation du Critic et pytest.'} onClick={() => decide(selected.id, 'accepted')}><ThumbsUp size={14}/> Accepter</button><button className="button primary-button" disabled={busy || !proposalList.some(item => item.decision === 'accepted' && !['unchanged','applied','deleted'].includes(item.status))} title={candidateValidationMatches(run, proposalList) ? 'Candidat déjà validé exactement.' : 'La validation groupée Docker sera lancée automatiquement avant Apply.'} onClick={applyAccepted}><CheckCheck size={14}/> Appliquer ({proposalList.filter(item => item.decision === 'accepted' && !['unchanged','applied','deleted'].includes(item.status)).length})</button></div></div></>}
        </section>}
        {view === 'workflow' && <AIWorkflowView run={run} steps={currentSteps} busy={busy} onCancel={cancelRun} onOpenReview={() => navigate('review')} />}
        {view === 'history' && <HistoryView history={history} onOpen={loadRun} onOpenResults={loadExecutionResults} />}
        {view === 'benchmarks' && <BenchmarksView theme={theme} settings={{ provider: llmProvider, model, base_url: llmBaseUrl, credential_configured: llmCredentialConfigured }} agentProfilesJson={agentProfilesJson} onContextChange={setBenchmarkContext}/>}
        {view === 'executions' && <ExecutionResultsView run={run} records={executionResults} selectedId={selectedExecutionId} onSelect={setSelectedExecutionId} proposals={proposalList} onRefresh={() => loadExecutionResults()} onDecision={async (id: string, decision: string) => { await decide(id, decision); }} onReview={(id: string) => { setSelectedId(id); const item = proposalList.find(p => p.id === id); if (item) setEdited(item.proposed_code); navigate('review'); }} />}
        {view === 'explorer' && <section className="file-workspace"><div className="breadcrumb"><span>Workspace</span><ChevronRight size={13}/><b>{openedFile?.path || 'Workspace files'}</b>{openedFile && <span className="state-badge modified">{workspaceDraft !== openedFile.content ? 'Modifié · non enregistré' : run?.source_stale ? 'Validations historiques' : busy ? 'Lecture seule pendant le run' : 'Modifiable localement'}</span>}</div>{openedFile && <div className="editor-tabs"><span className="editor-tab active"><FileCode2 size={14}/>{openedFile.path}</span><div className="editor-tab-actions"><button className="button" disabled={busy || !openedFile || workspaceDraft === openedFile.content} onClick={discardWorkspaceChanges}>Annuler</button><button className="button primary-button" disabled={busy || !openedFile || workspaceDraft === openedFile.content} onClick={saveWorkspaceFile}>Enregistrer le fichier</button></div></div>}<div className="editor-body">{openedFile ? <Editor height="100%" language={openedFile.path.endsWith('.py') ? 'python' : 'plaintext'} theme={theme === 'light' ? 'vs' : 'vs-dark'} value={workspaceDraft} onChange={value => setWorkspaceDraft(value ?? '')} options={{ readOnly: busy, minimap: { enabled: false }, fontSize: 13, automaticLayout: true }} /> : <div className="empty-editor"><Files size={30}/><h3>Explorateur du projet</h3><p>Choisis un fichier dans le panneau de gauche.</p></div>}</div></section>}
        {panelOpen && (view === 'benchmarks' ? <section className="bottom-panel benchmark-bottom-panel"><div className="panel-heading"><div className="panel-tabs"><span className="benchmark-panel-title"><Activity size={13}/> BENCHMARK · {benchmarkContext?.job?.id || 'AUCUNE EXPÉRIENCE'}</span><span className="panel-tab active">ACTIVITÉ RÉELLE</span></div><button className="tiny-icon" title="Masquer le panneau (Ctrl+J)" onClick={() => setPanelOpen(false)}><X size={14}/></button></div><div className="panel-content"><BenchmarkActivity context={benchmarkContext}/></div></section> : <section className="bottom-panel"><div className="panel-heading"><div className="panel-tabs"><button className={panel === 'terminal' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('terminal')}><Terminal size={13}/> TERMINAL</button><button className={panel === 'events' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('events')}><Activity size={13}/> ÉVÉNEMENTS</button><button className={panel === 'results' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('results')}><CheckCheck size={13}/> RÉSULTATS</button><button className={panel === 'critic' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('critic')}><ShieldCheck size={13}/> CRITIQUE</button></div><button className="tiny-icon" title="Masquer le panneau (Ctrl+J)" onClick={() => setPanelOpen(false)}><X size={14}/></button></div>
          <div className="panel-content">{panel === 'terminal' && <pre className="terminal-output">{run?.logs || 'Sortie du processus SmartTest-AI en attente…'}{busy && <span className="cursor"> ▋</span>}</pre>}{panel === 'events' && <div className="event-feed"><h4>LangGraph · chronologie du workflow ({activeEvents.length})</h4><EventRows events={activeEvents}/>{(run?.human_review_events || []).length > 0 && <><h4>Human-in-the-Loop · activité ultérieure ({(run?.human_review_events || []).length})</h4><EventRows events={run?.human_review_events || []} human/></>}{!activeEvents.length && !(run?.human_review_events || []).length && <p className="empty-small">Aucun événement enregistré.</p>}</div>}{panel === 'results' && <div className="result-panel-content">{preview ? <><ExecutionSummary result={preview}/><button className="button primary-button" onClick={() => loadExecutionResults()}><History size={13}/> Voir tous les résultats sauvegardés</button></> : run?.report?.execution ? <><ExecutionSummary result={{...run.report.execution, coverage: run.report.coverage_after_report || run.report.execution.coverage}}/><button className="button primary-button" onClick={() => loadExecutionResults()}><History size={13}/> Ouvrir Test Execution Results</button></> : <p className="empty-small">Aucun résultat de preview ou de run.</p>}</div>}{panel === 'critic' && <div className="revalidation-panel">{revalidationJob?.test_id === selectedId ? <><div className="revalidation-heading"><b>Critique-Pertinence · {revalidationJob.status}</b>{revalidationJob.duration_seconds != null && <span>{Number(revalidationJob.duration_seconds).toFixed(1)} s</span>}</div>{['queued','running'].includes(revalidationJob.status) && <><progress max="100" value={revalidationJob.progress || 0}/><small>{revalidationJob.phase || 'queued'} · {revalidationJob.progress || 0}% · {revalidationJob.prompt_chars || 0} caractères envoyés</small><button className="button danger-ghost" onClick={cancelRevalidation}>Annuler</button></>}{revalidationJob.validation && <><p>{revalidationJob.validation.summary}</p><pre className="result-output">{JSON.stringify(revalidationJob.validation, null, 2)}</pre></>}{revalidationJob.llm_error && <p className="revalidation-warning">Fournisseur LLM indisponible: {revalidationJob.llm_error}</p>}{revalidationJob.status === 'human_review_required' && <><button className="button accept-button" onClick={confirmHumanRelevance}>Confirmer la pertinence (humain)</button><button className="button" onClick={() => revalidateSelected(true)}>Réessayer Critic</button></>}{(revalidationJob.logs || []).map((line, index) => <small key={index}>{line}</small>)}</> : <><small>{selected ? 'État individuel de la version sélectionnée; le score du run reste historique.' : 'Rapport du Critique historique du run.'}</small><pre className="result-output">{selected && selected.critic_validation?.revision === (selected.code_revision || 0) && selected.critic_validation?.fingerprint === selected.current_fingerprint ? JSON.stringify(selected.critic_validation, null, 2) : JSON.stringify({historical_run_critic: run?.report?.critic || {}, selected_test: selected?.name || null, current_individual_validation: null}, null, 2)}</pre></>}</div>}</div>
        </section>)}
        {!panelOpen && <button className="show-panel" onClick={() => setPanelOpen(true)}><ChevronDown size={14}/> Afficher le panneau</button>}
      </main>
      <aside className="workflow-rail">{view === 'benchmarks' ? <BenchmarkRail context={benchmarkContext}/> : <><div className="rail-title"><Activity size={14}/> WORKFLOW</div>{currentSteps.slice(-8).map((step, index) => { const state = workflowEventStatus(step.status); return <div className="rail-step" key={`${step.node}-${index}`}><span className={`rail-dot ${state}`}>{state === 'running' ? <LoaderCircle size={11} className="spin"/> : state === 'completed' ? <Check size={10}/> : state === 'failed' ? <X size={10}/> : null}</span><div><b>{nodeLabel[step.node] || step.node}</b><small>{workflowEventLabel(step)}</small></div></div>; })}{!currentSteps.length && <div className="rail-empty">Les étapes s’affichent pendant et après un run réel.</div>}
        <div className="rail-metrics"><span className="rail-metric-heading">RUN HISTORIQUE</span><span>{run?.report?.coverage_metric_version === '2.0' ? 'Couverture lignes historique' : 'Couverture combinée · ancien rapport'}</span><b>{run?.report?.coverage_after != null ? `${Number(run.report.coverage_after).toFixed(1)}%` : '—'}</b><span>Couverture combinée historique</span><b>{run?.report?.combined_coverage_after != null ? `${Number(run.report.combined_coverage_after).toFixed(1)}%` : '—'}</b><span>Score technique historique</span><b>{run?.report?.critic?.heuristic_score != null ? `${run.report.critic.heuristic_score}/100` : '—'}</b><span>Score sémantique historique</span><b>{run?.report?.critic?.semantic_score != null ? `${run.report.critic.semantic_score}/100` : `Non évalué · ${run?.report?.critic?.assessment_status || 'n/a'}`}</b><span>Score global historique</span><b>{run?.report?.critic?.score != null ? `${run.report.critic.score}/100` : 'n/a'}</b><span>Décision Critique historique</span><b>{run?.report?.critic?.accepted == null ? 'n/a' : run.report.critic.accepted ? 'Accepté par le Critique' : 'Non accepté par le Critique'}</b><span className="rail-metric-heading">CANDIDAT ACTUEL</span><span>Couverture lignes</span><b>{currentCandidateValidation?.line_coverage != null ? `${currentCandidateValidation.line_coverage}%` : latestApplyEvent?.payload?.verification?.candidate_scores?.line_coverage != null ? `${latestApplyEvent.payload.verification.candidate_scores.line_coverage}%` : '—'}</b><span>Score technique</span><b>{currentCandidateValidation?.candidate_technical_score ?? latestApplyEvent?.payload?.verification?.candidate_scores?.candidate_technical_score ?? '—'}</b><span>Score sémantique</span><b>{currentCandidateValidation?.candidate_semantic_score ?? latestApplyEvent?.payload?.verification?.candidate_scores?.candidate_semantic_score ?? 'Non évalué'}</b><span>Score global</span><b>{currentCandidateValidation?.candidate_score ?? latestApplyEvent?.payload?.verification?.candidate_scores?.candidate_score ?? 'n/a'}</b><span>Validation humaine</span><b>{appliedProposalCount ? 'Appliqué après validation groupée' : currentCandidateValidation?.status === 'passed' && acceptedProposalCount ? 'Candidat groupé validé' : acceptedProposalCount ? 'Acceptations individuelles enregistrées' : 'En attente'}</b><span>Acceptés / appliqués</span><b>{acceptedProposalCount} / {appliedProposalCount}</b></div>
      </>}</aside>
    </div>
    <footer className="statusbar"><span><span className={`status-dot ${run?.status || 'idle'}`}/>{run?.status || 'Prêt'}</span><span>{project || repoRoot}</span><span>{runId || 'Aucun run sélectionné'}</span><button onClick={() => setPanelOpen(v => !v)}><Terminal size={12}/> Panneau <kbd>Ctrl J</kbd></button></footer>
    {commandOpen && <div className="modal-scrim" onMouseDown={() => setCommandOpen(false)}><div className="command-palette" onMouseDown={e => e.stopPropagation()}><div className="command-input"><Command size={16}/><input autoFocus placeholder="Saisir une commande…" value={commandQuery} onChange={e => setCommandQuery(e.target.value)}/><kbd>ESC</kbd></div>{commands.map(command => <button key={command.label} onClick={() => { command.action(); setCommandOpen(false); setCommandQuery(''); }}><Command size={13}/>{command.label}</button>)}</div></div>}
  </div>;
}

function PathName(value: string) { return value ? value.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || value : '—'; }

function BenchmarkRail({ context }: { context: any }) {
  const job = context?.job;
  const config = job?.config || {};
  const records = (job?.instances || []).flatMap((instance: any) => Object.values(instance.strategies || {}) as any[]);
  const sum = (key: string) => records.reduce((total: number, item: any) => total + Number(item[key] || 0), 0);
  const calls = sum('llm_calls'), prompt = records.reduce((total: number, item: any) => total + Number(item.tokens?.prompt || 0), 0), output = records.reduce((total: number, item: any) => total + Number(item.tokens?.output || 0), 0);
  const principal = ['analyst','generator','executor','critic']; const observed = new Set((job?.events || []).filter((event: any) => event.event_class === 'agent').map((event: any) => String(event.role || event.node || '').toLowerCase())); const agents = principal.filter(agent => observed.has(agent));
  return <><div className="rail-title"><Activity size={14}/> BENCHMARK</div><div className="benchmark-rail-block"><small>EXPÉRIENCE</small><b>{job?.id || 'Aucune expérience'}</b><span>{job?.status || 'Aucun suivi actif'}</span></div>{job && <><div className="benchmark-rail-block"><small>PROTOCOLE</small><b>{config.benchmark || '—'} · {config.suite_profile || '—'}</b><span>{(config.strategies || []).join(' · ') || (job.manifest?.strategies || []).join(' · ')}</span><span>{job.progress?.done ?? 0}/{job.progress?.total || '—'} stratégies · {job.progress?.percent ?? 0}%</span></div><div className="benchmark-rail-block"><small>MODÈLE CONFIGURÉ</small><b>{config.provider || 'n/a'} · {config.model || 'n/a'}</b><span>{agents.length ? `Agents principaux : ${agents.join(', ')}` : 'Aucune activité agent observée'}</span></div><div className="rail-metrics"><span>Appels LLM observés</span><b>{calls || '—'}</b><span>Tokens prompt / sortie</span><b>{prompt || output ? `${prompt} / ${output}` : '—'}</b><span>Réparations</span><b>{records.some((item: any) => item.autonomous_repair_attempts != null) ? `${sum('autonomous_repair_successes')}/${sum('autonomous_repair_attempts')}` : '—'}</b><span>Attente fournisseur</span><b>{records.some((item: any) => item.provider_retry_wait_seconds != null) ? `${sum('provider_retry_wait_seconds').toFixed(1)} s` : '—'}</b><span>Durée cumulée</span><b>{records.some((item: any) => item.duration_seconds != null) ? `${sum('duration_seconds').toFixed(1)} s` : '—'}</b><span>Journal</span><b>{job.current_activity || 'Aucune ligne récente'}</b></div></>}</>;
}

function BenchmarkActivity({ context }: { context: any }) {
  const job = context?.job;
  if (!job) return <p className="empty-small">Les événements et journaux des benchmarks sont isolés du workflow Projects et apparaîtront après sélection d’une expérience.</p>;
  const events = (job.events || []).slice(-100).reverse();
  const config = job.config || {};
  return <div className="benchmark-activity-panel"><div><b>{job.id}</b><span>{job.status} · {job.progress?.done ?? 0}/{job.progress?.total || '—'} stratégies · {job.progress?.percent ?? 0}%</span><span>{config.provider || 'fournisseur historique inconnu'} · {config.model || 'modèle inconnu'} · {config.benchmark || 'corpus inconnu'}</span></div><div className="benchmark-activity-events">{events.map((event: any, index: number) => <article key={`${event.artifact || ''}-${index}`}><b>{event.node || event.strategy || 'événement'}</b><span>{event.instance || ''} · {event.status || event.event || '—'}</span><small>{event.detail || event.error || event.updated_from || event.artifact || ''}</small></article>)}{!events.length && <p className="empty-small">Aucun événement benchmark persisté pour cette expérience.</p>}</div><pre className="benchmark-log">{job.launcher_log || 'Aucun journal lanceur persisté.'}</pre></div>;
}

function BrandMark() {
  return <span className="brand-mark" aria-hidden="true"><svg viewBox="0 0 36 36" role="img"><path d="M18 3.5 30.5 10.7v14.6L18 32.5 5.5 25.3V10.7L18 3.5Z"/><path d="M12 18.3 16 22l8.4-9"/><circle cx="18" cy="7" r="1.2"/><circle cx="28" cy="13" r="1.1"/><circle cx="8" cy="23" r="1.1"/></svg></span>;
}

function Dashboard(props: any) {
  const records = [...props.history];
  if (props.run && !records.some((item: any) => item.id === props.run.id)) {
    const report = props.run.report || {};
    records.unshift({ id: props.run.id, project: props.run.project, status: props.run.status, created_at: report.created_at, summary: {
      coverage_after: report.coverage_after, combined_coverage_after: report.combined_coverage_after,
      coverage_metric_version: report.coverage_metric_version, generated_tests: report.critic?.test_functions,
      generated_passed: report.critic?.generated_tests_passed, generated_failed: report.critic?.generated_tests_failed,
    } });
  }
  const known = (key: string) => records.map((item: any) => item.summary?.[key]).filter((value: unknown) => typeof value === 'number' && Number.isFinite(value)) as number[];
  const averageCoverage = records.filter((item: any) => item.summary?.coverage_metric_version === '2.0').map((item: any) => item.summary?.coverage_after).filter((value: unknown) => typeof value === 'number' && Number.isFinite(value)) as number[];
  const totals = (key: string) => known(key).reduce((sum, value) => sum + value, 0);
  const coverageMean = averageCoverage.length ? averageCoverage.reduce((sum, value) => sum + value, 0) / averageCoverage.length : null;
  const agentRows = [
    ['analyst', 'Analyste'], ['generator', 'Générateur'], ['validation', 'Exécuteur'], ['critic', 'Critique'],
  ].map(([node, label]) => {
    const event = [...(props.steps || [])].reverse().find((item: EventItem) => item.node === node);
    return { node, label, state: event ? workflowEventStatus(event.status) : 'pending', duration: event?.duration_seconds };
  });
  return <div className="dashboard-scroll"><div className="welcome-line"><div><span className="eyebrow"><span className="live-dot"/> TEST INTELLIGENCE WORKSPACE</span><h1>Build confidence<br/><em>with every test.</em></h1><p>Un workspace agentique pour analyser le code, générer des tests, les exécuter et réparer les échecs.</p><div className="hero-actions"><button className="button primary-button" onClick={props.onOpenLocal}><Plus size={15}/> Nouveau projet</button><button className="button secondary-button" onClick={() => props.onOpenWorkflow?.()}><Activity size={15}/> Ouvrir le workflow</button></div></div><div className="welcome-glyph"><BrandMark/><span className="orbit orbit-one"/><span className="orbit orbit-two"/><span className="glyph-caption">LOCAL AGENT RUNTIME</span></div></div>
    <section className="dashboard-stats" aria-label="Statistiques réelles de l'historique">
      <article><span>PROJETS</span><b>{new Set(records.map((item: any) => item.project).filter(Boolean)).size}</b><small>dans l’historique local</small></article>
      <article><span>RUNS</span><b>{records.length}</b><small>persistés</small></article>
      <article><span>TESTS GÉNÉRÉS</span><b>{known('generated_tests').length ? totals('generated_tests') : '—'}</b><small>{known('generated_tests').length ? 'rapports exploitables' : 'données absentes'}</small></article>
      <article><span>RÉUSSIS · ÉCHOUÉS</span><b><i className="stat-pass">{known('generated_passed').length ? totals('generated_passed') : '—'}</i><i className="stat-separator"> / </i><i className="stat-fail">{known('generated_failed').length ? totals('generated_failed') : '—'}</i></b><small>tests générés rapportés</small></article>
      <article><span>COUVERTURE LIGNES MOYENNE</span><b>{coverageMean === null ? '—' : `${coverageMean.toFixed(1)}%`}</b><small>{averageCoverage.length ? `sur ${averageCoverage.length} run(s) mesurés` : 'aucune mesure disponible'}</small></article>
    </section>
    <section className="dashboard-agents"><div className="section-title"><div><span className="eyebrow">ÉTAT DES AGENTS</span><h2>Pipeline multi-agent</h2></div><button className="text-button" onClick={() => props.onOpenWorkflow?.()}>Ouvrir le workflow <ChevronRight size={14}/></button></div><div className="dashboard-agent-list">{agentRows.map((agent, index) => <div className="dashboard-agent" key={agent.node}><span className={`agent-indicator ${agent.state}`}>{agent.state === 'running' ? <LoaderCircle size={14} className="spin"/> : agent.state === 'completed' ? <Check size={14}/> : agent.state === 'failed' ? <X size={14}/> : <span>{String(index + 1).padStart(2, '0')}</span>}</span><div><b>{agent.label}</b><small>{agent.state === 'completed' ? 'Terminé' : agent.state === 'running' ? 'En cours' : agent.state === 'failed' ? 'Erreur' : 'En attente d’événement'}</small></div>{typeof agent.duration === 'number' && <code>{agent.duration.toFixed(2)} s</code>}</div>)}</div></section>
    <div className="dashboard-grid"><section className="run-config"><div className="section-title"><div><span className="eyebrow">NOUVELLE EXÉCUTION</span><h2>Configurer le workflow</h2></div><span className="local-pill"><i/> LOCAL</span></div>
      <label className="field-label">Projet Python · moteur d'exécution disponible</label><div className="project-input"><Folder size={16}/><input aria-label="Projet Python" value={props.project} onChange={e => props.setProject(e.target.value)} placeholder="C:\\chemin\\vers\\projet"/></div>
      <div className="project-source-actions"><button className="button secondary-button" onClick={props.onOpenLocal}><Folder size={13}/> Open Local Project</button><div className="github-clone-control"><input aria-label="URL GitHub public" value={props.cloneUrl} onChange={e => props.setCloneUrl(e.target.value)} placeholder="https://github.com/owner/repository"/><button className="button secondary-button" disabled={props.cloneBusy || !props.cloneUrl.trim()} onClick={props.onClone}>{props.cloneBusy ? <LoaderCircle size={13} className="spin"/> : <Code2 size={13}/>} Clone from GitHub</button></div></div>
      <div className="field-row"><div><label className="field-label">Modèle LLM</label><div className="select-wrap"><select value={props.model} onChange={e => props.setModel(e.target.value)}>{!['qwen2.5-coder:7b', 'qwen2.5-coder:14b', 'deepseek-coder:6.7b', 'codellama:7b'].includes(props.model) && <option value={props.model}>{props.model}</option>}<option>qwen2.5-coder:7b</option><option>qwen2.5-coder:14b</option><option>deepseek-coder:6.7b</option><option>codellama:7b</option></select><ChevronDown size={14}/></div></div><div><label className="field-label">Itérations</label><div className="number-control"><button aria-label="Diminuer itérations" onClick={() => props.setIterations(Math.max(1, props.iterations - 1))}>−</button><span>{props.iterations}</span><button aria-label="Augmenter itérations" onClick={() => props.setIterations(Math.min(5, props.iterations + 1))}>+</button></div></div><div><label className="field-label">Réparations</label><div className="number-control"><button aria-label="Diminuer réparations" onClick={() => props.setRepairs(Math.max(0, props.repairs - 1))}>−</button><span>{props.repairs}</span><button aria-label="Augmenter réparations" onClick={() => props.setRepairs(Math.min(5, props.repairs + 1))}>+</button></div></div></div>
      <div className="pipeline-hint"><div className="pipeline-node"><span>01</span><b>Analyste</b></div><i/><div className="pipeline-node"><span>02</span><b>Génération</b></div><i/><div className="pipeline-node"><span>03</span><b>Docker</b></div><i/><div className="pipeline-node"><span>04</span><b>Critique</b></div></div>
      <div className="run-config-footer"><span><ShieldCheck size={14}/> Tests agents isolés dans Docker</span><button className="button primary-button" disabled={props.busy || !props.project} onClick={props.onRun}>{props.busy ? <><LoaderCircle size={15} className="spin"/> En cours…</> : <><Play size={14} fill="currentColor"/> Lancer le workflow</>}</button></div>
      {props.busy && <button className="cancel-link" onClick={props.onCancel}><Square size={12} fill="currentColor"/> Interrompre le run</button>}
    </section>
    <div className="dashboard-side"><section className="metric-card"><div className="metric-icon"><Activity size={17}/></div><span className="eyebrow">{props.run?.report?.coverage_metric_version === '2.0' ? 'DERNIÈRE COUVERTURE LIGNES' : 'COUVERTURE COMBINÉE · ANCIEN RAPPORT'}</span><b>{props.run?.report?.coverage_after != null ? `${Number(props.run.report.coverage_after).toFixed(1)}%` : '—'}</b><small>{props.run?.report?.coverage_before != null ? `Avant ${Number(props.run.report.coverage_before).toFixed(1)}%` : 'Pas encore de run'}</small></section><section className="metric-card accent-card"><div className="metric-icon"><ShieldCheck size={17}/></div><span className="eyebrow">REVUE CRITIQUE</span><b>{props.run?.report?.critic?.score != null ? `${props.run.report.critic.score}` : '—'}</b><small>{props.run?.report?.critic?.accepted ? 'Évaluation acceptée' : props.run?.report?.status || 'Attend le workflow'}</small></section></div></div>
    <section className="recent-section"><div className="section-title"><div><span className="eyebrow">ACTIVITÉ LOCALE</span><h2>Runs récents</h2></div><button className="text-button" onClick={() => props.history.length && props.onOpenRun(props.history[0].id)}>Afficher le dernier <ChevronRight size={14}/></button></div><div className="recent-table"><div className="table-head"><span>PROJET</span><span>RUN ID</span><span>STATUT</span><span>DATE</span><span/></div>{props.history.slice(0, 4).map((item: any) => <button className="table-row" key={item.id} onClick={() => props.onOpenRun(item.id)}><span><Folder size={14}/>{PathName(item.project)}</span><code>{item.id}</code><span><i className={`status-dot ${item.status}`}/>{item.status}</span><span>{new Date(item.created_at).toLocaleString()}</span><ChevronRight size={14}/></button>)}{!props.history.length && <div className="empty-table">Les exécutions apparaîtront ici.</div>}</div></section>
  </div>;
}

function ProjectSidebar({ project, history, onSelect }: any) {
  const paths: string[] = [...new Set<string>([project, ...history.map((item: any) => item.project)].filter(Boolean))];
  return <div className="project-list">{paths.map(path => <button className={`project-row ${path === project ? 'selected' : ''}`} key={path} onClick={() => onSelect(path)}><Folder size={15}/><span><b>{PathName(path)}</b><small>{path}</small></span></button>)}{!paths.length && <div className="empty-small">Aucun projet chargé.</div>}</div>;
}

function ProjectsView({ project, history, onOpenLocal, cloneUrl, setCloneUrl, onClone, cloneBusy, onSelect }: any) {
  const projects = [...new Set([project, ...history.map((item: any) => item.project)].filter(Boolean))];
  return <section className="projects-page"><div className="page-heading"><div><span className="eyebrow">PROJECT LIBRARY</span><h1>Your <em>projects</em></h1><p>Projets locaux et dépôts ouverts récemment. L’exécution multi-agent est actuellement disponible pour Python.</p></div><button className="button primary-button" onClick={onOpenLocal}><Folder size={15}/> Ouvrir un dossier</button></div>
    <div className="project-import glass-surface"><div><span className="eyebrow">GITHUB PUBLIC</span><h2>Connect a repository</h2><p>Clone en lecture initiale, puis sélectionne le dépôt pour lancer une analyse.</p></div><div className="github-clone-control"><input aria-label="URL GitHub public" value={cloneUrl} onChange={e => setCloneUrl(e.target.value)} placeholder="https://github.com/owner/repository"/><button className="button secondary-button" disabled={cloneBusy || !cloneUrl.trim()} onClick={onClone}>{cloneBusy ? <LoaderCircle size={14} className="spin"/> : <Code2 size={14}/>} Cloner le dépôt</button></div></div>
    <div className="project-grid">{projects.map((path: string) => { const runs = history.filter((item: any) => item.project === path); const last = runs[0]; return <button className={`project-card glass-surface ${path === project ? 'selected' : ''}`} key={path} onClick={() => onSelect(path)}><div className="project-card-top"><span className="project-logo"><BrandMark/></span><span className="compatibility-badge"><i/> Python · prêt à analyser</span></div><h2>{PathName(path)}</h2><p className="project-path">{path}</p><div className="project-card-meta"><span><b>{runs.length || 0}</b> runs</span><span>{last ? <><i className={`status-dot ${last.status}`}/>{last.status}</> : 'Jamais analysé'}</span></div><span className="project-open">Ouvrir le workspace <ChevronRight size={15}/></span></button>; })}{!projects.length && <div className="empty-state glass-surface"><BrandMark/><h2>Start with a project</h2><p>Ouvre un dossier Python local ou clone un dépôt public pour commencer.</p><button className="button primary-button" onClick={onOpenLocal}><Plus size={14}/> Ajouter un projet</button></div>}</div>
  </section>;
}

function CoverageView({ run, history, onOpenHistory }: any) {
  const report = run?.report || {};
  const lineFromTotals = (totals: any) => typeof totals?.percent_statements_covered === 'number' ? totals.percent_statements_covered
    : typeof totals?.covered_lines === 'number' && typeof totals?.num_statements === 'number' && totals.num_statements > 0 ? 100 * totals.covered_lines / totals.num_statements : null;
  const before = (report.coverage_metric_version === '2.0' ? report.coverage_before : lineFromTotals(report.coverage_before_report?.totals)) ?? null;
  const after = (report.coverage_metric_version === '2.0' ? report.coverage_after : lineFromTotals((report.coverage_after_report || report.execution?.coverage)?.totals)) ?? null;
  const branchBefore = (report.coverage_metric_version === '2.0' ? report.branch_coverage_before : report.coverage_before_report?.totals?.percent_branches_covered) ?? null;
  const branchAfter = (report.coverage_metric_version === '2.0' ? report.branch_coverage_after : (report.coverage_after_report || report.execution?.coverage)?.totals?.percent_branches_covered) ?? null;
  const delta = before !== null && after !== null ? after - before : null;
  const hasCoverage = after !== null || before !== null;
  const files = report.coverage_after_report?.files || report.coverage_before_report?.files || {};
  const fileLineCoverage = (summary: any) => typeof summary?.percent_statements_covered === 'number'
    ? summary.percent_statements_covered
    : typeof summary?.covered_lines === 'number' && typeof summary?.num_statements === 'number' && summary.num_statements > 0
      ? 100 * summary.covered_lines / summary.num_statements : null;
  return <section className="coverage-page"><div className="page-heading"><div><span className="eyebrow">MEASURED BY COVERAGE.PY</span><h1>Coverage <em>analytics</em></h1><p>{run ? `${PathName(run.project)} · run ${run.id}` : 'Sélectionne un run récent pour consulter ses mesures.'}</p></div><button className="button secondary-button" onClick={onOpenHistory}><History size={14}/> Historique des runs</button></div>
    {hasCoverage ? <><div className="coverage-hero glass-surface"><div className="coverage-ring" style={{ '--coverage-value': `${after ?? before}%` } as React.CSSProperties}><div><b>{(after ?? before)?.toFixed(1)}<small>%</small></b><span>lignes</span></div></div><div className="coverage-overview"><span className="eyebrow">COUVERTURE LIGNES</span><h2>{delta === null ? 'Mesure disponible' : delta > 0 ? `+${delta.toFixed(1)} points` : `${delta.toFixed(1)} points`}</h2><p>Comparaison mesurée entre les tests de référence et le meilleur résultat du workflow.</p><div className="coverage-compare"><div><span>AVANT</span><b>{before === null ? 'n/d' : `${before.toFixed(1)}%`}</b></div><div className="compare-arrow">→</div><div><span>APRÈS</span><b>{after === null ? 'n/d' : `${after.toFixed(1)}%`}</b></div><div className="compare-delta"><span>GAIN</span><b>{delta === null ? 'n/d' : `${delta > 0 ? '+' : ''}${delta.toFixed(1)} pp`}</b></div></div></div></div>
      <div className="coverage-metrics"><article className="glass-surface"><span>BRANCHES · AVANT</span><b>{branchBefore == null ? 'Non disponible' : `${Number(branchBefore).toFixed(1)}%`}</b><small>Mesure du run de référence</small></article><article className="glass-surface"><span>BRANCHES · APRÈS</span><b>{branchAfter == null ? 'Non disponible' : `${Number(branchAfter).toFixed(1)}%`}</b><small>Mesure du meilleur candidat</small></article><article className="glass-surface"><span>COUVERTURE COMBINÉE · APRÈS</span><b>{(report.combined_coverage_after ?? (report.coverage_after_report || report.execution?.coverage)?.totals?.percent_covered) == null ? 'Non disponible' : `${Number(report.combined_coverage_after ?? (report.coverage_after_report || report.execution?.coverage)?.totals?.percent_covered).toFixed(1)}%`}</b><small>Ratio statements + branches de Coverage.py</small></article><article className="glass-surface"><span>FICHIERS INSTRUMENTÉS</span><b>{Object.keys(files).length || 'Non disponible'}</b><small>{Object.keys(files).length ? 'Détails issus du rapport coverage' : 'Le rapport détaillé par fichier n’est pas exposé pour ce run'}</small></article></div>
      <section className="coverage-files glass-surface"><div className="section-title"><div><span className="eyebrow">SOURCE EVIDENCE</span><h2>Détail par fichier</h2></div></div>{Object.keys(files).length ? <div className="coverage-file-list">{Object.entries(files).map(([name, detail]: [string, any]) => { const line = fileLineCoverage(detail.summary); return <div className="coverage-file-row" key={name}><code>{name}</code><span>{line == null ? 'Lignes n/d' : `${Number(line).toFixed(1)}% lignes`}</span><div className="coverage-bar"><i style={{ width: `${Math.max(0, Math.min(100, Number(line || 0)))}%` }}/></div><small>{detail.summary?.missing_lines ?? '—'} lignes manquantes · combinée {detail.summary?.percent_covered == null ? 'n/d' : `${Number(detail.summary.percent_covered).toFixed(1)}%`}</small></div>; })}</div> : <div className="inline-empty">Aucun détail par fichier n’est présent dans le rapport sauvegardé. Les valeurs manquantes restent affichées comme indisponibles.</div>}</section>
    </> : <div className="empty-state glass-surface"><Activity size={30}/><h2>Aucune mesure de couverture</h2><p>La couverture apparaîtra ici après un run qui a pu exécuter pytest et coverage.</p><span>{history.length ? `${history.length} runs présents dans l’historique` : 'Aucun run enregistré'}</span></div>}
  </section>;
}

function SettingsView({ theme, setTheme, model, setModel, provider, setProvider, baseUrl, setBaseUrl, apiKey, setApiKey, credentialConfigured, temperature, setTemperature, topP, setTopP, maxTokens, setMaxTokens, llmTimeout, setLlmTimeout, rpmLimit, setRpmLimit, tpmLimit, setTpmLimit, connection, setConnection, saveSettings, saveCredential, deleteCredential, testConnection, iterations, setIterations, repairs, setRepairs, timeout, setTimeout, agentProfilesJson, setAgentProfilesJson, backendStatus }: any) {
  return <section className="settings-page"><div className="page-heading"><div><span className="eyebrow">PREFERENCES · LOCAL</span><h1>System <em>settings</em></h1><p>Réglages reliés à l’interface et aux paramètres acceptés par le backend.</p></div><span className={`service-chip ${backendStatus}`}><i/>{backendStatus === 'ready' ? 'Backend connecté' : backendStatus === 'offline' ? 'Backend hors ligne' : 'Vérification…'}</span></div>
    <div className="settings-layout"><div className="settings-nav glass-surface"><a href="#appearance">Apparence</a><a href="#ai-model">Modèle IA</a><a href="#agent-profiles">Profils agents</a><a href="#execution">Exécution</a><a href="#storage">Stockage & compatibilité</a></div><div className="settings-sections">
      <section id="appearance" className="settings-card glass-surface"><div className="settings-heading"><span className="settings-icon violet"><Sun size={17}/></span><div><h2>Appearance</h2><p>Choisis une palette adaptée à ton environnement.</p></div></div><div className="segmented-control" role="group" aria-label="Thème de l’application">{(['light', 'dark', 'system'] as const).map(value => <button key={value} className={theme === value ? 'selected' : ''} aria-pressed={theme === value} onClick={() => setTheme(value)}>{value === 'light' ? 'Clair' : value === 'dark' ? 'Sombre' : 'Système'}</button>)}</div></section>
      <section id="ai-model" className="settings-card glass-surface"><div className="settings-heading"><span className="settings-icon blue"><Sparkles size={17}/></span><div><h2>Fournisseur LLM</h2><p>Ollama local ou API distante compatible Chat Completions. Les limites RPM/TPM configurées sont régulées ensemble entre agents, génération directe et Critique commun.</p></div></div><div className="settings-controls"><label className="settings-field">Fournisseur<select value={provider} onChange={e => setProvider(e.target.value as 'ollama' | 'openai-compatible')}><option value="ollama">Ollama</option><option value="openai-compatible">API distante compatible OpenAI</option></select></label><label className="settings-field">Modèle<input value={model} onChange={e => setModel(e.target.value)} placeholder={provider === 'ollama' ? 'qwen2.5-coder:7b' : 'model-id'}/></label><label className="settings-field">URL API<input value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder={provider === 'ollama' ? 'http://localhost:11434' : 'https://api.example.com/v1'}/></label><label className="settings-field">Temperature<input type="number" min="0" max="2" step="0.1" value={temperature} onChange={e => setTemperature(Number(e.target.value))}/></label><label className="settings-field">Top P (optionnel)<input type="number" min="0.01" max="1" step="0.05" value={topP} onChange={e => setTopP(e.target.value === '' ? '' : Number(e.target.value))}/></label><label className="settings-field">Délai LLM (secondes)<input type="number" min="10" max="3600" value={llmTimeout} onChange={e => setLlmTimeout(Number(e.target.value))}/></label><label className="settings-field">Tokens de sortie<input type="number" min="32" max="8192" value={maxTokens} onChange={e => setMaxTokens(Number(e.target.value))}/></label><label className="settings-field">Limite fournisseur RPM (optionnel)<input type="number" min="1" max="100000" value={rpmLimit} onChange={e => setRpmLimit(e.target.value === '' ? '' : Number(e.target.value))}/></label><label className="settings-field">Limite fournisseur TPM (optionnel)<input type="number" min="1" max="10000000" value={tpmLimit} onChange={e => setTpmLimit(e.target.value === '' ? '' : Number(e.target.value))}/></label></div>{provider === 'openai-compatible' && <div className="settings-controls"><label className="settings-field">Clé API · coffre OS<input type="password" autoComplete="new-password" value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder={credentialConfigured ? 'Clé enregistrée · saisissez pour la remplacer' : 'Saisie uniquement en mémoire'}/></label><button className="button" disabled={!apiKey} onClick={() => void saveCredential().catch((error: Error) => setConnection(`Erreur · ${error.message}`))}>Enregistrer la clé sécurisée</button>{credentialConfigured && <button className="button danger-ghost" onClick={() => void deleteCredential().catch((error: Error) => setConnection(`Erreur · ${error.message}`))}>Supprimer la clé enregistrée</button>}<small>{credentialConfigured ? 'Une clé est configurée dans le coffre système.' : 'Aucune clé API configurée.'}</small></div>}<div className="review-buttons"><button className="button" onClick={() => void saveSettings().catch((error: Error) => setConnection(`Erreur · ${error.message}`))}>Enregistrer la configuration</button><button className="button primary-button" onClick={() => void testConnection().catch((error: Error) => setConnection(`Erreur · ${error.message}`))}>Tester la connexion</button><span className="settings-help">{connection}</span></div></section>
      <section id="agent-profiles" className="settings-card glass-surface"><div className="settings-heading"><span className="settings-icon violet"><ShieldCheck size={17}/></span><div><h2>Profils indépendants par agent</h2><p>Chaque rôle peut hériter du fournisseur global ou remplacer séparément fournisseur, modèle, endpoint, temperature et limites.</p></div></div><label className="settings-field">Overrides JSON des rôles<textarea rows={8} spellCheck={false} value={agentProfilesJson} onChange={e => setAgentProfilesJson(e.target.value)} placeholder={'{\n  "generator": {"provider": "openai-compatible", "model": "model-id", "max_output_tokens": 500, "reasoning_effort": "low"},\n  "critic": {"model": "qwen2.5-coder:7b", "max_output_tokens": 320}\n}'} /></label><small className="settings-help">Champs acceptés : provider, model, base_url, api_key_env, api_key_ref, temperature, top_p, reasoning_effort (low/medium/high), timeout_seconds, num_ctx, num_thread, max_output_tokens, context limits et prompt instructions. Après une réponse tronquée de GPT-OSS sur Groq, la réparation ciblée baisse temporairement le raisonnement à low sans augmenter le budget. La clé elle-même ne peut jamais être saisie dans ce JSON.</small></section>
      <section id="execution" className="settings-card glass-surface"><div className="settings-heading"><span className="settings-icon cyan"><Terminal size={17}/></span><div><h2>Workflow & execution</h2><p>Ces valeurs sont envoyées au backend à chaque nouveau run.</p></div></div><div className="settings-controls"><label className="settings-field">Itérations maximum<input type="number" min={1} max={5} value={iterations} onChange={e => setIterations(Math.max(1, Math.min(5, Number(e.target.value) || 1)))}/></label><label className="settings-field">Tentatives de réparation<input type="number" min={0} max={5} value={repairs} onChange={e => setRepairs(Math.max(0, Math.min(5, Number(e.target.value) || 0)))}/></label><label className="settings-field">Timeout des tests (secondes)<input type="number" min={1} max={1800} value={timeout} onChange={e => setTimeout(Math.max(1, Math.min(1800, Number(e.target.value) || 1)))}/></label></div></section>
      <section id="storage" className="settings-card glass-surface"><div className="settings-heading"><span className="settings-icon green"><Database size={17}/></span><div><h2>Storage & runtime</h2><p>Les runs et décisions restent dans le stockage local du backend desktop.</p></div></div><div className="runtime-facts"><span>Backend local<b>{backendStatus === 'ready' ? 'Connecté' : backendStatus === 'offline' ? 'Indisponible' : 'Inconnu'}</b></span><span>Exécution prise en charge<b>Python · pytest · Docker</b></span><span>Autres langages<b>Détectés, exécution non disponible</b></span><span>Fournisseur LLM / Docker<b>Vérifiés au lancement du workflow</b></span></div></section>
    </div></div>
  </section>;
}

function HistoryView({ history, onOpen, onOpenResults }: any) {
  const metric = (value: unknown, digits = 1) => typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—';
  return <section className="history-page"><div className="page-heading"><div><span className="eyebrow">PERSISTANCE SQLITE</span><h1>Historique des <em>runs</em></h1><p>Les exécutions et décisions sont enregistrées localement.</p></div><History size={28}/></div><div className="history-table"><div className="history-table-head"><span>PROJET · RUN</span><span>STATUT</span><span>DATE</span><span>DURÉE</span><span>LIGNES AVANT → APRÈS</span><span>GÉNÉRÉS</span><span/></div>{history.map((item: any) => <div className="history-row" key={item.id}><button className="history-entry" onClick={() => onOpen(item.id)}><span className="history-project"><Folder size={14}/><b>{PathName(item.project)}</b><code>{item.id}</code>{(item.human_review?.edits || item.human_review?.executions || item.human_review?.revalidations) > 0 && <small>Human review · {item.human_review.edits || 0} edit(s) · {item.human_review.executions || 0} execution(s) · {item.human_review.candidate_validations || 0} candidate(s) groupé(s) · {item.human_review.revalidations || 0} revalidation(s)</small>}</span><span className="history-status"><i className={`status-dot ${item.status}`}/>{item.status}</span><span className="history-date">{item.created_at ? new Date(item.created_at).toLocaleString() : '—'}</span><span className="history-duration">{item.summary?.duration_seconds == null ? '—' : `${Number(item.summary.duration_seconds).toFixed(1)} s`}</span><span className="history-coverage">{item.summary?.coverage_before == null || item.summary?.coverage_after == null ? '—' : item.summary?.coverage_metric_version === '2.0' ? `${metric(item.summary.coverage_before)}% → ${metric(item.summary.coverage_after)}% lignes` : `${metric(item.summary.coverage_before)}% → ${metric(item.summary.coverage_after)}% combinée · ancien rapport`}</span><span className="history-generated">{typeof item.summary?.generated_tests === 'number' ? item.summary.generated_tests : '—'}</span><ChevronRight size={14}/></button><button className="history-results-button" onClick={() => onOpenResults(item.id)}>Test results</button></div>)}{!history.length && <div className="empty-table">Aucun run trouvé dans l’historique.</div>}</div></section>;
}

function ExecutionSummary({ result }: { result: Record<string, any> }) {
  const coverageTotals = typeof result.coverage === 'object' ? result.coverage?.totals || {} : {};
  const lineCoverage = coverageTotals.percent_statements_covered ?? coverageTotals.percent_lines_covered ?? null;
  const branchCoverage = coverageTotals.percent_branches_covered;
  const combinedCoverage = coverageTotals.percent_covered ?? (typeof result.coverage === 'number' ? result.coverage : null);
  const cases = result.test_cases || result.test_results || [];
  const generated = cases.filter((item: any) => item.generated);
  const existing = cases.filter((item: any) => !item.generated);
  const count = (items: any[], status: string) => items.filter((item: any) => item.status === status || item.outcome === status).length;
  const notEvaluated = Math.max(0, Number(result.generated_test_count || Object.keys(result.generated_test_types || {}).length) - generated.length);
  return <><div className="execution-summary"><div><span>COLLECTÉS</span><b>{(result.collected ?? result.collected_tests ?? cases.length) || '—'}</b></div><div><span>RÉUSSIS</span><b className="passed-count">{result.passed ?? result.passed_tests ?? count(cases, 'passed')}</b></div><div><span>ÉCHOUÉS</span><b className="failed-count">{(result.failed ?? result.failed_tests ?? count(cases, 'failed')) + (result.errors ?? count(cases, 'error'))}</b></div><div><span>NON ÉVALUÉS · GÉNÉRÉS</span><b>{notEvaluated}</b></div><div><span>DURÉE</span><b>{Number(result.duration_seconds || 0).toFixed(2)} s</b></div><div className="coverage-result-metrics"><span>COUVERTURE MESURÉE</span><b>Lignes {lineCoverage == null ? '—' : `${Number(lineCoverage).toFixed(1)}%`} · branches {branchCoverage == null ? '—' : `${Number(branchCoverage).toFixed(1)}%`}</b><small>Combinée {combinedCoverage == null ? '—' : `${Number(combinedCoverage).toFixed(1)}%`} · {result.execution_status && result.execution_status !== 'passed' ? 'candidat non validé' : 'preuves disponibles'}</small></div></div>{cases.length > 0 && <div className="execution-population"><span>Existants · {existing.length} collectés · {count(existing, 'passed')} réussis · {count(existing, 'failed') + count(existing, 'error')} échoués · non évalués non consignés</span><span>Générés · {generated.length} collectés · {count(generated, 'passed')} réussis · {count(generated, 'failed') + count(generated, 'error')} échoués · {notEvaluated} non évalués</span><span>Générés unitaires {generated.filter((item: any) => item.test_type === 'unit').length} · intégration {generated.filter((item: any) => item.test_type === 'integration').length} · non classés {generated.filter((item: any) => !['unit','integration'].includes(item.test_type)).length}</span></div>}</>;
}

function ExecutionResultsView({ run, records, selectedId, onSelect, proposals, onRefresh, onDecision, onReview }: any) {
  const selected = records.find((item: ExecutionRecord) => item.id === selectedId && item.run_id === run?.id) || records.find((item: ExecutionRecord) => item.run_id === run?.id) || records[0];
  const result = selected?.result || {};
  const cases = deduplicateCases(result.test_cases || result.test_results || []);
  const linked = (selected?.proposal_ids || []).map((id: string) => proposals.find((proposal: Proposal) => proposal.id === id)).filter(Boolean);
  return <section className="execution-page"><div className="page-heading"><div><span className="eyebrow">PYTEST · DOCKER · RÉSULTATS LOCAUX</span><h1>Test Execution <em>Results</em></h1><p>{run?.project || 'Aucun projet'} · Run {run?.id || '—'} · résultats conservés après redémarrage.</p></div><button className="button secondary-button" onClick={onRefresh}><RefreshCw size={13}/> Actualiser</button></div>
    <div className="execution-layout"><aside className="execution-history"><h2>Exécutions</h2>{records.filter((item: ExecutionRecord) => item.run_id === run?.id).map((item: ExecutionRecord) => <button key={item.id} className={item.id === selected?.id ? 'execution-history-item active' : 'execution-history-item'} onClick={() => onSelect(item.id)}><b>{item.source === 'workflow' ? (item.artifact?.startsWith('baseline/') ? 'Tests de référence' : 'Workflow Docker') : item.source === 'apply_verification' ? 'Vérification Docker après Apply' : `${item.result?.review_origin === 'human_modified' ? 'Human Modified' : 'AI Generated'} · Preview Docker`}</b>{executionIsStale(item, proposals) && <small className="stale-evidence">Version historique · validation périmée</small>}{item.artifact && <small>{item.artifact}</small>}<small>{new Date(item.created_at).toLocaleString()}</small><span>{item.result?.passed ?? item.result?.passed_tests ?? 0} passed · {(item.result?.failed ?? item.result?.failed_tests ?? 0) + (item.result?.errors ?? 0)} failed</span></button>)}{!records.some((item: ExecutionRecord) => item.run_id === run?.id) && <div className="empty-small">Aucun résultat enregistré pour ce run.</div>}</aside>
      <div className="execution-detail">{selected ? <><div className="execution-detail-heading"><div><h2>{selected.source === 'workflow' ? 'Résultats du workflow' : selected.source === 'apply_verification' ? 'Vérification après Apply' : 'Preview des propositions'}</h2><span>{new Date(selected.created_at).toLocaleString()} · code de sortie {result.exit_code ?? '—'}{result.timed_out ? ' · timeout' : ''}</span></div><span className={`execution-status ${result.exit_code === 0 ? 'passed' : 'failed'}`}>{result.exit_code === 0 ? 'PASSED' : 'FAILED'}</span></div>
        <ExecutionSummary result={result}/>
        {result.applied_tests?.length > 0 && <div className="execution-section"><h3>Tests réellement appliqués ({result.applied_tests.length})</h3><div className="case-list">{result.applied_tests.map((item: any) => <article className={`case-row ${item.status}`} key={item.id}><div className="case-main"><span className="case-status">{item.status?.toUpperCase()}</span><code>{item.name}</code><small>{item.origin === 'human_modified' ? 'Human Modified' : 'AI Generated'} · {testTypeLabel(item.test_type)} · v{item.code_revision} · origine {item.source_status}</small><span>→ {item.destination}</span></div></article>)}</div></div>}
        <div className="execution-section"><h3>Détail de chaque test ({cases.length}) · {cases.filter((test: any) => test.test_type === 'unit').length} unitaires · {cases.filter((test: any) => test.test_type === 'integration').length} intégration</h3>{cases.length ? <div className="case-list">{cases.map((test: any, index: number) => { const match = test.generated ? linked.find((proposal: Proposal) => proposal.name === test.name || test.name?.startsWith(`${proposal.name}[`)) : undefined; const kind = test.generated ? 'GÉNÉRÉ' : selected?.artifact?.startsWith('baseline/') ? 'RÉFÉRENCE' : 'EXISTANT'; const acceptAllowed = test.status === 'passed' && proposalHasPassingEvidence(run, match, records); return <article className={`case-row ${test.status}`} key={`${test.classname || test.file || ''}-${test.name}-${index}`}><div className="case-main"><span className={`case-status ${test.status}`}>{test.status.toUpperCase()}</span><code>{test.name}</code><span>{Number(test.duration_seconds || test.duration || 0).toFixed(3)} s</span><small>{kind} · {testTypeLabel(test.test_type)}</small></div>{test.message && <pre className="case-error">{test.message}</pre>}{match && <div className="case-actions"><span>Proposition liée : {match.name}</span><button onClick={() => onReview(match.id)}>Review</button><button disabled={!acceptAllowed} title={!acceptAllowed ? 'Acceptation bloquée : le Critic et le résultat d’exécution doivent valider le test.' : undefined} onClick={() => onDecision(match.id, 'accepted')}>Accept</button><button onClick={() => onDecision(match.id, 'rejected')}>Reject</button></div>}</article>; })}</div> : <p className="empty-small">Le rapport pytest ne contient pas de cas détaillés pour cette exécution.</p>}</div>
        {selected.proposal_ids?.length > 0 && <div className="execution-section"><h3>Propositions de tests reliées</h3><div className="proposal-links">{selected.proposal_ids.map((id: string) => { const proposal = proposals.find((item: Proposal) => item.id === id); const executed = cases.find((test: any) => test.generated && (test.name === proposal?.name || test.name?.startsWith(`${proposal?.name}[`))); const acceptAllowed = executed?.status === 'passed' && proposalHasPassingEvidence(run, proposal, records); return <article key={id}><b>{proposal?.name || id}</b><span>{proposal?.decision || 'pending'} · {proposal?.target || ''}</span><button onClick={() => onReview(id)}>Ouvrir Test Review</button><button disabled={!acceptAllowed} title={!acceptAllowed ? 'Acceptation disponible seulement après réussite du test et validation du Critic.' : undefined} onClick={() => onDecision(id, 'accepted')}>Accept</button><button onClick={() => onDecision(id, 'rejected')}>Reject</button></article>; })}</div></div>}
        {result.failure_details && <div className="execution-section"><h3>Résumé des erreurs</h3><pre className="case-error">{result.failure_details}</pre></div>}{result.output && <details className="execution-section"><summary>Sortie pytest complète / traceback</summary><pre className="pytest-log">{result.output}</pre></details>}
        {(run?.audit || []).filter((event: any) => ['proposal_edit_saved','proposal_reset','proposal_preview_finished','proposal_critic_revalidated','proposal_decided','candidate_validation_finished','apply_completed','proposal_revalidation_started','proposal_revalidation_progress','critic_revalidation_started','proposal_revalidation_llm_unavailable','proposal_revalidation_cancelled','proposal_human_relevance_confirmed','proposal_revalidation_finished','proposal_revalidation_failed','proposal_revalidation_stale'].includes(event.action)).length > 0 && <div className="execution-section"><h3>Historique Human-in-the-Loop</h3><div className="case-list">{run.audit.filter((event: any) => ['proposal_edit_saved','proposal_reset','proposal_preview_finished','proposal_critic_revalidated','proposal_decided','candidate_validation_finished','apply_completed','proposal_revalidation_started','proposal_revalidation_progress','critic_revalidation_started','proposal_revalidation_llm_unavailable','proposal_revalidation_cancelled','proposal_human_relevance_confirmed','proposal_revalidation_finished','proposal_revalidation_failed','proposal_revalidation_stale'].includes(event.action)).slice().reverse().map((event: any) => <article className="case-row" key={event.id}><div className="case-main"><span>{auditActionLabel(event.action)}</span><code>{event.payload.test_id || event.payload.selected?.join(', ') || event.payload.applied_tests?.map((item: any) => item.name).join(', ') || event.payload.tests?.join(', ')}</code><span>v{event.payload.revision ?? Object.values(event.payload.revisions || {})[0] ?? '—'}</span>{event.payload.validation?.score != null && <b>Score sémantique {event.payload.validation.score}/100</b>}{event.action === 'candidate_validation_finished' && <><b>{event.payload.status === 'passed' ? 'Candidat validé' : 'Candidat en échec'}</b><span>Score global candidat {event.payload.candidate_score ?? 'n/a'}</span></>}{event.action === 'apply_completed' && <b>{event.payload.applied_tests?.length || 0} test(s) · {event.payload.files?.join(', ')}</b>}{event.payload.duration_seconds != null && <span>{Number(event.payload.duration_seconds).toFixed(1)} s</span>}{event.payload.llm_error && <small>{event.payload.llm_error}</small>}<small>{new Date(event.created_at).toLocaleString()}</small></div></article>)}</div></div>}
      </> : <div className="empty-editor"><CheckCheck size={30}/><h3>Aucun résultat</h3><p>Exécutez le workflow ou une preview Docker pour créer un rapport pytest.</p></div>}</div>
    </div>
  </section>;
}

export default App;
