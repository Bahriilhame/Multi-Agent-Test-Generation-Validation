# SmartTest-AI Desktop

Electron/React desktop shell with a local FastAPI integration to the existing `platform_cli.py` pipeline. The pipeline and its agents remain independently runnable.

## Windows

From the repository root run `desktop\\install.bat`, then `desktop\\start.bat`. The app starts FastAPI on loopback and Electron starts/stops that child process. The backend accepts projects under the user's home directory and the repository root.

## Build

From `desktop/`: `npm run build:desktop` creates `desktop/release/SmartTest-AI-0.1.0-win.zip`. `npm run build:installer` creates the NSIS installer on hosts where the NSIS compiler is available. The distributable bundles the SmartTest-AI source, but Python itself and its dependencies are not bundled. Configure `SMARTTEST_PYTHON` to a Python environment with the repository requirements and `desktop/backend/requirements.txt`; Ollama and Docker remain separate prerequisites for actual agent runs.

For the source checkout, `desktop\install.bat` installs the Python and Node dependencies, and `desktop\start.bat` launches the app with that checkout's `.venv`.

## Local API

`python -m uvicorn desktop.backend.app.main:app --host 127.0.0.1 --port 8765` from repository root. `/api/health` reports readiness. SQLite and app logs are stored under `%USERPROFILE%/.smarttest-ai/desktop` (or `~/.smarttest-ai/desktop`).

Tests: from repository root, `python -m pytest desktop/backend/tests -q`; from this directory, `npm test` and `npm run build`.
