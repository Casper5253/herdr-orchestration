import { panel } from "./files-host.mjs";
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { spawnSync } from "node:child_process";
import assert from "node:assert/strict";
import { createInterface } from "node:readline";
import { resolve } from "node:path";

const [source, scratch] = process.argv.slice(2);
const root = resolve(scratch).replaceAll("\\", "/");
const trace = JSON.parse(readFileSync(new URL("./files-trace.json", import.meta.url)));
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const folders = Array.from({ length: 10 }, (_, i) => "open" + i);
for (const name of [...folders, "closed"]) mkdirSync(root + "/" + name);
const host = panel(source, (command, args, { cwd, on }) => {
  assert.equal(on, null);
  assert.ok(command === "powershell" || command === "git");
  const result = spawnSync(command, args, { cwd, encoding: "utf8", windowsHide: true, timeout: 10000 });
  assert.equal(result.status, 0, "child failed: " + command);
  return { code: 0, stdout: result.stdout };
}, root);
async function drain() {
  await host.settle();
  assert.ok(!host.view.loading && !host.view.error);
}
console.log("ready");
await input.next();
host.start();
await drain();
for (const name of folders) {
  host.view.toggle(name, host.cx);
  await drain();
}
assert.equal(host.view.entries.size, 11);
host.calls.length = 0;
const start = host.now;
console.log("warm");
await input.next();
const files = [];
for (const { at, ids } of trace) {
  host.now = start + at;
  const paths = ids.map(id => {
    assert.ok(Number.isInteger(id) && id >= 0 && id < 100);
    const file = root + "/closed/change-" + id + ".txt";
    writeFileSync(file, "changed", { flag: "wx" });
    return file;
  });
  files.push(...paths);
  host.emit(paths);
  await drain();
}
host.now = start + 500;
host.tick();
await drain();
const calls = [...host.calls], actual = host.snapshot();
assert.equal(new Set(files).size, 100);
assert.ok(files.every(file => actual.marks[file] === "A"), "missing untracked mark");
console.log("measured");
await input.next();
host.now += 11000;
host.tick();
await drain();
assert.deepEqual(host.snapshot(), actual);
assert.equal(actual.entries.length, 11);
console.log(JSON.stringify({ batches: trace.length, changes: files.length, calls, same: true }));
process.exit(0);
