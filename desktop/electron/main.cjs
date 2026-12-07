const { app, BrowserWindow, shell, dialog, ipcMain } = require('electron');
const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');
const http = require('node:http');
const crypto = require('node:crypto');

let backend;
let windowRef;
ipcMain.handle('smarttest:select-project', async () => {
  const result = await dialog.showOpenDialog(windowRef, { title: 'Open Local Project', properties: ['openDirectory'] });
  return result.canceled ? null : result.filePaths[0];
});
const desktopToken = crypto.randomBytes(32).toString('hex');
process.env.SMARTTEST_DESKTOP_TOKEN = desktopToken;
const devServer = !app.isPackaged;
const repoRoot = process.env.SMARTTEST_REPO_ROOT || (devServer
  ? path.resolve(__dirname, '..', '..')
  : path.join(process.resourcesPath, 'smarttest-repo'));
const py = process.env.SMARTTEST_PYTHON || (() => {
  const candidate = path.join(repoRoot, '.venv', 'Scripts', 'python.exe');
  return fs.existsSync(candidate) ? candidate : 'python';
})();

function health() {
  return new Promise(resolve => {
    const req = http.get({ hostname: '127.0.0.1', port: 8765, path: '/api/health', headers: { Authorization: `Bearer ${desktopToken}` } }, res => { res.resume(); resolve(res.statusCode === 200); });
    req.on('error', () => resolve(false)); req.setTimeout(500, () => { req.destroy(); resolve(false); });
  });
}
async function startBackend() {
  if (await health()) return;
  backend = spawn(py, ['-m', 'uvicorn', 'desktop.backend.app.main:app', '--host', '127.0.0.1', '--port', '8765'], {
    cwd: repoRoot, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, SMARTTEST_REPO_ROOT: repoRoot, SMARTTEST_DESKTOP_TOKEN: desktopToken },
  });
  backend.stdout.on('data', data => console.log(`[backend] ${data}`));
  backend.stderr.on('data', data => console.error(`[backend] ${data}`));
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) { if (await health()) return; await new Promise(r => setTimeout(r, 250)); }
  throw new Error('FastAPI backend did not become healthy. Check Python dependencies and SMARTTEST_REPO_ROOT.');
}
async function createWindow() {
  await startBackend();
  windowRef = new BrowserWindow({ width: 1500, height: 960, minWidth: 1050, minHeight: 700,
    backgroundColor: '#111318', title: 'SmartTest-AI',
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  windowRef.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: 'deny' }; });
  if (devServer) {
    const available = await new Promise(resolve => {
      const req = http.get('http://127.0.0.1:5173', res => { res.resume(); resolve(res.statusCode === 200); });
      req.on('error', () => resolve(false)); req.setTimeout(800, () => { req.destroy(); resolve(false); });
    });
    if (available) await windowRef.loadURL('http://127.0.0.1:5173');
    else await windowRef.loadFile(path.join(__dirname, '..', 'dist', 'index.html'));
  } else await windowRef.loadFile(path.join(__dirname, '..', 'dist', 'index.html'));
  windowRef.on('closed', () => { windowRef = null; });
}
app.whenReady().then(createWindow).catch(error => { console.error(error); app.quit(); });
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); });
app.on('before-quit', () => { if (backend && !backend.killed) backend.kill(); });
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
