import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';

vi.mock('@monaco-editor/react', () => ({
  DiffEditor: (props: any) => <div data-testid="diff-editor">{props.modified}</div>,
  Editor: (props: any) => <div data-testid="editor">{props.value}</div>,
}));

const proposal = { id: 'test_new', name: 'test_new', status: 'new', decision: 'pending', target: 'tests/test_smarttest_generated.py', filename: 'generated.py', original_code: '', proposed_code: 'def test_new():\n    assert 1 + 1 == 2', imports: [], fixtures: [] };
const run = { id: 'run-abc', project: 'C:\\Users\\m\\project', status: 'completed', report: { coverage_after: 75, critic: { score: 81, accepted: false, test_functions: 1 } }, events: [], proposals: [proposal], logs: '' };

describe('SmartTest-AI Desktop shell', () => {
  beforeEach(() => {
    const socket = class { onmessage: any; onerror: any; close() {} };
    vi.stubGlobal('WebSocket', socket);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', repo_root: 'C:\\repo' });
      if (url.endsWith('/runs') && init?.method !== 'POST') return Response.json([]);
      if (url.endsWith('/runs') && init?.method === 'POST') return Response.json({ run_id: 'run-abc' });
      if (url.endsWith('/runs/run-abc')) return Response.json(run);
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
});
