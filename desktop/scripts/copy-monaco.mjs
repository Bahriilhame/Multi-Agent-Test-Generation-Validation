import { cp, mkdir } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const desktopRoot = resolve(here, '..');
const source = resolve(desktopRoot, 'node_modules/monaco-editor/min/vs');
const destination = resolve(desktopRoot, 'public/vs');

await mkdir(destination, { recursive: true });
await cp(source, destination, { recursive: true, force: true });
console.log('Monaco editor assets copied to public/vs');
