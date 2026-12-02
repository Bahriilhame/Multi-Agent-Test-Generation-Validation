import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DiffEditor, Editor } from '@monaco-editor/react';
import {
  Activity, AlertCircle, Check, CheckCheck, ChevronDown, ChevronRight, CircleHelp, Clock3, Code2,
  Command, FileCode2, Files, Folder, History, LayoutDashboard, LoaderCircle, Play, Plus, RefreshCw,
  Search, Settings2, ShieldCheck, Square, Terminal, ThumbsDown, ThumbsUp, X,
} from 'lucide-react';

const API = 'http://127.0.0.1:8765/api';
const desktopToken = window.smarttestDesktop?.token || '';
type Proposal = { id: string; name: string; status: string; decision: string; target: string; filename: string; original_code: string; proposed_code: string; manual_edit?: boolean; source_fingerprint?: string; };
type EventItem = { node: string; status: string; iteration?: number; detail?: string; role?: string; output_summary?: Record<string, unknown>; timestamp?: string };
type Run = { id: string; project: string; status: string; error?: string; run_dir?: string; report?: Record<string, any>; events?: EventItem[]; traces?: any[]; iteration_history?: any[]; ledger?: any[]; proposals?: Proposal[]; logs?: string; critic_responses?: string[] };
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
  environment: 'Préparation environnement', dependencies: 'Dépendances', baseline: 'Tests de référence', analyze: 'Inspection',
  analyst: 'Analyste-Couverture', generator: 'Générateur-Tests', validation: 'Exécuteur Docker', critic: 'Critique-Pertinence',
  retry: 'Itération suivante', repair: 'Réparation ciblée', problem_router: 'Problem Ledger', finalize: 'Rapport final',
};
const statusText: Record<string, string> = { new: 'Nouveau', modified: 'Modifié', deleted: 'Supprimé', unchanged: 'Inchangé', pending: 'En attente', accepted: 'Accepté', rejected: 'Refusé', manual: 'Édition manuelle', applied: 'Appliqué', passed: 'Réussi', failed: 'Échoué' };

function App() {
  const [repoRoot, setRepoRoot] = useState('');
  const [project, setProject] = useState('');
  const [runId, setRunId] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [history, setHistory] = useState<any[]>([]);
  const [files, setFiles] = useState<FileItem[]>([]);
  const [folderPath, setFolderPath] = useState('');
  const [openedFile, setOpenedFile] = useState<{ path: string; content: string } | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [edited, setEdited] = useState('');
  const [view, setView] = useState<'dashboard' | 'review' | 'workflow' | 'history' | 'explorer'>('dashboard');
  const [panel, setPanel] = useState<'terminal' | 'events' | 'critic' | 'results'>('terminal');
  const [panelOpen, setPanelOpen] = useState(true);
  const [query, setQuery] = useState('');
  const [iterations, setIterations] = useState(2);
  const [repairs, setRepairs] = useState(2);
  const [model, setModel] = useState('qwen2.5-coder:7b');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<any>(null);
  const [commandOpen, setCommandOpen] = useState(false);
  const [commandQuery, setCommandQuery] = useState('');
  const [activeTab, setActiveTab] = useState<'diff' | 'file'>('diff');
  const socketRef = useRef<WebSocket | null>(null);
  const editorRef = useRef<any>(null);
  const autoOpenReviewForRun = useRef(false);

  function navigate(next: typeof view) {
    autoOpenReviewForRun.current = false;
    setView(next);
  }

  const refreshHistory = useCallback(async () => { try { setHistory(await api<any[]>('/runs')); } catch (e) { setError((e as Error).message); } }, []);
  const refreshRun = useCallback(async (id: string) => {
    try {
      const data = await api<Run>(`/runs/${id}`); setRun(data);
      if (data.proposals?.length && !selectedId) {
        const first = data.proposals.find(item => item.status !== 'unchanged') || data.proposals[0];
        if (first) { setSelectedId(first.id); setEdited(first.proposed_code); }
      }
      if (data.status === 'completed' || data.status === 'failed' || data.status === 'cancelled') {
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
    api<{ repo_root: string }>('/health').then(result => { setRepoRoot(result.repo_root); if (!project) setProject(result.repo_root); }).catch(e => setError(`Backend indisponible: ${(e as Error).message}`));
    refreshHistory();
  }, [refreshHistory]);

  useEffect(() => {
    if (!runId) return;
    refreshRun(runId);
    const timer = window.setInterval(() => refreshRun(runId), 1400);
    const ws = new WebSocket(`ws://127.0.0.1:8765/api/runs/${runId}/stream${desktopToken ? `?token=${encodeURIComponent(desktopToken)}` : ''}`); socketRef.current = ws;
    ws.onmessage = event => { try { const msg = JSON.parse(event.data); if (msg.type === 'complete') refreshRun(runId); } catch { /* ignore malformed transient messages */ } };
    ws.onerror = () => { /* REST polling remains authoritative */ };
    return () => { window.clearInterval(timer); ws.close(); socketRef.current = null; };
  }, [runId, refreshRun]);

  useEffect(() => {
    if (!project || !['explorer', 'review'].includes(view)) return;
    api<FileItem[]>(`/files?project=${encodeURIComponent(project)}&path=${encodeURIComponent(folderPath)}`).then(setFiles).catch(() => setFiles([]));
  }, [project, view, folderPath]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === 'p') { event.preventDefault(); setCommandOpen(true); }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'j') { event.preventDefault(); setPanelOpen(v => !v); }
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && view === 'review' && runId) { event.preventDefault(); applyTests(); }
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

  async function createRun() {
    setError(''); setNotice(''); setBusy(true); setRun(null); setRunId(null); setSelectedId(null); setPreview(null); autoOpenReviewForRun.current = true;
    try {
      const created = await api<{ run_id: string }>('/runs', { method: 'POST', body: JSON.stringify({ project, model, iterations, repair_attempts: repairs }) });
      setRunId(created.run_id); setView('workflow'); setNotice(`Run ${created.run_id} démarré sur les agents réels.`); refreshHistory();
    } catch (e) { autoOpenReviewForRun.current = false; setBusy(false); setError((e as Error).message); }
  }
  async function loadRun(id: string) { autoOpenReviewForRun.current = false; setError(''); setSelectedId(null); setPreview(null); setRunId(id); setBusy(false); const data = await api<Run>(`/runs/${id}`); setRun(data); setProject(data.project); setView(data.proposals?.length ? 'review' : 'workflow'); }
  async function decide(id: string, decision: string) {
    if (!runId) return;
    try {
      const body: any = { decision };
      if (id === selectedId && edited !== selected?.proposed_code) body.code = edited;
      await api(`/runs/${runId}/proposals/${encodeURIComponent(id)}/decision`, { method: 'POST', body: JSON.stringify(body) });
      await refreshRun(runId); setNotice(`${id}: ${statusText[decision] || decision}. Les fichiers workspace restent inchangés jusqu’à Apply.`);
    } catch (e) { setError((e as Error).message); }
  }
  async function decideAll(decision: string) { for (const item of proposalList.filter(p => p.status !== 'unchanged')) await decide(item.id, decision); }
  async function applyTests() {
    if (!runId) return;
    const accepted = proposalList.filter(item => item.decision === 'accepted').length;
    if (!accepted) { setError('Accepte au moins une proposition avant Apply.'); return; }
    setBusy(true); setError('');
    try { const result = await api<any>(`/runs/${runId}/apply`, { method: 'POST' }); setNotice(`${result.tests.length} test(s) appliqué(s); snapshot ${result.snapshot.slice(0, 8)} créé.`); await refreshRun(runId); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  async function runPreview(all = false) {
    if (!runId) return;
    setBusy(true); setError(''); setPreview(null);
    try { const data = await api<any>(`/runs/${runId}/preview`, { method: 'POST', body: JSON.stringify({ test_ids: all ? proposalList.filter(p => p.decision !== 'rejected').map(p => p.id) : [selectedId] }) }); setPreview(data); setPanel('results'); setPanelOpen(true); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  async function applyAccepted() { await applyTests(); }
  async function openFile(file: FileItem) {
    if (file.directory) { setFolderPath(file.path); setOpenedFile(null); return; }
    try { const data = await api<{ path: string; content: string }>(`/file?project=${encodeURIComponent(project)}&path=${encodeURIComponent(file.path)}`); setOpenedFile(data); setActiveTab('file'); navigate('explorer'); }
    catch (e) { setError((e as Error).message); }
  }
  async function cancelRun() { if (!runId) return; try { await api(`/runs/${runId}/cancel`, { method: 'POST' }); setBusy(false); await refreshRun(runId); } catch (e) { setError((e as Error).message); } }

  const commands = [
    { label: 'Démarrer un run', action: createRun }, { label: 'Ouvrir la revue des tests', action: () => navigate('review') },
    { label: 'Accepter le test sélectionné', action: () => selected && decide(selected.id, 'accepted') },
    { label: 'Refuser le test sélectionné', action: () => selected && decide(selected.id, 'rejected') },
    { label: 'Exécuter la preview Docker', action: () => runPreview(false) }, { label: 'Appliquer les tests acceptés', action: applyAccepted },
    { label: 'Afficher le workflow', action: () => navigate('workflow') }, { label: 'Afficher l’historique', action: () => navigate('history') },
    { label: 'Afficher/masquer le panneau inférieur', action: () => setPanelOpen(v => !v) },
  ].filter(item => item.label.toLowerCase().includes(commandQuery.toLowerCase()));

  return <div className="app-shell">
    <header className="titlebar">
      <div className="brand"><div className="brand-mark"><ShieldCheck size={17}/></div><span>smarttest<span className="brand-accent">.ai</span></span><span className="desktop-tag">DESKTOP</span></div>
        <div className="top-tabs"><button className={view === 'dashboard' ? 'top-tab active' : 'top-tab'} onClick={() => navigate('dashboard')}>Workspace</button><button className={view === 'review' ? 'top-tab active' : 'top-tab'} onClick={() => navigate('review')}>Test Review</button><button className={view === 'workflow' ? 'top-tab active' : 'top-tab'} onClick={() => navigate('workflow')}>Workflow</button></div>
      <button className="command-trigger" onClick={() => setCommandOpen(true)}><Search size={14}/> Rechercher une commande <kbd>Ctrl ⇧ P</kbd></button>
      <button className="icon-button" title="Paramètres du run" onClick={() => navigate('dashboard')}><Settings2 size={16}/></button>
    </header>
    <div className="work-area">
      <nav className="activity-bar" aria-label="Navigation">
        <button title="Dashboard" className={view === 'dashboard' ? 'activity active' : 'activity'} onClick={() => navigate('dashboard')}><LayoutDashboard size={19}/></button>
        <button title="Explorateur de fichiers" className={view === 'explorer' ? 'activity active' : 'activity'} onClick={() => navigate('explorer')}><Files size={19}/></button>
        <button title="Test Review" className={view === 'review' ? 'activity active' : 'activity'} onClick={() => navigate('review')}><Code2 size={19}/>{proposalList.filter(p => p.decision === 'pending' && p.status !== 'unchanged').length > 0 && <i/>}</button>
        <button title="Workflow multi-agent" className={view === 'workflow' ? 'activity active' : 'activity'} onClick={() => navigate('workflow')}><Activity size={19}/></button>
        <button title="Historique des runs" className={view === 'history' ? 'activity active' : 'activity'} onClick={() => { navigate('history'); refreshHistory(); }}><History size={19}/></button>
        <div className="activity-spacer"/><button title="Aide" className="activity"><CircleHelp size={18}/></button>
      </nav>
      <aside className="side-panel">
        <div className="side-heading"><span>{view === 'explorer' ? 'EXPLORATEUR' : view === 'history' ? 'HISTORIQUE' : view === 'review' ? 'PROPOSITIONS' : 'SMARTTEST-AI'}</span><button className="tiny-icon" title="Actualiser" onClick={() => runId ? refreshRun(runId) : refreshHistory()}><RefreshCw size={13}/></button></div>
        {view === 'history' ? <div className="history-list">{history.map(item => <button className="history-row" key={item.id} onClick={() => loadRun(item.id)}><span className={`status-dot ${item.status}`}/><span><b>{PathName(item.project)}</b><small>{item.id} · {item.status}</small></span></button>)}{!history.length && <div className="empty-small">Aucun run enregistré.</div>}</div> : view === 'review' ? <>
          <div className="review-toolbar"><div className="search-box"><Search size={13}/><input placeholder="Filtrer les tests" value={query} onChange={e => setQuery(e.target.value)}/></div><button className="tiny-icon" title="Accepter toutes les propositions" onClick={() => decideAll('accepted')}><CheckCheck size={14}/></button></div>
          <div className="proposal-list">{filtered.map(item => <button key={item.id} className={selectedId === item.id ? 'proposal-row selected' : 'proposal-row'} onClick={() => { setSelectedId(item.id); setEdited(item.proposed_code); setActiveTab('diff'); }}><span className={`proposal-icon ${item.status}`}><FileCode2 size={15}/></span><span className="proposal-info"><b>{item.name}</b><small>{item.target}</small></span><span className={`mini-state ${item.decision}`}>{item.decision === 'pending' ? item.status : item.decision}</span></button>)}{!filtered.length && <div className="empty-small">Les propositions agents apparaîtront ici après le run.</div>}</div>
           <div className="side-bottom"><button className="side-action" onClick={() => decideAll('accepted')}><Check size={14}/> Tout accepter</button><button className="side-action" onClick={() => decideAll('rejected')}><X size={14}/> Tout refuser</button></div>
        </> : <>
          <div className="tree-root"><ChevronDown size={13}/><Folder size={14}/><b>{PathName(project || repoRoot || 'Workspace')}</b></div>
          {folderPath && <button className="tree-item folder-item" onClick={() => setFolderPath(folderPath.includes('/') ? folderPath.slice(0, folderPath.lastIndexOf('/')) : '')}><ChevronRight size={12}/><Folder size={14}/><span>..</span></button>}
          {(files.length ? files : []).slice(0, 250).map(file => file.directory ? <button key={file.path} className="tree-item folder-item" onClick={() => { setFolderPath(file.path); setOpenedFile(null); }}><ChevronRight size={12}/><Folder size={14}/><span>{file.name}</span></button> : <button key={file.path} className={openedFile?.path === file.path ? 'tree-item file-item active' : 'tree-item file-item'} onClick={() => openFile(file)}><span className="tree-indent"/><FileCode2 size={14}/><span>{file.name}</span></button>)}
          {!files.length && <div className="empty-small">Sélectionne un dossier de projet pour parcourir ses fichiers.</div>}
          <div className="side-bottom"><small>Run actif</small><span className="run-id-short">{runId || '—'}</span></div>
        </>}
      </aside>
      <main className="main-column">
        {error && <div className="alert error-alert"><AlertCircle size={15}/><span>{error}</span><button onClick={() => setError('')}><X size={14}/></button></div>}
        {notice && <div className="alert notice-alert"><Check size={15}/><span>{notice}</span><button onClick={() => setNotice('')}><X size={14}/></button></div>}
        {view === 'dashboard' && <Dashboard project={project} setProject={setProject} model={model} setModel={setModel} iterations={iterations} setIterations={setIterations} repairs={repairs} setRepairs={setRepairs} busy={busy} run={run} onRun={createRun} onCancel={cancelRun} onOpenRun={loadRun} history={history} />}
        {view === 'review' && <section className="editor-workspace">
          <div className="breadcrumb"><span>Test Review</span><ChevronRight size={13}/><b>{selected?.target || 'Aucune proposition sélectionnée'}</b>{selected && <span className={`state-badge ${selected.status}`}>{statusText[selected.status] || selected.status}</span>}</div>
          <div className="editor-tabs"><button className={activeTab === 'diff' ? 'editor-tab active' : 'editor-tab'} onClick={() => setActiveTab('diff')}><Code2 size={14}/> Diff Review</button>{openedFile && <button className={activeTab === 'file' ? 'editor-tab active' : 'editor-tab'} onClick={() => setActiveTab('file')}><FileCode2 size={14}/> {openedFile.path}</button>}<div className="editor-tab-actions"><span className="readonly-note">Prévisualisation isolée · aucun fichier modifié</span><button className="icon-button compact" title="Lancer preview du test sélectionné" disabled={!selected || busy} onClick={() => runPreview(false)}><Play size={14}/></button></div></div>
          <div className="editor-body">{activeTab === 'diff' && selected ? <DiffEditor height="100%" language="python" theme="vs-dark" original={selected.original_code || '# Nouveau test — aucun contenu existant'} modified={edited} onMount={editor => { editorRef.current = editor; editor.getModifiedEditor().onDidChangeModelContent(() => setEdited(editor.getModifiedEditor().getValue())); }} options={{ readOnly: false, renderSideBySide: true, minimap: { enabled: false }, fontSize: 13, scrollBeyondLastLine: false, automaticLayout: true, originalEditable: false, wordWrap: 'on', padding: { top: 12 } }} /> : activeTab === 'file' && openedFile ? <Editor height="100%" language={openedFile.path.endsWith('.py') ? 'python' : 'plaintext'} theme="vs-dark" value={openedFile.content} options={{ readOnly: true, minimap: { enabled: false }, fontSize: 13, automaticLayout: true }} /> : <div className="empty-editor"><Code2 size={30}/><h3>{proposalList.length ? 'Sélectionne un test à inspecter' : 'Revue en attente du pipeline'}</h3><p>Le candidat, son contexte d'exécution et les décisions seront présentés ici.</p></div>}</div>
          {selected && <div className="review-footer"><div className="review-reason"><span className="footer-label">SOURCE & VALIDATION</span><span>{run?.report?.critic?.feedback?.find((item: string) => item.includes(selected.name)) || `Proposition ${statusText[selected.status]?.toLowerCase() || selected.status} par SmartTest-AI.`}</span><small>{selected.decision === 'accepted' ? 'Accepté · en attente de Apply' : selected.decision === 'rejected' ? 'Refusé · sera ignoré' : 'La réussite des tests ne vaut pas acceptation automatique.'}</small></div><div className="review-buttons"><button className="button danger-ghost" onClick={() => decide(selected.id, 'rejected')}><ThumbsDown size={14}/> Refuser</button><button className="button accept-button" onClick={() => decide(selected.id, 'accepted')}><ThumbsUp size={14}/> Accepter</button><button className="button primary-button" disabled={busy || !proposalList.some(item => item.decision === 'accepted')} onClick={applyTests}><CheckCheck size={14}/> Appliquer les tests acceptés ({proposalList.filter(item => item.decision === 'accepted').length})</button></div></div>}
        </section>}
        {view === 'workflow' && <Workflow run={run} steps={currentSteps} busy={busy} onCancel={cancelRun} onOpenReview={() => navigate('review')} />}
        {view === 'history' && <HistoryView history={history} onOpen={loadRun} />}
        {view === 'explorer' && <section className="file-workspace"><div className="breadcrumb"><span>Explorer</span><ChevronRight size={13}/><b>{openedFile?.path || 'Workspace files'}</b></div><div className="editor-body">{openedFile ? <Editor height="100%" language={openedFile.path.endsWith('.py') ? 'python' : 'plaintext'} theme="vs-dark" value={openedFile.content} options={{ readOnly: true, minimap: { enabled: false }, fontSize: 13, automaticLayout: true }} /> : <div className="empty-editor"><Files size={30}/><h3>Explorateur du projet</h3><p>Choisis un fichier dans le panneau de gauche.</p></div>}</div></section>}
        {panelOpen && <section className="bottom-panel"><div className="panel-heading"><div className="panel-tabs"><button className={panel === 'terminal' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('terminal')}><Terminal size={13}/> TERMINAL</button><button className={panel === 'events' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('events')}><Activity size={13}/> ÉVÉNEMENTS</button><button className={panel === 'results' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('results')}><CheckCheck size={13}/> RÉSULTATS</button><button className={panel === 'critic' ? 'panel-tab active' : 'panel-tab'} onClick={() => setPanel('critic')}><ShieldCheck size={13}/> CRITIQUE</button></div><button className="tiny-icon" title="Masquer le panneau (Ctrl+J)" onClick={() => setPanelOpen(false)}><X size={14}/></button></div>
          <div className="panel-content">{panel === 'terminal' && <pre className="terminal-output">{run?.logs || 'Sortie du processus SmartTest-AI en attente…'}{busy && <span className="cursor"> ▋</span>}</pre>}{panel === 'events' && <div className="event-feed">{[...activeEvents].reverse().map((event, index) => <div className="event-row" key={`${event.timestamp}-${index}`}><span className={`event-mark ${event.status}`}/><time>{event.timestamp ? new Date(event.timestamp).toLocaleTimeString() : '--:--'}</time><b>{nodeLabel[event.node] || event.node}</b><span>{event.detail || event.output_summary?.execution_status as string || event.status}</span></div>)}</div>}{panel === 'results' && <pre className="result-output">{preview ? JSON.stringify({execution_status: preview.execution_status, exit_code: preview.exit_code, passed: preview.passed, failed: preview.failed, coverage: preview.coverage, failure_details: preview.failure_details}, null, 2) : run?.report?.execution ? JSON.stringify({status: run.report.execution.execution_status, passed: run.report.execution.passed_tests, failed: run.report.execution.failed_tests, coverage: run.report.coverage_after}, null, 2) : 'Aucun résultat de preview ou de run.'}</pre>}{panel === 'critic' && <pre className="result-output">{run?.critic_responses?.join('\n\n---\n\n') || JSON.stringify(run?.report?.critic || {}, null, 2)}</pre>}</div>
        </section>}
        {!panelOpen && <button className="show-panel" onClick={() => setPanelOpen(true)}><ChevronDown size={14}/> Afficher le panneau</button>}
      </main>
      <aside className="workflow-rail"><div className="rail-title"><Activity size={14}/> WORKFLOW</div>{currentSteps.slice(-8).map((step, index) => <div className="rail-step" key={`${step.node}-${index}`}><span className={`rail-dot ${step.status}`}>{step.status === 'running' ? <LoaderCircle size={11} className="spin"/> : step.status === 'completed' ? <Check size={10}/> : step.status === 'failed' ? <X size={10}/> : null}</span><div><b>{nodeLabel[step.node] || step.node}</b><small>{step.status === 'running' ? 'En cours' : step.status === 'completed' ? step.output_summary?.execution_status as string || 'Terminé' : step.status === 'failed' ? 'Erreur' : 'En attente'}</small></div></div>)}{!currentSteps.length && <div className="rail-empty">Les étapes s’affichent pendant et après un run réel.</div>}
        <div className="rail-metrics"><span>COUVERTURE</span><b>{run?.report?.coverage_after != null ? `${Number(run.report.coverage_after).toFixed(1)}%` : '—'}</b><span>CRITIC SCORE</span><b>{run?.report?.critic?.score != null ? `${run.report.critic.score}/100` : '—'}</b><span>TESTS GÉNÉRÉS</span><b>{(run?.report?.critic?.test_functions ?? proposalList.length) || '—'}</b></div>
      </aside>
    </div>
    <footer className="statusbar"><span><span className={`status-dot ${run?.status || 'idle'}`}/>{run?.status || 'Prêt'}</span><span>{project || repoRoot}</span><span>{runId || 'Aucun run sélectionné'}</span><button onClick={() => setPanelOpen(v => !v)}><Terminal size={12}/> Panneau <kbd>Ctrl J</kbd></button></footer>
    {commandOpen && <div className="modal-scrim" onMouseDown={() => setCommandOpen(false)}><div className="command-palette" onMouseDown={e => e.stopPropagation()}><div className="command-input"><Command size={16}/><input autoFocus placeholder="Saisir une commande…" value={commandQuery} onChange={e => setCommandQuery(e.target.value)}/><kbd>ESC</kbd></div>{commands.map(command => <button key={command.label} onClick={() => { command.action(); setCommandOpen(false); setCommandQuery(''); }}><Command size={13}/>{command.label}</button>)}</div></div>}
  </div>;
}

function PathName(value: string) { return value ? value.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || value : '—'; }

function Dashboard(props: any) {
  return <div className="dashboard-scroll"><div className="welcome-line"><div><span className="eyebrow">TEST INTELLIGENCE WORKSPACE</span><h1>Bonjour, <em>SmartTest</em></h1><p>Pilote les agents, inspecte les propositions et décide ce qui entre dans ton projet.</p></div><div className="welcome-glyph"><ShieldCheck size={54}/><span className="orbit orbit-one"/><span className="orbit orbit-two"/></div></div>
    <div className="dashboard-grid"><section className="run-config"><div className="section-title"><div><span className="eyebrow">NOUVELLE EXÉCUTION</span><h2>Configurer le workflow</h2></div><span className="local-pill"><i/> LOCAL</span></div>
      <label className="field-label">Projet Python</label><div className="project-input"><Folder size={16}/><input aria-label="Projet Python" value={props.project} onChange={e => props.setProject(e.target.value)} placeholder="C:\\chemin\\vers\\projet"/><button title="Utiliser le dépôt SmartTest-AI" onClick={() => props.setProject(props.project || '')}><ChevronDown size={14}/></button></div>
      <div className="field-row"><div><label className="field-label">Modèle Ollama</label><div className="select-wrap"><select value={props.model} onChange={e => props.setModel(e.target.value)}><option>qwen2.5-coder:7b</option><option>qwen2.5-coder:14b</option><option>deepseek-coder:6.7b</option><option>codellama:7b</option></select><ChevronDown size={14}/></div></div><div><label className="field-label">Itérations</label><div className="number-control"><button aria-label="Diminuer itérations" onClick={() => props.setIterations(Math.max(1, props.iterations - 1))}>−</button><span>{props.iterations}</span><button aria-label="Augmenter itérations" onClick={() => props.setIterations(Math.min(5, props.iterations + 1))}>+</button></div></div><div><label className="field-label">Réparations</label><div className="number-control"><button aria-label="Diminuer réparations" onClick={() => props.setRepairs(Math.max(0, props.repairs - 1))}>−</button><span>{props.repairs}</span><button aria-label="Augmenter réparations" onClick={() => props.setRepairs(Math.min(5, props.repairs + 1))}>+</button></div></div></div>
      <div className="pipeline-hint"><div className="pipeline-node"><span>01</span><b>Analyste</b></div><i/><div className="pipeline-node"><span>02</span><b>Génération</b></div><i/><div className="pipeline-node"><span>03</span><b>Docker</b></div><i/><div className="pipeline-node"><span>04</span><b>Critique</b></div></div>
      <div className="run-config-footer"><span><ShieldCheck size={14}/> Tests agents isolés dans Docker</span><button className="button primary-button" disabled={props.busy || !props.project} onClick={props.onRun}>{props.busy ? <><LoaderCircle size={15} className="spin"/> En cours…</> : <><Play size={14} fill="currentColor"/> Lancer le workflow</>}</button></div>
      {props.busy && <button className="cancel-link" onClick={props.onCancel}><Square size={12} fill="currentColor"/> Interrompre le run</button>}
    </section>
    <div className="dashboard-side"><section className="metric-card"><div className="metric-icon"><Activity size={17}/></div><span className="eyebrow">DERNIÈRE COUVERTURE</span><b>{props.run?.report?.coverage_after != null ? `${Number(props.run.report.coverage_after).toFixed(1)}%` : '—'}</b><small>{props.run?.report?.coverage_before != null ? `Avant ${Number(props.run.report.coverage_before).toFixed(1)}%` : 'Pas encore de run'}</small></section><section className="metric-card accent-card"><div className="metric-icon"><ShieldCheck size={17}/></div><span className="eyebrow">REVUE CRITIQUE</span><b>{props.run?.report?.critic?.score != null ? `${props.run.report.critic.score}` : '—'}</b><small>{props.run?.report?.critic?.accepted ? 'Évaluation acceptée' : props.run?.report?.status || 'Attend le workflow'}</small></section></div></div>
    <section className="recent-section"><div className="section-title"><div><span className="eyebrow">ACTIVITÉ LOCALE</span><h2>Runs récents</h2></div><button className="text-button" onClick={() => props.history.length && props.onOpenRun(props.history[0].id)}>Afficher le dernier <ChevronRight size={14}/></button></div><div className="recent-table"><div className="table-head"><span>PROJET</span><span>RUN ID</span><span>STATUT</span><span>DATE</span><span/></div>{props.history.slice(0, 4).map((item: any) => <button className="table-row" key={item.id} onClick={() => props.onOpenRun(item.id)}><span><Folder size={14}/>{PathName(item.project)}</span><code>{item.id}</code><span><i className={`status-dot ${item.status}`}/>{item.status}</span><span>{new Date(item.created_at).toLocaleString()}</span><ChevronRight size={14}/></button>)}{!props.history.length && <div className="empty-table">Les exécutions apparaîtront ici.</div>}</div></section>
  </div>;
}

function Workflow({ run, steps, busy, onCancel, onOpenReview }: any) {
  const summary = run?.report || {};
  return <section className="workflow-page"><div className="page-heading"><div><span className="eyebrow">AGENT ORCHESTRATION</span><h1>Workflow <em>multi-agent</em></h1><p>Étapes, transmissions et preuves issues du pipeline LangGraph existant.</p></div>{busy && <button className="button danger-ghost" onClick={onCancel}><Square size={13}/> Interrompre</button>}</div>
    <div className="workflow-summary"><div><span>ÉTAT DU RUN</span><b className={`run-status ${run?.status || 'pending'}`}>{run?.status || 'En préparation'}</b></div><div><span>COUVERTURE</span><b>{summary.coverage_after != null ? `${Number(summary.coverage_after).toFixed(1)}%` : '—'}</b></div><div><span>TESTS GÉNÉRÉS</span><b>{summary.critic?.test_functions ?? '—'}</b></div><div><span>CRITIQUE</span><b>{summary.critic?.score ?? '—'}{summary.critic?.score != null ? '/100' : ''}</b></div></div>
    <div className="workflow-content"><div className="timeline">{steps.map((step: EventItem, index: number) => <article className="timeline-row" key={`${step.node}-${step.iteration}-${index}`}><div className="timeline-track"><span className={`timeline-node ${step.status}`}>{step.status === 'running' ? <LoaderCircle size={15} className="spin"/> : step.status === 'completed' ? <Check size={14}/> : step.status === 'failed' ? <X size={14}/> : <Clock3 size={13}/>}</span>{index < steps.length - 1 && <i/>}</div><div className="timeline-card"><div><b>{nodeLabel[step.node] || step.node}</b><span className={`mini-state ${step.status}`}>{step.status === 'running' ? 'En cours' : step.status === 'completed' ? 'Terminé' : step.status}</span></div><p>{step.role || step.detail || `Étape ${step.node} du graphe LangGraph.`}</p><small>{step.output_summary ? JSON.stringify(step.output_summary) : step.detail || `Itération ${step.iteration ?? 0}`}</small></div></article>)}{!steps.length && <div className="empty-editor"><Activity size={28}/><h3>Aucune étape pour l’instant</h3><p>Lance un run pour suivre les vrais agents et leurs événements.</p></div>}</div>
      <aside className="workflow-evidence"><h3>Preuves du run</h3><div className="evidence-item"><span>Problem Ledger</span><b>{run?.ledger?.length ?? 0} problème(s)</b></div><div className="evidence-item"><span>Historique itérations</span><b>{run?.iteration_history?.length ?? 0}</b></div><div className="evidence-item"><span>Ollama / Docker</span><b>{run?.report?.configuration?.model || 'qwen2.5-coder:7b'} · {run?.report?.execution?.execution_status || '—'}</b></div><div className="evidence-item"><span>Raison d’arrêt</span><b>{summary.stop_reason || '—'}</b></div>{run?.proposals?.length > 0 && <button className="button primary-button full-button" onClick={onOpenReview}><Code2 size={14}/> Examiner les propositions</button>}</aside></div>
  </section>;
}

function HistoryView({ history, onOpen }: any) {
  return <section className="history-page"><div className="page-heading"><div><span className="eyebrow">PERSISTANCE SQLITE</span><h1>Historique des <em>runs</em></h1><p>Les exécutions et décisions sont enregistrées localement.</p></div><History size={28}/></div><div className="recent-table"><div className="table-head"><span>PROJET</span><span>RUN ID</span><span>STATUT</span><span>CRÉÉ</span><span/></div>{history.map((item: any) => <button className="table-row" key={item.id} onClick={() => onOpen(item.id)}><span><Folder size={14}/>{PathName(item.project)}</span><code>{item.id}</code><span><i className={`status-dot ${item.status}`}/>{item.status}</span><span>{new Date(item.created_at).toLocaleString()}</span><ChevronRight size={14}/></button>)}{!history.length && <div className="empty-table">Aucun run trouvé dans l’historique.</div>}</div></section>;
}

export default App;
