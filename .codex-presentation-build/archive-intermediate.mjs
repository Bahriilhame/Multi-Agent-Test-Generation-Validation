import fs from "node:fs/promises";
import path from "node:path";

const root = await fs.realpath(process.cwd());
const output = await fs.realpath(path.join(root, "deliverables"));
const archivePath = path.join(root, ".codex-presentation-build", "intermediate");
await fs.mkdir(archivePath, { recursive: true });
const archive = await fs.realpath(archivePath);
if (output !== path.join(root, "deliverables") || archive !== path.join(root, ".codex-presentation-build", "intermediate")) {
  throw new Error("Unexpected output or archive directory");
}
const names = [
  "SmartTest-AI_Soutenance_2026-12-11.pptx",
  "SmartTest-AI_Soutenance_2026-12-11_v2.pptx",
];
for (const name of names) {
  const source = path.join(output, name);
  const target = path.join(archive, name);
  const sourceStat = await fs.stat(source).catch(error => error.code === "ENOENT" ? null : Promise.reject(error));
  if (!sourceStat) continue;
  if (!sourceStat.isFile() || path.dirname(source) !== output || path.dirname(target) !== archive) {
    throw new Error("Refusing to move an unexpected artifact path");
  }
  await fs.rename(source, target);
}
console.log("Moved only the two superseded deck drafts into the private build directory.");
