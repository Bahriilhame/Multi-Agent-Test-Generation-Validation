import { useEffect, useMemo, useState } from 'react';
import { Download, FileText, LoaderCircle, Play, RefreshCw, Square, XCircle } from 'lucide-react';

const API = 'http://127.0.0.1:8765/api/benchmarks';
const token = window.smarttestDesktop?.token || '';
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, { ...init, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(init?.headers || {}) } });
  if (!response.ok) { let reason = `${response.status} ${response.statusText}`; try { reason = (await response.json()).detail || reason; } catch { /* text fallback */ } throw new Error(reason); }
  return response.json();
}
const PILOT = { humaneval: ['HumanEval/127', 'HumanEval/124', 'HumanEval/130'], mbpp: ['16', '453', '117'], swebench: ['django__django-13551'] };
type Catalog = { benchmarks: any[]; pilot: any; output_root: string; history: any[] };
type Job = { id: string; status: string; config: any; manifest: any; instances: any[]; events: any[]; artifacts: string[]; candidate_reviews?: any[]; launcher_log: string; current_activity?: string; progress: { done: number; total: number; percent: number }; result: any; run_dir: string; error?: string };
type Props = { theme?: string; settings?: any; agentProfilesJson?: string; onContextChange?: (value: { job: Job | null }) => void };

export default function BenchmarksView(props: Props) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [config, setConfig] = useState<any>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [reviewingCandidate, setReviewingCandidate] = useState('');
  const [idsText, setIdsText] = useState('');
  const [profilesText, setProfilesText] = useState('{}');
  const [activeTab, setActiveTab] = useState<'overview'|'configure'|'progress'|'results'|'history'>('overview');
  const [artifact, setArtifact] = useState<{ path: string; content: string } | null>(null);
  const [instanceQuery, setInstanceQuery] = useState('');
  const [instancePage, setInstancePage] = useState(0);
  const [historyQuery, setHistoryQuery] = useState('');
  const [historyStatus, setHistoryStatus] = useState('all');
  const [resultFilter, setResultFilter] = useState({ benchmark: 'all', strategy: 'all', query: '' });
  const active = job && ['running','queued'].includes(job.status);

  const refreshCatalog = async () => { try { setError(''); setCatalog(await request<Catalog>('')); } catch (e: any) { setError(e.message); } };
  const loadJob = async (id: string, select = true) => { try { setError(''); const next = await request<Job>(`/experiments/${encodeURIComponent(id)}`); setJob(next); if (select) { setConfig(next.config); setProfilesText(JSON.stringify(next.config.agent_profiles || {}, null, 2)); const selection = next.config.selection || {}; setIdsText(next.config.benchmark === 'all' ? Object.entries(selection).flatMap(([benchmark, ids]: any) => ids.map((value: string) => `${benchmark}:${value}`)).join('\n') : Object.values(selection).flat().join('\n')); setActiveTab('progress'); setArtifact(null); } } catch (e: any) { setError(e.message); } };
  useEffect(() => { refreshCatalog(); request<any>('/config').then(c => { setConfig(c); setProfilesText(JSON.stringify(c.agent_profiles || {}, null, 2)); }).catch((e: any) => setError(e.message)); }, []);
  useEffect(() => { if (!config || !props.settings?.provider || !props.settings?.model) return; setConfig((old: any) => ({ ...old, provider: props.settings.provider, model: props.settings.model, base_url: props.settings.base_url || old.base_url })); if (props.agentProfilesJson) { try { const saved = JSON.parse(props.agentProfilesJson); if (Object.keys(saved).length) setProfilesText(JSON.stringify(saved, null, 2)); } catch { /* validated before launching */ } } }, [props.settings?.provider, props.settings?.model, props.settings?.base_url, props.agentProfilesJson]);
  useEffect(() => { props.onContextChange?.({ job }); }, [job]);
  useEffect(() => { if (!job?.id || !active) return; const timer = window.setInterval(() => loadJob(job.id, false), 1400); return () => window.clearInterval(timer); }, [job?.id, active]);
  const totals = useMemo(() => job?.instances?.flatMap(x => Object.entries(x.strategies || {}).map(([strategy, record]: any) => ({ benchmark: x.benchmark, id: x.task_id, strategy, ...record }))) || [], [job]);
  const filteredTotals = useMemo(() => totals.filter(row => (resultFilter.benchmark === 'all' || row.benchmark === resultFilter.benchmark) && (resultFilter.strategy === 'all' || row.strategy === resultFilter.strategy) && `${row.benchmark}/${row.id}`.toLowerCase().includes(resultFilter.query.toLowerCase())), [totals, resultFilter]);

  async function launch(resume = false) {
    setError(''); setNotice('');
    try {
      let payload: any;
      if (resume && job) payload = job.config;
      else {
        payload = buildPayload();
      }
      const result = await request<any>(resume && job ? `/experiments/${encodeURIComponent(job.id)}/resume` : '/experiments', { method: 'POST', body: JSON.stringify(payload) });
      setNotice(resume ? 'Reprise explicite lancée avec la configuration d’origine.' : 'Lanceur de benchmarks démarré.'); await loadJob(result.id); await refreshCatalog();
    } catch (e: any) { setError(e instanceof SyntaxError ? `Profils agent invalides : ${e.message}` : e.message); }
  }
  async function cancel() { if (!job) return; try { setJob(await request<Job>(`/experiments/${encodeURIComponent(job.id)}/cancel`, { method: 'POST' })); setNotice('Expérience interrompue; reprise manuelle disponible.'); } catch (e: any) { setError(e.message); } }
  async function reevaluateCandidate(row: any) {
    if (!job) return;
    const key = `${row.benchmark}/${row.id}/${row.strategy}`;
    setReviewingCandidate(key); setError(''); setNotice('Réévaluation du Critique commun sur les preuves archivées; aucun workflow ni Docker ne sera relancé.');
    try {
      const result = await request<any>(`/experiments/${encodeURIComponent(job.id)}/reevaluate-candidate`, { method: 'POST', body: JSON.stringify({ benchmark: row.benchmark, task_id: row.id, strategy: row.strategy }) });
      await loadJob(job.id, false);
      setNotice(`Réévaluation archivée ${result.review_id} terminée · ${result.assessment?.status || 'incertaine'} · Docker exécuté : non.`);
    } catch (e: any) { setError(e.message); }
    finally { setReviewingCandidate(''); }
  }
  async function openArtifact(path: string) { try { setArtifact(await request(`/experiments/${encodeURIComponent(job!.id)}/artifact?path=${encodeURIComponent(path)}`)); } catch (e: any) { setError(e.message); } }
  const download = async (format: string) => { if (!job) return; try { const response = await fetch(`${API}/experiments/${encodeURIComponent(job.id)}/export/${format}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} }); if (!response.ok) throw new Error(`${response.status} ${response.statusText}`); const url = URL.createObjectURL(await response.blob()); const a = document.createElement('a'); a.href = url; a.download = `${job.id}.${format}`; a.click(); URL.revokeObjectURL(url); } catch (e: any) { setError(e.message); } };
  const changeModel = (model: string) => { const previous = config.model; set('model', model); try { const profiles = JSON.parse(profilesText); for (const profile of Object.values(profiles) as any[]) if (profile.model === previous) profile.model = model; setProfilesText(JSON.stringify(profiles, null, 2)); } catch { /* JSON is validated before launch */ } };
  const changeProvider = (provider: string) => { const next = provider === 'ollama' ? { provider, model: 'qwen2.5-coder:7b', base_url: 'http://localhost:11434' } : { provider, model: 'openai/gpt-oss-120b', base_url: 'https://api.groq.com/openai/v1' }; const previous = config.model; setMany(next); try { const profiles = JSON.parse(profilesText); for (const profile of Object.values(profiles) as any[]) { if (profile.model === previous || profile.provider === config.provider) profile.model = next.model; profile.provider = provider; profile.base_url = next.base_url; } setProfilesText(JSON.stringify(profiles, null, 2)); } catch { /* JSON is validated before launch */ } };
  const chosenBenchmark = config?.benchmark === 'pilot7' ? 'all' : config?.benchmark;
  const selectable = (catalog?.benchmarks || []).filter(item => chosenBenchmark === 'all' || item.id === chosenBenchmark).flatMap(item => item.available_instances.map((id: string) => ({ benchmark: item.id, id })));
  const matchedInstances = selectable.filter(item => `${item.benchmark}:${item.id}`.toLowerCase().includes(instanceQuery.toLowerCase()));
  const pageSize = 50;
  const visibleInstances = matchedInstances.slice(instancePage * pageSize, (instancePage + 1) * pageSize);
  const selectedIds = idsText.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  function toggleInstance(benchmark: string, id: string) {
    const full = chosenBenchmark === 'all' ? `${benchmark}:${id}` : id;
    setIdsText(selectedIds.includes(full) ? selectedIds.filter(item => item !== full).join('\n') : [...selectedIds, full].join('\n'));
  }
  function set(key: string, value: any) { setError(''); setNotice(''); setConfig((old: any) => ({ ...old, [key]: value })); }
  const setMany = (values: Record<string, any>) => { setError(''); setNotice(''); setConfig((old: any) => ({ ...old, ...values })); };
  function buildPayload() {
    if (!config) throw new Error('La configuration n’est pas encore chargée.');
    let profiles = JSON.parse(profilesText);
    const selectedBenchmark = config.benchmark || 'pilot7';
    let selection: any = undefined;
    if (selectedBenchmark !== 'pilot7') {
      if (selectedBenchmark === 'all') {
        const map = new Map<string, string[]>();
        for (const raw of idsText.split(/\r?\n/).map(value => value.trim()).filter(Boolean)) {
          const divider = raw.indexOf(':');
          if (divider <= 0 || !['humaneval','mbpp','swebench'].includes(raw.slice(0, divider))) throw new Error('Pour plusieurs corpus, préfixe chaque ID par humaneval:, mbpp: ou swebench:.');
          const name = raw.slice(0, divider), id = raw.slice(divider + 1);
          if (!id) throw new Error(`Identifiant officiel vide pour ${name}.`);
          map.set(name, [...(map.get(name) || []), id]);
        }
        selection = Object.fromEntries(map);
        if (!Object.keys(selection).length) selection = { humaneval: [], mbpp: [], swebench: [] };
      } else selection = { [selectedBenchmark]: idsText.split(/\r?\n/).map(value => value.trim()).filter(Boolean) };
    }
    const savedProfiles = props.agentProfilesJson ? JSON.parse(props.agentProfilesJson) : {};
    if (!Object.keys(profiles).length) profiles = {};
    return { ...config, benchmark: selectedBenchmark, selection, agent_profiles: { ...profiles, ...savedProfiles } };
  }

  return <section className="benchmarks-page">
    <header className="benchmark-heading"><div><span className="eyebrow">EXPÉRIMENTATION REPRODUCTIBLE</span><h1>Benchmark <em>Laboratory</em></h1><p>HumanEval · MBPP · SWE-bench — protocole de génération et validation de tests, distinct des scores officiels.</p></div><button className="button" onClick={refreshCatalog}><RefreshCw size={14}/> Actualiser</button></header>
    <nav className="benchmark-tabs" aria-label="Benchmark sections">{(['overview','configure','progress','results','history'] as const).map((tab, i) => <button key={tab} className={activeTab === tab ? 'active' : ''} onClick={() => setActiveTab(tab)}>{['Vue d’ensemble','Configuration','Suivi','Résultats','Historique'][i]}</button>)}</nav>
    {error && <div className="benchmark-alert error">{error}<button onClick={() => setError('')} aria-label="Fermer"><XCircle size={14}/></button></div>}{notice && <div className="benchmark-alert">{notice}</div>}
    {activeTab === 'overview' && <div className="benchmark-content">
      <div className="benchmark-card featured"><div><span className="eyebrow">CORPUS GELÉ</span><h2>Pilote reproductible · 7 instances</h2><p>HumanEval/127, 124, 130 · MBPP/16, 453, 117 · SWE-bench django__django-13551. Seed 42, suites visibles partielles pour HE/MBPP, environnement SWE officiel.</p></div><button className="button primary-button" onClick={() => { setMany({ benchmark: 'pilot7' }); setIdsText(''); setActiveTab('configure'); }}><Play size={14}/> Configurer ce pilote</button><button className="button" onClick={() => { setMany({ benchmark: 'swebench', limit: 5, seed: 42, selection: null }); setIdsText(''); setActiveTab('configure'); }}>SWE-bench · 5 tirages seed 42</button></div>
      <div className="benchmark-grid">{(catalog?.benchmarks || []).map(item => <article className="benchmark-card" key={item.id}><div className="benchmark-card-title"><h3>{item.name}</h3><span className={`readiness ${item.readiness}`}>{item.readiness === 'ready' ? 'Données locales' : item.readiness === 'missing_local_dataset' ? 'Dataset absent localement' : 'Disponibilité non vérifiée'}</span></div><p>{item.dataset}</p><small>{item.version}</small><div className="pilot-ids">Instances pilote : {(item.known_pilot_instances || []).join(', ')}</div>{item.dataset_size_bytes != null && <small>{item.dataset_size_bytes.toLocaleString()} bytes · empreinte calculée au lancement</small>}</article>)}</div>
      <div className="benchmark-card"><h3>Résultats enregistrés</h3><p>Les chiffres ne sont affichés que lorsqu’ils existent dans les manifestes et rapports enregistrés.</p><HistoryTable rows={catalog?.history || []} onOpen={loadJob}/></div>
    </div>}
    {activeTab === 'configure' && config && <div className="benchmark-content">
      <div className="benchmark-card benchmark-readiness"><b>Disponibilité, sans préparation de ressources</b>{(catalog?.benchmarks || []).filter(item => config.benchmark === 'all' || config.benchmark === 'pilot7' || item.id === config.benchmark).map(item => <span key={item.id}>{item.name}: {item.readiness === 'ready' ? 'dataset local présent' : item.readiness === 'missing_local_dataset' ? 'dataset absent localement' : 'disponibilité non vérifiée (aucun téléchargement)'}</span>)}<span>Docker n’est pas interrogé par cet écran; sa disponibilité n’est donc pas vérifiée ici.</span></div>
      <div className="benchmark-card"><div className="benchmark-form-grid"><label>Corpus<select value={config.benchmark} onChange={e => set('benchmark', e.target.value)}><option value="pilot7">Pilote gelé · 7 instances</option><option value="all">Les trois benchmarks</option><option value="humaneval">HumanEval</option><option value="mbpp">MBPP</option><option value="swebench">SWE-bench Lite</option></select></label><label>Instances aléatoires / benchmark<input type="number" min="1" max="100" value={config.limit} onChange={e => set('limit', Number(e.target.value))}/></label><label>Seed<input type="number" value={config.seed} onChange={e => set('seed', Number(e.target.value))}/></label><label>Stratégies<select value={config.strategies.join(',')} onChange={e => set('strategies', e.target.value.split(','))}><option value="reference,direct,multiagent">Référence + LLM direct + multi-agent</option><option value="direct,multiagent">LLM direct + multi-agent</option><option value="reference,multiagent">Référence + multi-agent</option><option value="reference,direct">Référence + LLM direct</option></select></label>
        {config.benchmark !== 'pilot7' && <label className="wide">IDs exacts · un ID par ligne {config.benchmark === 'all' && '(préfixer benchmark:)' }<textarea rows={4} value={idsText} onChange={e => { setError(''); setNotice(''); setIdsText(e.target.value); }} placeholder={config.benchmark === 'all' ? 'humaneval:HumanEval/127\nmbpp:16\nswebench:django__django-13551' : '16'} /><small>Les listes ci-dessous proviennent uniquement des datasets déjà présents localement; aucun téléchargement ne sera lancé par cette vue. Laisser vide sélectionne aléatoirement le nombre demandé avec la seed configurée.</small></label>}
        {config.benchmark !== 'pilot7' && selectable.length > 0 && <div className="wide benchmark-instance-picker"><input aria-label="Rechercher une instance" placeholder="Rechercher ou filtrer les instances officielles…" value={instanceQuery} onChange={e => { setInstancePage(0); setInstanceQuery(e.target.value); }}/><small>{matchedInstances.length} instances disponibles · {selectedIds.length} sélectionnées · page {instancePage + 1}/{Math.max(1, Math.ceil(matchedInstances.length / pageSize))}</small><div>{visibleInstances.map(item => { const full = chosenBenchmark === 'all' ? `${item.benchmark}:${item.id}` : item.id; return <label key={full}><input type="checkbox" checked={selectedIds.includes(full)} onChange={() => toggleInstance(item.benchmark, item.id)}/><code>{full}</code></label>; })}</div><div className="picker-pagination"><button className="button" disabled={instancePage === 0} onClick={() => setInstancePage(value => Math.max(0, value - 1))}>Précédent</button><button className="button" disabled={(instancePage + 1) * pageSize >= matchedInstances.length} onClick={() => setInstancePage(value => value + 1)}>Suivant</button></div>{config.benchmark === 'mbpp' && selectable.some(item => item.id === '16') && <button className="button" onClick={() => { setIdsText('16'); setError(''); setNotice(''); }}>Sélectionner MBPP/16</button>}</div>}
        <label>Fournisseur<select value={config.provider} onChange={e => changeProvider(e.target.value)}><option value="openai-compatible">API compatible OpenAI (Groq / distant)</option><option value="ollama">Ollama local</option></select></label><label>Modèle<input value={config.model} onChange={e => changeModel(e.target.value)}/></label><label className="wide">URL API<input value={config.base_url} onChange={e => set('base_url', e.target.value)}/></label>
        <label>Profil visible<select value={config.suite_profile} onChange={e => set('suite_profile', e.target.value)}><option value="partial">Partial + holdout public réservé</option><option value="official">Suite officielle complète</option></select></label><label>Iterations agentiques<input type="number" min="1" max="5" value={config.iterations} onChange={e => set('iterations', Number(e.target.value))}/></label><label>Budget LLM / run<input type="number" min="1" max="50" value={config.llm_budget} onChange={e => set('llm_budget', Number(e.target.value))}/></label><label>Tokens génération<input type="number" min="64" max="8192" value={config.generation_tokens} onChange={e => set('generation_tokens', Number(e.target.value))}/></label><label>Timeout tests (s)<input type="number" min="1" max="1800" value={config.timeout} onChange={e => set('timeout', Number(e.target.value))}/></label><label>Qualité minimale<input type="number" min="0" max="100" value={config.min_quality} onChange={e => set('min_quality', Number(e.target.value))}/></label><label>Image Docker<input value={config.docker_image} onChange={e => set('docker_image', e.target.value)}/></label><label>Environnement SWE<select value={config.swe_environment} onChange={e => set('swe_environment', e.target.value)}><option value="official">Image officielle (requise par défaut)</option><option value="auto">Officiel, repli dépendances</option><option value="project">Image générique projet</option></select></label><label className="check-field"><input type="checkbox" checked={config.tool_first} onChange={e => set('tool_first', e.target.checked)}/> Tool-First activé</label>
      </div></div>
      <div className="benchmark-card"><h3>Profils par agent · JSON</h3><p>Budgets, fournisseurs et délais effectifs par rôle. Les clés restent dans le coffre sécurisé du système; seul l’alias y est référencé.</p><textarea className="profile-editor" rows={14} value={profilesText} onChange={e => setProfilesText(e.target.value)}/></div>
      <div className="benchmark-actions"><span>Une exécution distante utilise la clé de Settings. Vérifier la configuration ne télécharge rien; un lancement explicite peut récupérer un dataset manquant ou une image Docker.</span><button className="button" onClick={async () => { setError(''); setNotice(''); try { const dry = await request<any>('/prepare', { method: 'POST', body: JSON.stringify(buildPayload()) }); setNotice(`Configuration valide · sélection : ${JSON.stringify(dry.config.selection)} · ${dry.note} ${JSON.stringify(dry.readiness)}`); } catch (e: any) { setError(e instanceof SyntaxError ? `JSON invalide dans les profils agent : ${e.message}` : e.message); } }}>Vérifier configuration</button><button className="button primary-button" disabled={Boolean(active)} onClick={() => launch(false)}><Play size={14}/> Lancer</button>{job && ['interrupted','partial_or_failed','provider_suspended','launch_error'].includes(job.status) && <button className="button" disabled={Boolean(active)} onClick={() => launch(true)}>Reprendre le même run</button>}</div>
    </div>}
    {activeTab === 'progress' && <div className="benchmark-content"><div className="benchmark-card"><div className="benchmark-card-title"><div><span className="eyebrow">EXÉCUTION OBSERVÉE</span><h2>{job?.id || 'Aucune expérience sélectionnée'}</h2></div>{job && <span className={`readiness ${job.status}`}>{job.status}</span>}</div>{job && <><div className="progress-meta">{job.progress.done}/{job.progress.total || '—'} stratégie(s) terminée(s) · {job.progress.percent}% · {job.run_dir}</div><progress max="100" value={job.progress.percent}/><p>{job.config?.benchmark} · {(job.config?.strategies || []).join(' + ')} · {job.config?.provider} · {job.config?.model} · suite {job.config?.suite_profile}; budgets de rôles affichés ci-dessous.</p>{job.manifest?.provider_suspension && <div className="current-activity">Quota fournisseur {job.manifest.provider_suspension.kind} épuisé · {job.manifest.provider_suspension.retry_after_seconds == null ? 'délai de reprise inconnu' : `reprise annoncée dans ${Math.ceil(job.manifest.provider_suspension.retry_after_seconds)} s`} · {job.manifest.provider_suspension.benchmark}/{job.manifest.provider_suspension.task_id} · {job.manifest.provider_suspension.strategy}. Les stratégies terminées et leurs preuves sont conservées.<small>{job.manifest.provider_suspension.reason || 'Motif détaillé non archivé.'}</small></div>}<div className="benchmark-profile-summary">{Object.entries(job.config?.agent_profiles || {}).map(([role, profile]: any) => <span key={role}><b>{role}</b> · {profile.provider}/{profile.model} · {profile.max_output_tokens} tokens · {profile.timeout_seconds}s</span>)}</div><div className="benchmark-actions"><span>Agents, événements et mesures sont lus depuis les artefacts réels du lanceur.</span>{active && <button className="button danger-ghost" onClick={cancel}><Square size={13}/> Interrompre</button>}{job && ['interrupted','partial_or_failed','provider_suspended','launch_error'].includes(job.status) && <button className="button" disabled={Boolean(active)} onClick={() => { setConfig(job.config); setProfilesText(JSON.stringify(job.config.agent_profiles, null, 2)); launch(true); }}>Reprendre explicitement</button>}</div></>}{!job && <p>Sélectionne une expérience dans Historique ou configure le pilote.</p>}</div>
      {job && <><div className="benchmark-card"><h3>Progression par instance et stratégie</h3><InstanceTable instances={job.instances || []}/></div><div className="benchmark-columns"><div className="benchmark-card"><h3>Quatre agents principaux</h3><AgentEvents events={job.events || []} jobStatus={job.status}/><details><summary>Événements techniques et synthèses</summary><div className="benchmark-event-list">{(job.events || []).filter((event: any) => event.event_class !== 'agent').slice(-150).map((event: any, i) => <div className="benchmark-event" key={`${event.artifact || ''}-${event.timestamp || ''}-${i}`}><span className="event-mark completed"/><b>{event.node || event.strategy || event.event_class || 'événement'}</b><span>{event.instance || ''} · {event.status || event.event || ''} · {event.detail || event.error || ''}</span></div>)}</div></details></div><div className="benchmark-card"><h3>Journal lanceur</h3>{active && <div className="current-activity"><LoaderCircle size={14} className="spin"/> {job.current_activity || 'Initialisation du lanceur…'}</div>}<pre className="benchmark-log">{job.launcher_log || 'Aucune sortie reçue pour le moment.'}</pre></div></div></>}</div>}
    {activeTab === 'results' && <div className="benchmark-content"><div className="benchmark-card"><div className="benchmark-card-title"><div><h2>Résultats observés</h2><p>{job?.manifest?.benchmark_score_claim || 'Protocole adapté de génération de tests; les scores officiels ne sont pas calculés.'}</p></div>{job && <div className="export-actions">{['json','csv','md','zip'].map(fmt => <button className="button" key={fmt} onClick={() => download(fmt)}><Download size={13}/>{fmt.toUpperCase()}</button>)}</div>}</div><div className="benchmark-result-filters"><label>Benchmark<select value={resultFilter.benchmark} onChange={e => setResultFilter(v => ({ ...v, benchmark: e.target.value }))}><option value="all">Tous</option>{[...new Set(totals.map(row => row.benchmark))].map(value => <option key={value}>{value}</option>)}</select></label><label>Stratégie<select value={resultFilter.strategy} onChange={e => setResultFilter(v => ({ ...v, strategy: e.target.value }))}><option value="all">Toutes</option>{['reference','direct','multiagent'].map(value => <option key={value}>{value}</option>)}</select></label><label>Instance<input placeholder="Filtrer les IDs" value={resultFilter.query} onChange={e => setResultFilter(v => ({ ...v, query: e.target.value }))}/></label></div><CoverageComparison rows={filteredTotals}/><ComparisonTable rows={filteredTotals} reviews={job?.candidate_reviews || []} reviewing={reviewingCandidate} onReevaluate={reevaluateCandidate}/></div>
      {job && <div className="benchmark-card"><h3>Code, sorties et artefacts</h3>{artifact && <div className="artifact-preview"><div className="benchmark-card-title"><code>{artifact.path}</code><button className="button" onClick={() => setArtifact(null)}>Fermer</button></div><pre>{artifact.content}</pre></div>}<div className="artifact-list">{(job.artifacts || []).filter(name => /generated|generation|pytest|report|coverage|mutation|events|traces|task_results|manifest|critic|prompt|llm_calls|execution-result|problem_ledger/i.test(name)).slice(0,300).map(name => <button className="artifact-button" key={name} onClick={() => openArtifact(name)}><FileText size={13}/>{name}</button>)}</div></div>}</div>}
    {activeTab === 'history' && <div className="benchmark-content"><div className="benchmark-card"><h2>Historique persistant · CLI et Desktop</h2><div className="benchmark-result-filters"><label>Recherche<input value={historyQuery} onChange={e => setHistoryQuery(e.target.value)} placeholder="ID, modèle, corpus…"/></label><label>Statut<select value={historyStatus} onChange={e => setHistoryStatus(e.target.value)}><option value="all">Tous</option>{[...new Set((catalog?.history || []).map((row: any) => row.status))].map(status => <option key={String(status)}>{String(status)}</option>)}</select></label></div><HistoryTable rows={(catalog?.history || []).filter((row: any) => (historyStatus === 'all' || row.status === historyStatus) && `${row.id} ${row.manifest?.model || ''} ${row.manifest?.benchmarks || ''} ${row.status}`.toLowerCase().includes(historyQuery.toLowerCase()))} onOpen={loadJob}/></div></div>}
  </section>;
}

function HistoryTable({ rows, onOpen }: { rows: any[]; onOpen: (id: string) => void }) { return <div className="benchmark-history">{rows.length ? rows.map(row => <button key={row.id} onClick={() => onOpen(row.id)}><span className="event-mark"/><b>{row.id}</b><span>{row.status}</span><small>{row.manifest?.benchmarks || Object.keys(row.manifest?.selected_ids || {}).join(', ') || ''} · {row.manifest?.provider || 'fournisseur historique non consigné'} · {row.manifest?.model || 'modèle non consigné'} · {row.created_at || ''}</small>{row.external_history && <small>Historique CLI</small>}</button>) : <p>Aucune expérimentation enregistrée.</p>}</div>; }
function InstanceTable({ instances }: { instances: any[] }) { return <div className="benchmark-instance-list">{instances.map((task: any) => <article key={`${task.benchmark}/${task.task_id}`}><div><b>{task.benchmark}/{task.task_id}</b><small>{Object.keys(task.strategies || {}).length} stratégie(s) persistée(s)</small></div>{['reference','direct','multiagent'].map(strategy => { const record = task.strategies?.[strategy]; const message = [record?.error_phase, record?.error].filter(Boolean).join(' · '); return <span key={strategy} title={message || undefined} className={record ? `strategy-state ${record.status}` : 'strategy-state pending'}>{strategy}: {record?.status || 'en attente'}{record?.error_phase ? ` · ${record.error_phase}` : ''}{record?.error ? ` · ${record.error.slice(0,90)}` : ''}</span>; })}</article>)}</div>; }
function AgentEvents({ events, jobStatus }: { events: any[]; jobStatus?: string }) {
  const agents = ['analyst','generator','executor','critic'];
  const labels: Record<string,string> = { analyst:'Analyste-Couverture', generator:'Générateur-Tests', executor:'Exécuteur-Validation', critic:'Critique-Pertinence' };
  const running = ['queued','running','pending'].includes(String(jobStatus || '').toLowerCase());
  return <div className="benchmark-agent-events">{agents.map(agent => {
    const rows = events.filter(event => event.event_class === 'agent' && String(event.node || '').toLowerCase() === agent);
    const calls = rows.filter(event => event.event === 'llm_call');
    const latest = [...rows].reverse().find(event => !['retry_wait','waiting_provider'].includes(event.status)) || rows.at(-1);
    const hasSeparatedExecutionTime = agent === 'executor' && rows.some(event => typeof event.output_summary?.execution_duration_seconds === 'number');
    const duration = (agent === 'executor' ? rows : calls).reduce((sum, event) => sum + Number(
      hasSeparatedExecutionTime ? event.output_summary?.execution_duration_seconds || 0 : event.duration_seconds || 0), 0);
    const mutationDuration = agent === 'executor' ? rows.reduce((sum, event) => sum + Number(event.output_summary?.mutation_duration_seconds || 0), 0) : 0;
    const tokens = calls.reduce((sum, event) => sum + Number(event.tokens || 0), 0);
    const state = latest?.status || (jobStatus && !running ? 'non sollicité' : 'aucun événement sauvegardé');
    return <details key={agent}><summary>{labels[agent]} · {state}{!running && jobStatus ? ' · expérience finalisée' : ''} · {duration ? `${duration.toFixed(2)}s` : 'durée n/a'}{hasSeparatedExecutionTime ? ' Pytest' : ''}{mutationDuration ? ` · mutation ${mutationDuration.toFixed(2)}s` : ''} · {calls.length} appel(s) · {calls.length ? `${tokens} tokens` : 'tokens n/a'}</summary>{rows.map((event, index) => <p key={`${event.artifact}-${event.call_index ?? ''}-${event.timestamp}-${index}`}>{event.timestamp || 'horodatage absent'} · {event.status || event.event} · {event.provider || ''}/{event.model || ''} · entrée {event.prompt_tokens ?? 'n/a'} tokens ({event.prompt_chars ?? 'n/a'} caractères), sortie {event.output_tokens ?? 'n/a'} tokens ({event.response_chars ?? 'n/a'} caractères) · budget demandé/effectif {event.requested_output_tokens ?? 'n/a'}/{event.effective_output_tokens ?? 'n/a'} · tentatives {event.provider_attempts ?? 'n/a'}, retries {event.provider_retries ?? 0} · attentes {event.provider_retry_wait_seconds ?? 0}s / quota préventif {event.quota_wait_seconds ?? 0}s · {event.error || event.detail || event.finish_reason || ''}</p>)}</details>;
  })}</div>;
}
function CoverageComparison({ rows }: { rows: any[] }) {
  if (!rows.length) return null;
  const strategies = ['reference','direct','multiagent'];
  const normalized = rows.map(row => {
    const common = row.common_evaluation?.critic || {};
    const assessed = common.assessment_status === 'evaluated';
    const hasTechnicalAssessment = assessed || common.assessment_status === 'uncertain';
    const mutation = row.mutation || {};
    return { ...row,
      common_tech: hasTechnicalAssessment ? common.heuristic_score : undefined,
      common_semantic: typeof common.semantic_score === 'number' ? common.semantic_score : undefined,
      common_global: assessed && typeof common.semantic_score === 'number' ? common.score : undefined,
      internal_score: (row.internal_critic || row.critic || {}).assessment_status === 'evaluated'
        && typeof (row.internal_critic || row.critic || {}).semantic_score === 'number'
        ? (row.internal_critic || row.critic || {}).score : undefined,
      mutation_incremental: Number(mutation.incremental_mutants_executed) > 0 ? mutation.incremental_mutation_score : undefined,
      mutation_global: Number(mutation.mutants_executed) > 0 ? mutation.mutation_score : undefined,
      total_tokens: typeof row.tokens?.prompt === 'number' && typeof row.tokens?.output === 'number' ? row.tokens.prompt + row.tokens.output : undefined,
    };
  });
  const metrics = [
    ['Lignes exécutées','line_coverage','%'],['Branches exécutées','branch_coverage','%'],['Tests réussis','test_success_rate_percent','%'],
    ['Mutation globale','mutation_global','%'],['Mutation incrémentale','mutation_incremental','%'],['Critique commun · technique','common_tech','/100'],
    ['Critique commun · sémantique','common_semantic','/100'],['Critique commun · global','common_global','/100'],
    ['Critique pipeline interne','internal_score','/100'],['Durée réelle','duration_seconds',' s'],['Tokens observés','total_tokens',''],
  ];
  return <div className="coverage-comparison"><b>Comparaison par mesure · seules les mêmes instances valides entrent dans chaque moyenne</b><small>Les échecs et les valeurs indisponibles restent visibles dans le tableau; un verdict incertain n’a pas de score sémantique/global comparable.</small><div className="benchmark-metric-grid">{metrics.map(([label,key,unit]) => {
    const valid = normalized.filter(row => typeof row[key] === 'number' && Number.isFinite(row[key]));
    const comparable = comparableInstanceIds(valid, key, strategies);
    return <section key={key}><b>{label}</b>{strategies.map(strategy => { const values = valid.filter(row => comparable.has(`${row.benchmark}/${row.id}`) && row.strategy === strategy).map(row => row[key] as number); const mean = values.length ? values.reduce((a,b) => a+b,0)/values.length : null; return <div key={strategy}><span>{strategy}</span>{unit === '%' && <i><em style={{width:`${Math.max(0,Math.min(100,Number(mean||0)))}%`}}/></i>}<small>{mean == null ? '—' : `${mean.toFixed(1)}${unit}`} · n={values.length}</small></div>; })}<small>Échecs enregistrés : {rows.filter(row => row[key] == null && ['error','failed','ERROR','TIMEOUT'].includes(String(row.status).toLowerCase())).length}</small></section>;
  })}</div></div>;
}

export function comparableInstanceIds(
  validRows: Array<{ benchmark: string; id: string; strategy: string }>,
  metric: string,
  strategies: string[],
): Set<string> {
  // Incremental mutation measures the added value of generated suites, so the
  // reference strategy has no applicable value and must not remove paired rows.
  const applicableStrategies = metric === 'mutation_incremental'
    ? strategies.filter(strategy => strategy !== 'reference')
    : strategies;
  const ids = new Set(validRows.map(row => `${row.benchmark}/${row.id}`));
  return new Set([...ids].filter(id => applicableStrategies.every(strategy =>
    validRows.some(row => `${row.benchmark}/${row.id}` === id && row.strategy === strategy))));
}

function ComparisonTable({ rows, reviews, reviewing, onReevaluate }: { rows: any[]; reviews: any[]; reviewing: string; onReevaluate: (row: any) => void }) {
  return <div className="benchmark-table-wrap"><table className="benchmark-table"><thead><tr>
    <th>Instance</th><th>Stratégie</th><th>Workflow opérationnel</th><th>Verdict Critique commun</th>
    <th>Commun · technique / sémantique / global · interne composite</th>
    <th>Tests générés réussis/échoués · visibles / holdout / fonctions générées / collectés</th>
    <th>Lignes baseline / dernier / meilleur · branches / combinée</th><th>Mutation incrémentale · globale</th>
    <th>Holdout / régression SWE</th><th>Réparations autonomes</th>
    <th>Appels pipeline / Critique commun · tokens entrée/sortie</th><th>Retries · attente quota</th>
    <th>LLM / Docker / mutation / durée totale (s)</th>
  </tr></thead><tbody>{rows.map((r: any, i) => {
    const critic = r.common_evaluation?.critic || {};
    const internal = r.internal_critic || r.critic || {};
    const internalComposite = internal.assessment_status === 'evaluated' && typeof internal.semantic_score === 'number' ? internal.score : null;
    const commonTechnical = ['evaluated','uncertain'].includes(critic.assessment_status) ? critic.heuristic_score : null;
    const commonSemantic = typeof critic.semantic_score === 'number' ? critic.semantic_score : null;
    const commonGlobal = critic.assessment_status === 'evaluated' && typeof critic.semantic_score === 'number' ? critic.score : null;
    const baseline = r.coverage_baseline || {};
    const latest = r.coverage_last_candidate || {};
    const best = r.coverage_best_candidate || {};
    const holdout = r.evaluator_holdout?.passed;
    const regression = r.regression_evidence?.detection_success;
    return <tr key={`${r.benchmark}/${r.id}/${r.strategy}/${i}`}>
      <td>{r.benchmark}/{r.id}</td><td>{r.strategy}</td><td>{r.workflow_status || r.status}</td><td>{r.common_verdict || r.quality_status || 'n/a'}</td>
      <td>{commonTechnical ?? '—'} / {commonSemantic ?? '—'} / {commonGlobal ?? '—'} · {r.internal_verdict || internal.assessment_status || 'non évalué'} {internalComposite ?? '—'}{internal.assessment_status !== 'evaluated' && typeof internal.heuristic_score === 'number' ? ` (tech ${internal.heuristic_score})` : ''}</td>
      <td>{r.tests_passed ?? '—'}/{r.tests_failed ?? '—'} · {r.suite_counts?.visible_reference_checks ?? '—'}/{r.suite_counts?.holdout_checks ?? '—'}/{r.suite_counts?.generated_test_functions ?? r.tests_generated ?? '—'}/{r.suite_counts?.collected_total ?? '—'}</td>
      <td>{baseline.line ?? r.line_coverage_before ?? '—'} / {latest.line ?? '—'} / {best.line ?? r.line_coverage ?? '—'} · {best.branch ?? r.branch_coverage ?? '—'} / {best.combined ?? r.combined_coverage ?? '—'}</td>
      <td>{Number(r.mutation?.incremental_mutants_executed) > 0 ? `${r.mutation.incremental_killed}/${r.mutation.incremental_mutants_executed} · ${r.mutation.incremental_mutation_score}%` : 'n/a'} · {r.mutation?.killed ?? '—'}/{r.mutation?.mutants_executed ?? '—'} · {r.mutation?.mutation_score ?? '—'}%</td>
      <td>{holdout == null ? regression == null ? '—' : regression ? 'défaut détecté' : 'non détecté' : holdout ? `passé (${r.evaluator_holdout?.checks_passed ?? 'n/a'}/${r.evaluator_holdout?.checks_total ?? 'n/a'})` : `échoué (${r.evaluator_holdout?.checks_passed ?? 'n/a'}/${r.evaluator_holdout?.checks_total ?? 'n/a'})`}</td>
      <td>{r.autonomous_repair_attempts == null ? '—' : `${r.autonomous_repair_successes ?? 0}/${r.autonomous_repair_attempts}`}</td>
      <td title={r.llm_call_count_basis || undefined}>{r.pipeline_llm_calls ?? r.generation_llm_calls ?? '—'}/{r.common_evaluator_llm_calls ?? '—'} · {(r.tokens?.prompt ?? '—')}/{(r.tokens?.output ?? '—')}{r.llm_tokens_complete === false ? ` · usage incomplet (${r.llm_usage_missing_calls ?? 0})` : ''}</td>
      <td>{r.provider_retries ?? '—'} · {r.provider_retry_wait_seconds ?? '—'}s / {r.provider_quota_wait_seconds ?? '—'}s</td>
      <td>{r.llm_duration_seconds ?? '—'} / {r.docker_duration_seconds ?? '—'} / {r.mutation?.duration_seconds ?? '—'} / {r.duration_seconds ?? '—'}</td>
    </tr>;
  })}{!rows.length && <tr><td colSpan={13}>Aucune mesure disponible pour cette expérience.</td></tr>}</tbody></table>
  <div className="benchmark-instance-details">{rows.map((r: any, i) => <details key={`detail-${r.benchmark}/${r.id}/${r.strategy}/${i}`}>
    <summary>{r.benchmark}/{r.id} · {r.strategy} · preuves du candidat</summary><div>
      {r.strategy !== 'reference' && ['humaneval','mbpp'].includes(r.benchmark) && <div className="benchmark-actions"><button className="button" disabled={Boolean(reviewing)} onClick={() => onReevaluate(r)}>{reviewing === `${r.benchmark}/${r.id}/${r.strategy}` ? <><LoaderCircle size={13} className="spin"/> Réévaluation…</> : 'Relancer uniquement l’évaluateur commun'}</button><small>Réutilise le meilleur candidat exécuté et ses preuves Pytest; seul le Critique commun est appelé, sans Docker ni nouvelle génération. Le résultat est ajouté à l’historique séparé et ne remplace pas le verdict original.</small></div>}
      {reviews.filter(review => review.benchmark === r.benchmark && review.task_id === r.id && review.strategy === r.strategy).map(review => <section key={review.review_id}><b>Réévaluation archivée · {review.review_id} · {review.assessment?.status || 'incertaine'}</b><pre>{JSON.stringify(review.assessment || {}, null, 2)}</pre></section>)}
      <b>Meilleur candidat exécuté</b><pre>{r.best_generated_tests || r.generated_tests || r.generated_code || 'Aucun artefact de génération enregistré.'}</pre>
      <b>Dernier candidat généré</b><pre>{r.latest_generated_tests || 'Aucun candidat ultérieur distinct archivé.'}</pre>
      <b>Sortie Pytest/Docker</b><pre>{r.execution_log || r.execution?.output || r.execution?.stdout || r.execution?.fixed?.output || 'Aucune sortie persistée dans cet enregistrement.'}</pre>
      <b>Critique interne · verdict, score composite et preuves</b><pre>{JSON.stringify({verdict: r.internal_verdict || r.internal_critic?.assessment_status || r.critic?.assessment_status || 'not_evaluated', critic: r.internal_critic || r.critic || {}}, null, 2)}</pre>
      <b>Évaluateur commun · score global seulement si évalué</b><pre>{JSON.stringify(r.common_evaluation || {}, null, 2)}</pre>
      <b>Couverture baseline / dernier / meilleur</b><pre>{JSON.stringify({baseline: r.coverage_baseline, latest: r.coverage_last_candidate, best: r.coverage_best_candidate}, null, 2)}</pre>
      <b>Itérations et réparations</b><pre>{JSON.stringify(r.iteration_history || [], null, 2)}</pre>
      <b>Verdict SWE / holdout</b><pre>{JSON.stringify(r.regression_evidence || r.evaluator_holdout || {}, null, 2)}</pre>
    </div></details>)}</div></div>;
}
