import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';

vi.mock('@monaco-editor/react', () => ({
  DiffEditor: (props: any) => <div data-testid="diff-editor" data-readonly={String(Boolean(props.options?.readOnly))}>{props.modified}</div>,
  Editor: (props: any) => <div data-testid="editor">{props.value}</div>,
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
        { id: 'r1', project: 'C:\\repo\\alpha', status: 'completed', created_at: '2026-12-01T00:00:00Z', summary: { coverage_before: 50, coverage_after: 80, generated_tests: 3, generated_passed: 3, generated_failed: 0, duration_seconds: 45 } },
        { id: 'r2', project: 'C:\\repo\\beta', status: 'completed', created_at: '2026-12-02T00:00:00Z', summary: { coverage_before: 55, coverage_after: 60, generated_tests: 2, generated_passed: 1, generated_failed: 1, duration_seconds: 90 } },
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
    expect(await screen.findByText('COUVERTURE AVANT → APRÈS')).toBeInTheDocument();
    expect(screen.getByText('50.0% → 80.0%')).toBeInTheDocument();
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

  it('shows persisted pytest failures, durations, coverage and proposal actions', async () => {
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    expect(await screen.findByTestId('diff-editor')).toBeInTheDocument();
    fireEvent.click(await screen.findByTitle('Test Execution Results'));
    expect(await screen.findByRole('heading', { name: /Test Execution Results/ })).toBeInTheDocument();
    expect(screen.getAllByText('test_new').length).toBeGreaterThan(0);
    expect(screen.getByText('AssertionError: expected true')).toBeInTheDocument();
    expect(screen.getByText('67.5%')).toBeInTheDocument();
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
    const humanProposal = { ...proposal, manual_edit: true, ai_generated_code: proposal.proposed_code, code_revision: 1, critic_validation: null };
    let runData: any = { ...run, status: 'failed', proposals: [humanProposal], audit: [] };
    const proof = { revision: 1, fingerprint: 'test-fingerprint', accepted: true, score: 82, method: 'semantic_critic', summary: 'Evidence-backed and relevant.' };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([{ id: 'run-abc', project: run.project, status: 'failed', created_at: '2026-12-02T10:00:00Z', human_review: { edits: 1, executions: 1 } }]);
      if (url.endsWith('/runs/run-abc')) return Response.json(runData);
      if (url.endsWith('/runs/run-abc/execution-results')) return Response.json([{ id: 'manual-preview', run_id: 'run-abc', source: 'preview', created_at: '2026-12-02T10:00:00Z', proposal_ids: ['test_new'], result: { exit_code: 0, preview_code_revisions: { test_new: 1 }, passed: 1, failed: 0, test_cases: [{ name: 'test_new', status: 'passed', generated: true }] } }]);
      if (url.endsWith('/proposals/test_new/revalidate') && init?.method === 'POST') return Response.json({ job_id: 'job-1', test_id: 'test_new', status: 'queued', phase: 'queued', progress: 0 });
      if (url.endsWith('/revalidations/job-1')) { runData = { ...runData, proposals: [{ ...humanProposal, critic_validation: proof }] }; return Response.json({ job_id: 'job-1', test_id: 'test_new', status: 'completed', progress: 100, duration_seconds: .4, validation: proof, logs: ['semantic review complete'] }); }
      if (url.endsWith('/proposals/test_new/decision') && init?.method === 'POST') { runData = { ...runData, proposals: [{ ...humanProposal, critic_validation: proof, decision: 'accepted' }] }; return Response.json(runData.proposals[0]); }
      if (url.endsWith('/apply') && init?.method === 'POST') return Response.json({ tests: ['test_new'], snapshot: 'snapshot-123' });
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
    expect(await screen.findByRole('button', { name: /Appliquer \(1\)/ })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: /Appliquer \(1\)/ }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/runs/run-abc/apply'), expect.objectContaining({ method: 'POST' })));
    expect(fetch).not.toHaveBeenCalledWith(expect.stringMatching(/\/api\/runs$/), expect.objectContaining({ method: 'POST' }));
    expect(fetch).not.toHaveBeenCalledWith(expect.stringContaining('/preview'), expect.anything());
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

  it('shows measured Ollama durations and prompt/response sizes in workflow evidence', async () => {
    (run as any).report.llm_usage = { calls: [{ agent: 'analyst', duration_seconds: 235.468, prompt_chars: 4988, response_chars: 2390 }] };
    render(<App/>);
    fireEvent.click(await screen.findByRole('button', { name: /Lancer le workflow/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Workflow' }));
    expect(await screen.findByText('Ollama · analyst')).toBeInTheDocument();
    expect(screen.getByText('235.468s · 4988 → 2390 chars')).toBeInTheDocument();
    delete (run as any).report.llm_usage;
  });
});
