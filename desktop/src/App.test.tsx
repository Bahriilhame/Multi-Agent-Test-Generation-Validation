import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';
import { comparableInstanceIds } from './components/BenchmarksView';

vi.mock('@monaco-editor/react', () => ({
  DiffEditor: (props: any) => <div data-testid="diff-editor" data-readonly={String(Boolean(props.options?.readOnly))}>{props.modified}</div>,
  Editor: (props: any) => <textarea data-testid="editor" value={props.value} readOnly={Boolean(props.options?.readOnly)} onChange={event => props.onChange?.(event.target.value)} />,
}));

const proposal = { id: 'test_new', name: 'test_new', status: 'new', decision: 'pending', target: 'tests/test_smarttest_generated.py', filename: 'generated.py', original_code: '', proposed_code: 'def test_new():\n    assert 1 + 1 == 2', imports: [], fixtures: [] };
const run = { id: 'run-abc', project: 'C:\\Users\\m\\project', status: 'completed', report: { coverage_after: 75, critic: { score: 81, accepted: false, test_functions: 1 } }, events: [], proposals: [proposal], logs: '' };

describe('SmartTest-AI Desktop shell', () => {
  beforeEach(() => {
    window.localStorage.clear();
    const socket = class { onmessage: any; onerror: any; close() {} };
    vi.stubGlobal('WebSocket', socket);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.endsWith('/runs') && init?.method === 'POST') return Response.json({ run_id: 'run-abc' });
      if (url.endsWith('/runs/run-abc')) return Response.json(run);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([{ id: 'result-1', run_id: 'run-abc', source: 'preview', created_at: '2026-12-02T10:00:00Z', proposal_ids: ['test_new'], result: { exit_code: 1, passed: 1, failed: 1, skipped: 0, duration_seconds: 1.23, coverage: { totals: { percent_covered: 67.5 } }, test_cases: [{ name: 'test_new', status: 'failed', duration_seconds: 0.2, message: 'AssertionError: expected true' }], output: 'pytest traceback' } }]);
      if (url.endsWith('/projects/local') && init?.method === 'POST') return Response.json({ name: 'local-project', path: 'D:\\projects\\local-project' });
      if (url.endsWith('/projects/clone') && init?.method === 'POST') return Response.json({ name: 'cloned-project', path: 'C:\\Users\\m\\.smarttest-ai\\desktop\\projects\\owner\\repo' });
      if (url.includes('/decision')) return Response.json({ ...proposal, decision: 'accepted' });
      return Response.json({ status: 'ok' });
    }));
  });
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it('compares incremental mutation only across generated-test strategies', () => {
    const validRows = [
      { benchmark: 'humaneval', id: 'HumanEval/127', strategy: 'direct' },
      { benchmark: 'humaneval', id: 'HumanEval/127', strategy: 'multiagent' },
    ];
    expect(comparableInstanceIds(validRows, 'mutation_incremental', ['reference', 'direct', 'multiagent']))
      .toEqual(new Set(['humaneval/HumanEval/127']));
    expect(comparableInstanceIds(validRows, 'mutation_global', ['reference', 'direct', 'multiagent']))
      .toEqual(new Set());
  });

  it('loads the dashboard with the local workflow configuration', async () => {
    render(<App/>);
    expect(await screen.findByText('Configurer le workflow')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Lancer le workflow/i })).toBeInTheDocument();
    expect(screen.getByLabelText('Projet Python')).toHaveValue('C:\\repo');
  });

  it('renders only observed dashboard metrics and persists the appearance choice', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([
        { id: 'r1', project: 'C:\\repo\\alpha', status: 'completed', created_at: '2026-12-01T00:00:00Z', summary: { coverage_before: 50, coverage_after: 80, coverage_metric_version: '2.0', generated_tests: 3, generated_passed: 3, generated_failed: 0, duration_seconds: 45 } },
        { id: 'r2', project: 'C:\\repo\\beta', status: 'completed', created_at: '2026-12-02T00:00:00Z', summary: { coverage_before: 55, coverage_after: 60, coverage_metric_version: '2.0', generated_tests: 2, generated_passed: 1, generated_failed: 1, duration_seconds: 90 } },
      ]);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    await screen.findByText('Configurer le workflow');
    const stats = document.querySelector('.dashboard-stats');
    expect(stats).toHaveTextContent('PROJETS2');
    expect(stats).toHaveTextContent('RUNS2');
    expect(stats).toHaveTextContent('5');
    expect(stats).toHaveTextContent('4 / 1');
    expect(stats).toHaveTextContent('70.0%');
    fireEvent.click(screen.getByRole('button', { name: 'Passer au thème clair' }));
    expect(document.querySelector('.app-shell')).toHaveClass('theme-light');
    expect(window.localStorage.getItem('smarttest-theme')).toBe('light');
    fireEvent.click(screen.getByTitle('Historique des runs'));
    expect(await screen.findByText('LIGNES AVANT → APRÈS')).toBeInTheDocument();
    expect(screen.getByText('50.0% → 80.0% lignes')).toBeInTheDocument();
    expect(screen.getByText('45.0 s')).toBeInTheDocument();
  });

  it('opens settings and coverage analytics without inventing unavailable measurements', async () => {
    render(<App/>);
    await screen.findByText('Configurer le workflow');
    fireEvent.click(screen.getByRole('button', { name: 'Settings' }));
    expect(await screen.findByRole('heading', { name: /System settings/i })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Thème de l’application' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Coverage Analytics' }));
    expect(await screen.findByRole('heading', { name: /Coverage analytics/i })).toBeInTheDocument();
    expect(screen.getByText('Aucune mesure de couverture')).toBeInTheDocument();
  });

  it('opens the benchmark laboratory without starting a benchmark or provider call', async () => {
    const profile = { provider: 'openai-compatible', model: 'openai/gpt-oss-120b', base_url: 'https://api.groq.com/openai/v1', api_key_env: 'SMARTTEST_DESKTOP_API_KEY', api_key_ref: 'desktop-default', temperature: 0, timeout_seconds: 120, max_output_tokens: 300 };
    const benchmarkConfig = { benchmark: 'pilot7', selection: { humaneval: ['HumanEval/127','HumanEval/124','HumanEval/130'], mbpp: ['16','453','117'], swebench: ['django__django-13551'] }, limit: 20, seed: 42, strategies: ['reference','direct','multiagent'], suite_profile: 'partial', provider: 'openai-compatible', model: 'openai/gpt-oss-120b', base_url: 'https://api.groq.com/openai/v1', agent_profiles: { analyst: profile, generator: { ...profile, max_output_tokens: 750 } }, iterations: 2, llm_budget: 6, generation_tokens: 750, timeout: 180, min_quality: 70, docker_image: 'auto', swe_environment: 'official', swe_split: 'test', tool_first: true };
    const catalog = { benchmarks: [
      { id: 'humaneval', name: 'HumanEval', dataset: 'official', version: 'official', readiness: 'missing_local_dataset', known_pilot_instances: ['HumanEval/127','HumanEval/124','HumanEval/130'], available_instances: [] },
      { id: 'mbpp', name: 'MBPP', dataset: 'official', version: 'official', readiness: 'missing_local_dataset', known_pilot_instances: ['16','453','117'], available_instances: [] },
      { id: 'swebench', name: 'SWE-bench Lite', dataset: 'official', version: 'test', readiness: 'not_checked_no_download', known_pilot_instances: ['django__django-13551'], available_instances: [] },
    ], pilot: { id: 'frozen-7' }, output_root: 'experiments/benchmark-pipeline', history: [] };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.endsWith('/settings/llm')) return Response.json({ provider: 'ollama', model: 'qwen2.5-coder:7b', base_url: 'http://localhost:11434', credential_configured: true });
      if (url.endsWith('/benchmarks')) return Response.json(catalog);
      if (url.endsWith('/benchmarks/config')) return Response.json(benchmarkConfig);
      if (url.endsWith('/benchmarks/prepare') && init?.method === 'POST') return Response.json({ valid: true, config: JSON.parse(String(init.body)), note: 'dry', readiness: {} });
      return Response.json({ status: 'ok' });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<App/>);
    await screen.findByText('Configurer le workflow');
    fireEvent.click(screen.getByRole('button', { name: 'Benchmarks' }));
    expect(await screen.findByRole('heading', { name: 'Benchmark Laboratory' })).toBeInTheDocument();
    expect(screen.getByText(/Pilote reproductible · 7 instances/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Configurer ce pilote' }));
    expect(await screen.findByText('Profils par agent · JSON')).toBeInTheDocument();
    expect(screen.getByDisplayValue('openai/gpt-oss-120b')).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith('/benchmarks/experiments') && init?.method === 'POST')).toBe(false);
  });

  it('isolates the benchmark workflow rail and lower panel from Project HITL state', async () => {
    render(<App/>);
    await screen.findByText('Configurer le workflow');
    fireEvent.click(screen.getByRole('button', { name: 'Benchmarks' }));
    expect(await screen.findByRole('heading', { name: 'Benchmark Laboratory' })).toBeInTheDocument();
    expect(document.querySelector('.workflow-rail')).toHaveTextContent('BENCHMARK');
    expect(document.querySelector('.workflow-rail')).not.toHaveTextContent('CANDIDAT ACTUEL');
    fireEvent.click(screen.getByRole('button', { name: 'Afficher le panneau' }));
    expect(await screen.findByText(/Aucun suivi actif/)).toBeInTheDocument();
    expect(document.querySelector('.benchmark-bottom-panel')).toBeInTheDocument();
    expect(screen.queryByText(/Human-in-the-Loop · activité ultérieure/)).not.toBeInTheDocument();
  });

  it('verifies a single official MBPP/16 instance using the canonical selection map', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs')) return Response.json([]);
      if (url.endsWith('/settings/llm')) return Response.json({ provider: 'openai-compatible', model: 'openai/gpt-oss-120b', base_url: 'https://api.groq.com/openai/v1', credential_configured: true });
      if (url.endsWith('/benchmarks')) return Response.json({ benchmarks: [{ id: 'mbpp', name: 'MBPP', dataset: 'official', version: 'official', readiness: 'ready', known_pilot_instances: ['16'], available_instances: ['16'] }], pilot: {}, history: [] });
      if (url.endsWith('/benchmarks/config')) return Response.json({ benchmark: 'pilot7', selection: {}, limit: 20, seed: 42, strategies: ['reference','direct','multiagent'], suite_profile: 'partial', provider: 'openai-compatible', model: 'openai/gpt-oss-120b', base_url: 'https://api.groq.com/openai/v1', agent_profiles: {}, iterations: 2, llm_budget: 6, generation_tokens: 750, timeout: 180, min_quality: 70, docker_image: 'auto', swe_environment: 'official', swe_split: 'test', tool_first: true });
      if (url.endsWith('/benchmarks/prepare') && init?.method === 'POST') return Response.json({ valid: true, config: JSON.parse(String(init.body)), readiness: {}, note: 'dry' });
      return Response.json({ status: 'ok' });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<App/>);
    await screen.findByText('Configurer le workflow');
    fireEvent.click(screen.getByRole('button', { name: 'Benchmarks' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Configurer ce pilote' }));
    fireEvent.change(screen.getByLabelText('Corpus'), { target: { value: 'mbpp' } });
    await waitFor(() => expect(screen.getByLabelText('Rechercher une instance')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Sélectionner MBPP/16' }));
    fireEvent.click(screen.getByRole('button', { name: 'Vérifier configuration' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining('/benchmarks/prepare'), expect.objectContaining({ method: 'POST' })));
    const sent = JSON.parse(String(fetchMock.mock.calls.find(([url]) => String(url).endsWith('/benchmarks/prepare'))?.[1]?.body));
    expect(sent.benchmark).toBe('mbpp');
    expect(sent.selection).toEqual({ mbpp: ['16'] });
    expect(screen.getByText(/Configuration valide · sélection/)).toBeInTheDocument();
  });

  it('restores the latest persisted active run after the desktop view reloads', async () => {
    const active = { ...run, id: 'run-live', status: 'running', proposals: [], events: [{ node: 'analyst', status: 'started', iteration: 0, detail: 'Inspection démarrée' }] };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([{ id: active.id, project: active.project, status: active.status }]);
      if (url.endsWith('/runs/run-live')) return Response.json(active);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    expect(await screen.findByRole('heading', { name: 'AI Workflow' })).toBeInTheDocument();
    expect((await screen.findAllByText('Inspection démarrée')).length).toBeGreaterThan(0);
    expect(fetch).not.toHaveBeenCalledWith(expect.stringContaining('/api/runs'), expect.objectContaining({ method: 'POST' }));
  });

  it('does not restore an interrupted SQLite row as an active workflow', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs')) return Response.json([{ id: 'orphan-run', project: 'C:\\repo\\demo', status: 'interrupted' }]);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    expect(await screen.findByText('Configurer le workflow')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'AI Workflow' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Interrompre' })).not.toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalledWith(expect.stringContaining('/api/runs/orphan-run'));
  });

  it('shows the actual provider, model, live budget and calls while a run is active', async () => {
    const live = { ...run, id: 'run-live-profile', status: 'running', proposals: [],
      launch_configuration: { provider: 'openai-compatible', model: 'openai/gpt-oss-120b', requested_global_max_output_tokens: 512,
        timeout_seconds: 180, started_at: new Date(Date.now() - 2500).toISOString(),
        agent_profiles_effective: { generator: { provider: 'openai-compatible', model: 'openai/gpt-oss-120b', max_output_tokens: 777 } } },
      live_llm_usage: { total: 1, calls: [{ agent: 'generator', outcome: 'running', max_output_tokens: 777 }] } };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs')) return Response.json([{ id: live.id, project: live.project, status: live.status }]);
      if (url.endsWith(`/runs/${live.id}`)) return Response.json(live);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    expect(await screen.findByRole('heading', { name: 'AI Workflow' })).toBeInTheDocument();
    expect(await screen.findByText(/openai-compatible · openai\/gpt-oss-120b/)).toBeInTheDocument();
    expect(screen.getByText(/openai\/gpt-oss-120b · 777 tokens demandés · openai-compatible/)).toBeInTheDocument();
    expect(screen.getByText(/1 · durée .* s cumulées/)).toBeInTheDocument();
    expect(screen.queryByText(/Fournisseur LLM \/ Docker.*ollama/)).not.toBeInTheDocument();
  });

  it('starts a real API run and opens Test Review when proposals arrive', async () => {
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    expect(await screen.findByText('test_new')).toBeInTheDocument();
    expect(screen.getByTestId('diff-editor')).toHaveTextContent('assert 1 + 1 == 2');
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/api/runs'), expect.objectContaining({ method: 'POST' })));
  });

  it('keeps the user-selected tab after a terminal run refresh', async () => {
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    expect(await screen.findByTestId('diff-editor')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Workspace' }));
    expect(await screen.findByText('Configurer le workflow')).toBeInTheDocument();

    await act(async () => new Promise(resolve => window.setTimeout(resolve, 1500)));
    expect(screen.getByText('Configurer le workflow')).toBeInTheDocument();
  });

  it('shows an actionable error if backend health is unavailable', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'offline' }), { status: 503 })));
    render(<App/>);
    expect(await screen.findByText(/Backend indisponible/i)).toBeInTheDocument();
  });

  it('opens a selected local project from the native folder picker', async () => {
    Object.defineProperty(window, 'smarttestDesktop', { configurable: true, value: { isDesktop: true, token: '', selectProject: async () => 'D:\\projects\\local-project' } });
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: 'Open Local Project' }));
    expect(await screen.findByText(/Projet local chargé/)).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/projects/local'), expect.objectContaining({ method: 'POST', body: JSON.stringify({ path: 'D:\\projects\\local-project' }) }));
  });

  it('clones a public GitHub URL through the backend and loads its worktree', async () => {
    render(<App/>);
    fireEvent.change(await screen.findByLabelText('URL GitHub public'), { target: { value: 'https://github.com/owner/repo' } });
    fireEvent.click(screen.getByRole('button', { name: 'Clone from GitHub' }));
    expect(await screen.findByText('Dépôt cloned-project cloné et chargé.')).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/projects/clone'), expect.objectContaining({ method: 'POST', body: JSON.stringify({ url: 'https://github.com/owner/repo' }) }));
  });

  it('edits and saves a local project file through the workspace API without a remote Git operation', async () => {
    const original = 'def calculate(value): return value + 1\n';
    const fingerprint = 'a'.repeat(64);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.includes('/files?')) return Response.json([{ name: 'service.py', path: 'service.py', directory: false, size: original.length }]);
      if (url.includes('/file?')) return Response.json({ path: 'service.py', content: original, fingerprint });
      if (url.endsWith('/file') && init?.method === 'PUT') return Response.json({ path: 'service.py', fingerprint: 'b'.repeat(64), changed: true, source_stale_runs: [] });
      return Response.json({ status: 'ok' });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: 'Workspace explorer' }));
    fireEvent.click(await screen.findByRole('button', { name: /service.py/ }));
    const editor = await screen.findByTestId('editor');
    expect(editor).not.toHaveAttribute('readonly');
    fireEvent.change(editor, { target: { value: 'def calculate(value): return value + 2\n' } });
    fireEvent.click(screen.getByRole('button', { name: 'Enregistrer le fichier' }));
    await screen.findByText(/Modifications enregistrées dans service.py/);
    const save = fetchMock.mock.calls.find(([url, init]) => String(url).endsWith('/file') && init?.method === 'PUT');
    expect(JSON.parse(String(save?.[1]?.body))).toEqual({ project: 'C:\\repo', path: 'service.py', content: 'def calculate(value): return value + 2\n', expected_fingerprint: fingerprint });
    expect(fetchMock.mock.calls.some(([url]) => /git|push|remote/i.test(String(url)))).toBe(false);
  });

  it('marks validations from a changed project as historical in Test Review', async () => {
    const stale = { ...run, source_stale: true, candidate_validation: null };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.endsWith('/runs') && init?.method === 'POST') return Response.json({ run_id: 'run-abc' });
      if (url.endsWith('/runs/run-abc')) return Response.json(stale);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([]);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    expect(await screen.findByText(/Le projet local a changé depuis ce run/)).toBeInTheDocument();
  });

  it('shows persisted pytest failures, durations, coverage and proposal actions', async () => {
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    expect(await screen.findByTestId('diff-editor')).toBeInTheDocument();
    fireEvent.click(await screen.findByTitle('Test Execution Results'));
    expect(await screen.findByRole('heading', { name: /Test Execution Results/ })).toBeInTheDocument();
    expect(screen.getAllByText('test_new').length).toBeGreaterThan(0);
    expect(screen.getByText('AssertionError: expected true')).toBeInTheDocument();
    expect(screen.getByText(/Combinée 67\.5%/)).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Accept' }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: 'Accept' }).every(button => (button as HTMLButtonElement).disabled)).toBe(true);
    expect(screen.getAllByRole('button', { name: 'Reject' }).length).toBeGreaterThan(0);
  });

  it('opens versioned Human-in-the-Loop controls and runs only the Docker preview endpoint', async () => {
    const humanRun = { ...run, proposals: [{ ...proposal, ai_generated_code: proposal.proposed_code, code_revision: 0, edit_history: [] }] };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([{ id: 'run-abc', project: humanRun.project, status: 'completed', created_at: '2026-12-02T10:00:00Z', summary: {}, human_review: { edits: 1, executions: 2 } }]);
      if (url.endsWith('/runs/run-abc')) return Response.json(humanRun);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([]);
      if (url.endsWith('/runs/run-abc/preview')) return Response.json({ id: 'preview-1', exit_code: 0, passed: 1, failed: 0, duration_seconds: .3, test_cases: [{ name: 'test_new', status: 'passed', generated: true }] });
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: 'History' }));
    await screen.findByText('run-abc', { selector: 'code' });
    fireEvent.click(screen.getByText('run-abc', { selector: 'code' }).closest('button')!);
    expect(await screen.findByText(/AI Generated · v0/)).toBeInTheDocument();
    expect(screen.getByTestId('diff-editor')).toHaveAttribute('data-readonly', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Edit Test' }));
    expect(screen.getByTestId('diff-editor')).toHaveAttribute('data-readonly', 'false');
    fireEvent.click(screen.getByRole('button', { name: /Run Test/i }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/runs/run-abc/preview'), expect.objectContaining({ method: 'POST' })));
    expect(fetch).not.toHaveBeenCalledWith(expect.stringMatching(/\/api\/runs$/), expect.objectContaining({ method: 'POST' }));
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Reset' })).toBeDisabled();
  });

  it('polls targeted Critic revalidation and permits per-version acceptance on an initially failed run', async () => {
    const humanProposal = { ...proposal, manual_edit: true, ai_generated_code: proposal.proposed_code, code_revision: 1, current_fingerprint: 'test-fingerprint', critic_validation: null };
    let runData: any = { ...run, status: 'failed', proposals: [humanProposal], audit: [] };
    const proof = { revision: 1, fingerprint: 'test-fingerprint', accepted: true, score: 82, method: 'semantic_critic', summary: 'Evidence-backed and relevant.' };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([{ id: 'run-abc', project: run.project, status: 'failed', created_at: '2026-12-02T10:00:00Z', human_review: { edits: 1, executions: 1 } }]);
      if (url.endsWith('/runs/run-abc')) return Response.json(runData);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([{ id: 'manual-preview', run_id: 'run-abc', source: 'preview', created_at: '2026-12-02T10:00:00Z', proposal_ids: ['test_new'], result: { exit_code: 0, preview_code_revisions: { test_new: 1 }, preview_code_fingerprints: { test_new: 'test-fingerprint' }, passed: 1, failed: 0, test_cases: [{ name: 'test_new', status: 'passed', generated: true }] } }]);
      if (url.endsWith('/proposals/test_new/revalidate') && init?.method === 'POST') return Response.json({ job_id: 'job-1', test_id: 'test_new', status: 'queued', phase: 'queued', progress: 0 });
      if (url.endsWith('/revalidations/job-1')) { runData = { ...runData, proposals: [{ ...humanProposal, critic_validation: proof }] }; return Response.json({ job_id: 'job-1', test_id: 'test_new', status: 'completed', progress: 100, duration_seconds: .4, validation: proof, logs: ['semantic review complete'] }); }
      if (url.endsWith('/proposals/test_new/decision') && init?.method === 'POST') { runData = { ...runData, proposals: [{ ...humanProposal, critic_validation: proof, decision: 'accepted' }] }; return Response.json(runData.proposals[0]); }
      if (url.endsWith('/candidate-validation') && init?.method === 'POST') { runData = { ...runData, candidate_validation: { status: 'passed', accepted: true, proposal_ids: ['test_new'], candidate_technical_score: 95, candidate_semantic_score: 84, candidate_score: 91, manifest: [{ id: 'test_new', code_fingerprint: 'test-fingerprint', code_revision: 1, target: proposal.target }] } }; return Response.json({ ...runData.candidate_validation, execution: { id: 'candidate-preview', exit_code: 0 } }); }
      if (url.endsWith('/apply') && init?.method === 'POST') {
        const appliedTests = [{ id: 'test_new', name: 'test_new', origin: 'human_modified', test_type: 'integration', code_revision: 1, source_status: 'new', destination: 'tests/test_smarttest_generated.py', status: 'passed' }];
        const verification = { status: 'passed', passed: 1, failed: 0, result_id: 'apply-result' };
        runData = { ...runData, proposals: runData.proposals.map((item: any) => ({ ...item, status: 'applied' })), audit: [...(runData.audit || []), { id: 'apply-event', action: 'apply_completed', payload: { applied_tests: appliedTests, verification, files: ['tests/test_smarttest_generated.py'] }, created_at: '2026-12-02T10:00:01Z' }] };
        return Response.json({ status: 'applied', tests: ['test_new'], applied_tests: appliedTests, verification, snapshot: 'snapshot-123' });
      }
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: 'History' }));
    await screen.findByText('run-abc', { selector: 'code' });
    fireEvent.click(screen.getByText('run-abc', { selector: 'code' }).closest('button')!);
    fireEvent.click(await screen.findByRole('button', { name: 'Revalidate relevance' }));
    expect(await screen.findByText(/Critique-Pertinence · completed/)).toBeInTheDocument();
    const accept = screen.getByRole('button', { name: 'Accepter' });
    expect(accept).toBeEnabled();
    fireEvent.click(accept);
    const applyButton = await screen.findByRole('button', { name: /Appliquer \(1\)/ });
    expect(applyButton).toBeEnabled();
    fireEvent.click(applyButton);
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/runs/run-abc/candidate-validation'), expect.objectContaining({ method: 'POST' })));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/runs/run-abc/apply'), expect.objectContaining({ method: 'POST' })));
    const calls = (fetch as any).mock.calls.map(([url, init]: [string, RequestInit]) => `${init?.method || 'GET'} ${url}`);
    expect(calls.findIndex((call: string) => call.includes('/candidate-validation'))).toBeLessThan(calls.findIndex((call: string) => call.includes('/apply')));
    expect(await screen.findByText(/Apply applied: Human Modified · integration · v1 · test_new → tests\/test_smarttest_generated.py: passed/)).toBeInTheDocument();
    expect(document.querySelector('.bottom-panel')).toBeInTheDocument();
    expect(document.querySelector('.review-footer')).toBeInTheDocument();
    expect(screen.getByRole('toolbar', { name: 'Actions de revue du test sélectionné' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refuser' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refuser' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Accepter' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Accepter' })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Appliquer \(0\)/ })).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalledWith(expect.stringMatching(/\/api\/runs$/), expect.objectContaining({ method: 'POST' }));
    expect(fetch).not.toHaveBeenCalledWith(expect.stringContaining('/preview'), expect.anything());
  });

  it('offers AI v0 individual revalidation and bulk-accepts only individually validated passing proposals', async () => {
    const aiPassing = { ...proposal, id: 'ai_pass', name: 'test_ai_pass', decision: 'pending', ai_generated_code: 'def test_ai_pass():\n    assert 2 + 2 == 4', proposed_code: 'def test_ai_pass():\n    assert 2 + 2 == 4', current_fingerprint: 'fp-ai', code_revision: 0, critic_validation: null };
    const failed = { ...proposal, id: 'failed', name: 'test_failed', decision: 'pending', ai_generated_code: 'def test_failed():\n    assert False', proposed_code: 'def test_failed():\n    assert False', current_fingerprint: 'fp-failed', code_revision: 0, critic_validation: null };
    const aiValidated = { ...proposal, id: 'ai_validated', name: 'test_ai_validated', decision: 'pending', ai_generated_code: 'def test_ai_validated():\n    assert 5 - 2 == 3', proposed_code: 'def test_ai_validated():\n    assert 5 - 2 == 3', current_fingerprint: 'fp-ai-validated', code_revision: 0, critic_validation: { accepted: true, revision: 0, fingerprint: 'fp-ai-validated', score: 84, summary: 'Current v0 validated.' } };
    const modifiedPassing = { ...proposal, id: 'human_pass', name: 'test_human_pass', decision: 'pending', manual_edit: true, ai_generated_code: 'def test_human_pass():\n    assert False', proposed_code: 'def test_human_pass():\n    assert 3 * 3 == 9', current_fingerprint: 'fp-human', code_revision: 1, critic_validation: { accepted: true, revision: 1, fingerprint: 'fp-human', score: 88, summary: 'Current version validated.' } };
    let data: any = { ...run, status: 'failed', report: { critic: { accepted: false }, execution: { exit_code: 1 } }, proposals: [aiPassing, failed, aiValidated, modifiedPassing] };
    const names: Record<string, string> = { ai_pass: 'test_ai_pass', failed: 'test_failed', ai_validated: 'test_ai_validated', human_pass: 'test_human_pass' };
    const execution = (id: string, fingerprint: string, status: string, revision = 0) => ({ id, run_id: 'run-abc', source: 'preview', created_at: id, proposal_ids: [id], result: { exit_code: status === 'passed' ? 0 : 1, preview_code_fingerprints: { [id]: fingerprint }, preview_code_revisions: { [id]: revision }, test_cases: [{ name: names[id], status, generated: true }] } });
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([{ id: 'run-abc', project: run.project, status: 'failed', created_at: '2026-12-02T10:00:00Z' }]);
      if (url.endsWith('/runs/run-abc')) return Response.json(data);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([execution('ai_pass', 'fp-ai', 'passed'), execution('failed', 'fp-failed', 'failed'), execution('ai_validated', 'fp-ai-validated', 'passed'), execution('human_pass', 'fp-human', 'passed', 1)]);
      if (url.includes('/proposals/') && url.endsWith('/decision') && init?.method === 'POST') {
        const id = url.split('/proposals/')[1].split('/')[0];
        const decision = JSON.parse(String(init.body)).decision;
        data = { ...data, proposals: data.proposals.map((item: any) => item.id === id ? { ...item, decision } : item) };
        return Response.json(data.proposals.find((item: any) => item.id === id));
      }
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: 'History' }));
    await screen.findByText('run-abc', { selector: 'code' });
    fireEvent.click(screen.getByText('run-abc', { selector: 'code' }).closest('button')!);
    expect(await screen.findByText(/AI Generated · v0/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Revalidate relevance' })).toBeEnabled();
    const failedOption = screen.getByText('test_failed').closest('button');
    expect(failedOption).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Tout accepter' }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/proposals/human_pass/decision'), expect.objectContaining({ method: 'POST', body: expect.stringContaining('accepted') })));
    await waitFor(() => expect((fetch as any).mock.calls.some(([url, init]: [string, RequestInit]) => String(url).includes('/proposals/ai_validated/decision') && String(init?.body).includes('accepted'))).toBe(true));
    expect((fetch as any).mock.calls.some(([url, init]: [string, RequestInit]) => String(url).includes('/proposals/ai_pass/decision') && String(init?.body).includes('accepted'))).toBe(false);
    expect((fetch as any).mock.calls.some(([url, init]: [string, RequestInit]) => String(url).includes('/proposals/failed/decision') && String(init?.body).includes('accepted'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Tout refuser' }));
    await waitFor(() => expect((fetch as any).mock.calls.filter(([url, init]: [string, RequestInit]) => String(url).includes('/decision') && String(init?.body).includes('rejected')).length).toBe(4));
  });

  it('keeps every generated proposal reviewable after a blocked mixed-result run', async () => {
    const names = ['test_unit_pass', 'test_integration_pass', 'test_bad_import', 'test_bad_fixture'];
    const proposals = names.map((name, index) => ({
      ...proposal, id: name, name, test_type: index === 0 ? 'unit' : 'integration', origin: 'SmartTest-AI agents',
      proposed_code: `def ${name}():\n    assert ${index + 1} == ${index + 1}`,
      ai_generated_code: `def ${name}():\n    assert ${index + 1} == ${index + 1}`,
      candidate_versions: [{ revision: 0, origin: 'AI Generated', code: `def ${name}():\n    assert ${index + 1} == ${index + 1}` }],
      execution_evidence: index > 1 ? [{ name, outcome: 'failure', phase: 'call', category: index === 2 ? 'generated_test_import' : 'test_or_project_behavior', detail: `traceback-${name}` }] : [],
    }));
    const blocked = { ...run, status: 'completed', report: { status: 'ERROR', outcome: 'technical_block', stop_reason: 'environment_error', execution: { execution_status: 'completed_with_failures', collected: 28, passed: 26, failed: 2, test_cases: [] } }, proposals };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs')) return Response.json([{ id: 'run-abc', project: run.project, status: 'completed', created_at: '2026-12-02T10:00:00Z' }]);
      if (url.endsWith('/runs/run-abc')) return Response.json(blocked);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([]);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: 'History' }));
    fireEvent.click((await screen.findByText('run-abc', { selector: 'code' })).closest('button')!);
    fireEvent.click(screen.getAllByRole('button', { name: 'Test Review' })[0]);
    for (const name of names) expect(await screen.findByText(name)).toBeInTheDocument();
    const row = screen.getByText('test_bad_import').closest('button')!;
    fireEvent.click(row);
    expect(screen.getByRole('button', { name: 'Edit Test' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Refuser' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Accepter' })).toBeDisabled();
    fireEvent.click(screen.getByText(/Versions et preuves de test_bad_import/));
    expect(screen.getByText('traceback-test_bad_import')).toBeInTheDocument();
    expect(screen.getByText(/AI Generated · v0/)).toBeInTheDocument();
  });

  it('blocks accepting a passing preview when the selected run failed Critic validation', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.endsWith('/runs') && init?.method === 'POST') return Response.json({ run_id: 'run-abc' });
      if (url.endsWith('/runs/run-abc')) return Response.json({ ...run, report: { ...run.report, critic: { accepted: false, generated_passed_tests: ['test_new'], generated_failed_tests: [] }, execution: { exit_code: 0, generated_passed_tests: ['test_new'], generated_failed_tests: [] } } });
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([{ id: 'passing-preview', run_id: 'run-abc', source: 'preview', created_at: '2026-12-02T10:00:00Z', proposal_ids: ['test_new'], result: { exit_code: 0, passed: 1, failed: 0, test_cases: [{ name: 'test_new', status: 'passed', generated: true }] } }]);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByTitle('Test Execution Results'));
    const accepts = await screen.findAllByRole('button', { name: 'Accept' });
    expect(accepts.length).toBeGreaterThan(0);
    expect(accepts.every(button => (button as HTMLButtonElement).disabled)).toBe(true);
  });

  it('shows partial Docker and critic stages as finished with their real outcome', async () => {
    (run as any).events = [
      { node: 'validation', status: 'partial', iteration: 0, output_summary: { execution_status: 'completed_with_failures' } },
      { node: 'critic', status: 'partial', iteration: 0, output_summary: { accepted: false } },
    ];
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Workflow' }));
    expect((await screen.findAllByText('Terminé · completed_with_failures')).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Terminé avec réserves').length).toBeGreaterThanOrEqual(2);
    (run as any).events = [];
  });

  it('deduplicates repeated pytest cases whose IDs differ', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.endsWith('/runs') && init?.method === 'POST') return Response.json({ run_id: 'run-abc' });
      if (url.endsWith('/runs/run-abc')) return Response.json({ ...run, status: 'completed' });
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([{ id: 'different-result-id', run_id: 'run-abc', source: 'preview', created_at: '2026-12-02T10:00:00Z', proposal_ids: [], result: { exit_code: 0, passed: 2, failed: 0, test_cases: [
        { id: 'junit-1', classname: 'tests.test_math', name: 'test_same', status: 'passed', message: '', duration_seconds: .1 },
        { id: 'junit-2', classname: 'tests.test_math', name: 'test_same', status: 'passed', message: '', duration_seconds: .2 },
      ] } }]);
      return Response.json({ status: 'ok' });
    }));
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByTitle('Test Execution Results'));
    expect(await screen.findByText(/Détail de chaque test \(1\)/)).toBeInTheDocument();
    expect(screen.getAllByText('test_same')).toHaveLength(1);
  });

  it('shows measured LLM durations and prompt/response sizes in workflow evidence', async () => {
    (run as any).report.llm_usage = { calls: [{ agent: 'analyst', duration_seconds: 235.468, prompt_chars: 4988, response_chars: 2390 }] };
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Workflow' }));
    expect(await screen.findByText('LLM · analyst')).toBeInTheDocument();
    expect(screen.getByText('235.468s · —→— tokens · 4988→2390 chars')).toBeInTheDocument();
    delete (run as any).report.llm_usage;
  });

  it('shows quota waits, network retry telemetry and truncated model responses as real provider events', async () => {
    (run as any).report.llm_usage = { calls: [{ agent: 'generator', outcome: 'completed', duration_seconds: 6.1,
      prompt_tokens: 4100, output_tokens: 512, prompt_chars: 5000, response_chars: 700,
      finish_reason: 'length', response_truncated: true, provider_retries: 1,
      provider_retry_wait_seconds: 3.015, provider_retry_kinds: { rate_limit: 1 } }] };
    (run as any).events = [{ node: 'generator', status: 'waiting_provider', detail: 'Quota fournisseur (HTTP 429); reprise dans 3.0 s.' }];
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Workflow' }));
    expect((await screen.findAllByText(/Attente fournisseur/)).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/1 reprise\(s\) fournisseur \/ 3.015s \(1 rate_limit\)/)).toBeInTheDocument();
    expect(screen.getByText(/fin length \(tronquée\)/)).toBeInTheDocument();
    delete (run as any).report.llm_usage;
    (run as any).events = [];
  });

  it('labels Docker preparation failures as infrastructure blockers, not test failures', async () => {
    (run as any).report.error_attribution = { category: 'network', phase: 'dependency_image',
      message: 'Docker Hub TLS handshake timeout; bounded retries exhausted' };
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Workflow' }));
    expect(await screen.findByText(/Blocage avant validation comportementale · network/)).toBeInTheDocument();
    expect(screen.getByText(/Docker Hub TLS handshake timeout/)).toBeInTheDocument();
    delete (run as any).report.error_attribution;
  });
});
