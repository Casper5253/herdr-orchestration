import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { setImmediate as tick } from "node:timers/promises";
import assert from "node:assert/strict";

export function panel(source, exec, cwd = "C:/tree", globals = {}) {
  const timers = [], watches = [], failures = [], calls = [];
  const host = { cwd, active: true, on: null, now: 1000, platform: "windows", calls };
  const cx = {
    timer: { every: (ms, fn) => timers.push([ms, fn]) },
    notify() {},
    sleep: async ms => { await tick(); host.now += ms; },
    spawn(fn) {
      let done = false;
      fn(cx).catch(error => failures.push(error)).finally(() => { done = true; });
      return { is_done: () => done };
    },
  };
  function watchFolder(root) {
    const { promise, resolve, reject } = Promise.withResolvers();
    const watch = { root, resolve, reject };
    watches.push(watch);
    promise.cancel = () => {
      const i = watches.indexOf(watch);
      if (i !== -1) watches.splice(i, 1);
      resolve([]);
    };
    return promise;
  }
  const api = {
    View: class {}, spaces: () => [{ active: true, machine: host.on }],
    focused: () => ({ cwd: host.cwd }), window: () => host, settings: () => ({}),
    watchFolder, Date: { now: () => host.now }, globalThis: globals,
    async exec(program, args, opts) {
      calls.push(program === "git" ? (args.includes("status") ? "status" : "top") : program);
      return exec(program, args, opts);
    },
  };
  const text = readFileSync(source, "utf8").replace(/^import .*;$/gm, "").replace("export default class", "class");
  const Files = runInNewContext(text + "\nFiles", api);
  const view = new Files();
  return Object.assign(host, {
    view, cx, watches, timers,
    start() { view.init({}, cx); },
    emit(paths) { assert.ok(watches.length); watches.shift().resolve(paths); },
    tick() { for (const [, fn] of timers) fn(cx); },
    async settle() {
      // Watch promises remain open. Flush the scan task and both status listeners.
      for (let i = 0; i < 10; i++) await tick();
      if (failures.length) throw failures.shift();
    },
    snapshot() {
      return JSON.parse(JSON.stringify({
        entries: [...view.entries].sort(), marks: view.marks, error: view.error, limited: view.limited,
      }));
    },
  });
}
