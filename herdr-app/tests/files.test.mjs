import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { panel } from "./files-host.mjs";

const source = new URL("../mods/hx-files/main.js", import.meta.url);
const root = "C:/tree";
const list = (...names) => names.map(name => ({ name: name.replace(/\/$/, ""), dir: name.endsWith("/") }));
const ok = stdout => ({ code: 0, stdout });

function fixture(shared = {}) {
  const tree = new Map([[root, list("a/", "b/", "closed/", ".hidden")], [root + "/a", list("one")],
    [root + "/b", list("two")], [root + "/closed", []]]);
  const host = panel(source, async (command, args, opts) => {
    if (command === "git") {
      if (args.includes("status")) {
        assert.ok(args.includes("--no-optional-locks") && args.includes("--untracked-files=all"));
        return host.status?.(opts) ?? ok(host.git);
      }
      return ok(opts.cwd);
    }
    const path = command === "sh" ? args.at(-1) : args.at(-1).match(/'([^']+)'$/)[1];
    host.reads.push(path);
    if (host.listing) return host.listing(path);
    const rows = tree.get(path);
    if (!rows) throw new Error("gone");
    if (command === "sh") return ok(rows.map(e => (e.dir ? "d" : "f") + "\0" + e.name + "\0").join(""));
    return ok(JSON.stringify(rows));
  }, root, shared);
  return Object.assign(host, { tree, reads: [], git: "",
    async open(...paths) {
      host.start();
      await host.settle();
      for (const path of paths) {
        host.view.toggle(path, host.cx);
        await host.settle();
      }
      host.reset();
    },
    reset() { host.calls.length = 0; host.reads.length = 0; },
    async change(...paths) {
      host.emit(paths);
      await host.settle();
      host.now += 500;
      host.tick();
      await host.settle();
    },
    async compareFull() {
      const actual = host.snapshot();
      host.now += 11000;
      host.tick();
      await host.settle();
      assert.deepEqual(actual, host.snapshot());
    },
  });
}

test("100 individual closed-folder batches keep the marks and full result", async () => {
  const h = fixture();
  const names = Array.from({ length: 10 }, (_, i) => "open" + i);
  h.tree.set(root, list("closed/", ...names.map(name => name + "/")));
  for (const name of names) h.tree.set(root + "/" + name, []);
  await h.open(...names);
  for (let i = 0; i < 100; i++) {
    h.git += "?? closed/" + i + "\0";
    h.emit([root + "/closed/" + i]);
    await h.settle();
    h.now += 75;
    if (i % 5 === 4) { h.tick(); await h.settle(); }
  }
  assert.equal(Object.keys(h.view.marks).length, 100);
  assert.equal(h.view.entries.size, 11);
  assert.ok(h.calls.length <= 130, String(h.calls.length));
  assert.equal(h.reads.length, 0);
  await h.compareFull();
  assert.equal(h.reads.length, 11);
});

test("rename across open folders, duplicate events, deletion and hidden names", async () => {
  const h = fixture();
  await h.open("a", "b");
  h.tree.set(root + "/a", []);
  h.tree.set(root + "/b", list("two", ".one"));
  h.git = " D a/one\0?? b/.one\0UU merge\0 M .hidden\0";
  await h.change("C:\\tree\\a\\one", "C:\\tree\\a\\one", root + "/b/.one");
  assert.deepEqual(h.reads.sort(), [root + "/a", root + "/b"]);
  assert.deepEqual(h.snapshot().marks, { "C:/tree/a/one": "D", "C:/tree/b/.one": "A", "C:/tree/merge": "U", "C:/tree/.hidden": "M" });
  await h.compareFull();
  h.tree.set(root, list("b/", "closed/", ".hidden"));
  h.tree.delete(root + "/a");
  await h.change(root + "/a");
  assert.ok(!h.view.entries.has("a") && !h.view.folders.has("a"));
  assert.equal(h.view.error, null);
  await h.compareFull();
});

test("root overflow, outside path, manual and safety reads cover all open folders", async () => {
  const h = fixture();
  await h.open("a", "b");
  for (const path of [root, root + "2/a", "relative/name"]) {
    h.reset();
    await h.change(path);
    assert.deepEqual(h.reads, [root, root + "/a", root + "/b"]);
  }
  h.reset();
  h.view.refresh(h.cx);
  await h.settle();
  assert.equal(h.reads.length, 3);
  assert.ok(h.calls.includes("status"));
  h.reset();
  const start = h.now;
  for (let i = 1; i <= 20; i++) {
    h.now = start + i * 500;
    h.emit([root + "/closed/edit"]);
    await h.settle();
    h.tick();
    await h.settle();
  }
  assert.equal(h.reads.length, 3);
});

test("updates during a listing survive even at the same timestamp", async () => {
  const h = fixture();
  await h.open("a", "b");
  const pending = Promise.withResolvers();
  h.listing = () => pending.promise;
  h.emit([root + "/a/new"]);
  await h.settle();
  h.tick();
  await h.settle();
  assert.deepEqual(h.reads, [root + "/a"]);
  h.tree.set(root + "/a", list("one", "new"));
  h.tree.set(root + "/b", list("late"));
  h.emit([root + "/a/new", root + "/b/late"]);
  await h.settle();
  h.listing = null;
  pending.resolve(ok(JSON.stringify(list("one"))));
  await h.settle();
  h.tick();
  await h.settle();
  assert.equal(h.view.entries.get("a").length, 2);
  assert.equal(h.view.entries.get("b")[0].name, "late");
  await h.compareFull();
});

test("switching worktrees cancels old watches and ignores late directory answers", async () => {
  const h = fixture();
  await h.open("a");
  const pending = Promise.withResolvers();
  h.listing = () => pending.promise;
  h.view.refresh(h.cx);
  await h.settle();
  h.listing = null;
  h.cwd = "C:/second";
  h.tree.set(h.cwd, list("second"));
  h.git = "?? second\0";
  h.view.refresh(h.cx);
  await h.settle();
  const next = h.snapshot();
  assert.equal(next.entries[0][1][0].name, "second");
  assert.deepEqual(next.marks, { "C:/second/second": "A" });
  pending.resolve(ok(JSON.stringify(list("stale"))));
  await h.settle();
  assert.deepEqual(h.snapshot(), next);
  assert.deepEqual(h.watches.map(w => w.root), [h.cwd]);
});

test("remote folders use sh and the original timer fallback without a local watch", async () => {
  const h = fixture();
  h.on = "remote";
  h.cwd = "/tmp/example";
  h.tree.set(h.cwd, list(".hidden", "folder/"));
  await h.open();
  assert.equal(h.watches.length, 0);
  h.now += 10001;
  h.tick();
  await h.settle();
  assert.deepEqual(h.calls, ["sh", "top", "status"]);
  assert.equal(h.view.entries.get("")[1].name, ".hidden");
});

test("watch and listing failures recover on safety read, without a retry loop", async () => {
  const h = fixture();
  await h.open("a");
  h.listing = () => ({ code: 1, stderr: "denied" });
  await h.change(root + "/a/f");
  assert.match(h.view.error, /denied/);
  const count = h.calls.length;
  h.tick();
  await h.settle();
  assert.equal(h.calls.length, count);
  h.listing = null;
  h.watches.shift().reject(new Error("lost watcher"));
  await h.settle();
  h.now += 10001;
  h.tick();
  await h.settle();
  assert.equal(h.watches.length, 1);
  assert.equal(h.view.error, null);
});

test("Git failure is retried and identical concurrent copies share status", async () => {
  const shared = {};
  const a = fixture(shared), b = fixture(shared);
  a.git = b.git = "?? new\0";
  await Promise.all([a.open(), b.open()]);
  a.now = b.now = 20000;
  a.tick(); b.tick();
  await Promise.all([a.settle(), b.settle()]);
  assert.equal([...a.calls, ...b.calls].filter(v => v === "status").length, 1);
  assert.deepEqual(a.snapshot().marks, b.snapshot().marks);
  a.status = () => ({ code: 1, stderr: "failed" });
  await a.change(root + "/closed/change");
  a.status = null;
  a.git = " M again\0";
  a.now += 11000;
  a.tick();
  await a.settle();
  assert.deepEqual(a.snapshot().marks, { "C:/tree/again": "M" });
});

test("focus catch-up, 500 per folder and 5000 overall", async () => {
  const h = fixture();
  const dirs = Array.from({ length: 11 }, (_, i) => "d" + i);
  h.tree.set(root, list(...dirs.map(name => name + "/")));
  for (const dir of dirs) h.tree.set(root + "/" + dir, list(...Array.from({ length: 501 }, (_, i) => String(i))));
  await h.open(...dirs);
  assert.equal(h.view.entries.get("d1").length, 500);
  assert.equal([...h.view.entries.values()].flat().length, 5000);
  assert.equal(h.view.limited, true);
  h.active = false;
  h.tick();
  h.tree.set(root + "/d0", []);
  await h.change(root + "/d0/edit");
  assert.equal(h.calls.length, 0);
  h.active = true;
  h.tick();
  await h.settle();
  assert.equal(h.view.entries.get("d0").length, 0);
  assert.equal([...h.view.entries.values()].flat().length, 5000);
  await h.compareFull();
});

test("Triage uses a personal mod and keeps the separate branch status", () => {
  const layout = readFileSync(new URL("../layouts/triage.json", import.meta.url), "utf8");
  assert.ok(layout.includes('"mod": "hx-files"') && layout.includes('"mod": "triage-status"'));
  for (const file of ["chevron-down.svg", "chevron-right.svg", "folder.svg", "file.svg", "mod.json"]) {
    assert.ok(readFileSync(new URL("../mods/hx-files/" + file, import.meta.url)).length);
  }
});


test("child before deleted ancestor does not read the vanished subtree", async () => {
  const h = fixture();
  h.tree.set(root + "/a", list("nested/"));
  h.tree.set(root + "/a/nested", list("gone"));
  await h.open("a", "a/nested", "b");
  h.tree.set(root, list("b/", "closed/"));
  h.tree.delete(root + "/a/nested");
  h.tree.delete(root + "/a");
  await h.change(root + "/a/nested/gone", root + "/a/nested", root + "/a");
  assert.deepEqual(h.reads, [root]);
  assert.deepEqual([...h.view.folders], ["b"]);
  assert.equal(h.view.error, null);
  await h.compareFull();
});

test("Windows spelling, open directory replacement, and invalid path fallback", async () => {
  const h = fixture();
  await h.open("a", "b");
  h.tree.set(root + "/a", list("new"));
  await h.change("c:\\TREE\\A\\new");
  assert.deepEqual(h.reads, [root + "/a"]);
  h.reset();
  h.tree.set(root + "/a", list("replacement"));
  await h.change("C:\\tree\\a\\");
  assert.deepEqual(h.reads, [root, root + "/a"]);
  assert.equal(h.view.entries.get("a")[0].name, "replacement");
  h.reset();
  await h.change(root + "/a/../outside");
  assert.deepEqual(h.reads, [root, root + "/a", root + "/b"]);
});

test("a late first expansion cannot overwrite a newer listing or block reopening", async () => {
  const h = fixture();
  await h.open();
  const first = Promise.withResolvers();
  h.listing = () => first.promise;
  h.view.toggle("a", h.cx);
  await h.settle();
  h.view.toggle("a", h.cx);
  h.listing = null;
  h.view.toggle("a", h.cx);
  await h.settle();
  first.resolve(ok(JSON.stringify(list("stale"))));
  await h.settle();
  assert.equal(h.view.entries.get("a")[0].name, "one");
  await h.compareFull();
});

test("an edit while Git is running triggers a fresh scan for the same pane", async () => {
  const h = fixture();
  await h.open("a", "b");
  const pending = Promise.withResolvers();
  h.status = () => pending.promise;
  h.emit([root + "/a/one"]);
  await h.settle();
  assert.equal(h.calls.at(-1), "status");
  h.git = " M a/one\0?? closed/during\0";
  h.emit([root + "/closed/during"]);
  await h.settle();
  h.status = null;
  pending.resolve(ok(" M a/one\0"));
  await h.settle();
  // The fake listener advances time in 50 ms steps, making this a throttled slow scan.
  h.now += 5000;
  h.tick();
  await h.settle();
  assert.deepEqual(h.reads, [root + "/a"]);
  assert.equal(h.calls.filter(c => c === "status").length, 2);
  assert.equal(h.view.marks[root + "/closed/during"], "A");
  await h.compareFull();
});

test("Git answers from another worktree cannot replace current marks", async () => {
  const h = fixture();
  await h.open("a");
  const pending = Promise.withResolvers();
  h.status = () => pending.promise;
  h.emit([root + "/a/one"]);
  await h.settle();
  h.status = null;
  h.cwd = "C:/fresh";
  h.tree.set(h.cwd, list("fresh"));
  h.git = " M fresh\0";
  h.view.refresh(h.cx);
  await h.settle();
  pending.resolve(ok(" M a/one\0"));
  await h.settle();
  assert.deepEqual(h.snapshot().marks, { "C:/fresh/fresh": "M" });
  await h.compareFull();
});

test("one failed folder does not drop another folder or the Git marks", async () => {
  const h = fixture();
  await h.open("a", "b");
  h.tree.set(root + "/b", list("new"));
  h.listing = path => path.endsWith("/a") ? { code: 1, stderr: "denied" } : ok(JSON.stringify(h.tree.get(path)));
  h.git = "?? b/new\0";
  await h.change(root + "/a/one", root + "/b/new");
  assert.match(h.view.error, /denied/);
  assert.equal(h.view.entries.get("b")[0].name, "new");
  assert.equal(h.view.marks[root + "/b/new"], "A");
  h.listing = null;
  h.view.refresh(h.cx);
  await h.settle();
  assert.equal(h.view.error, null);
});


test("reuses a matching Changes scan but isolates another machine at the same path", async () => {
  const shared = {};
  const h = fixture(shared);
  await h.open();
  const scans = shared[Symbol.for("herdr.repoStatus.v2")];
  const repo = JSON.stringify([null, root]);
  h.emit([root + "/closed/change"]);
  await h.settle();
  h.now += 400;
  scans.set(repo, { started: h.now, status: ok("?? closed/change\0"), watchAt: h.now, pollAt: h.now + 10000 });
  h.tick();
  await h.settle();
  assert.deepEqual(h.calls, []);
  assert.equal(h.view.marks[root + "/closed/change"], "A");
  h.on = "remote";
  h.git = " M .hidden\0";
  h.view.refresh(h.cx);
  await h.settle();
  assert.deepEqual(h.calls, ["sh", "top", "status"]);
  assert.deepEqual(h.snapshot().marks, { "C:/tree/.hidden": "M" });
});

test("manual refresh requested during an update is honored once", async () => {
  const h = fixture();
  await h.open("a", "b");
  const pending = Promise.withResolvers();
  h.listing = () => pending.promise;
  h.emit([root + "/a/one"]);
  await h.settle();
  h.view.refresh(h.cx);
  h.view.refresh(h.cx);
  h.listing = null;
  pending.resolve(ok(JSON.stringify(list("one"))));
  await h.settle();
  h.tick();
  await h.settle();
  assert.deepEqual(h.reads, [root + "/a", root, root + "/a", root + "/b"]);
  assert.equal(h.calls.filter(c => c === "top").length, 1);
});

test("a missed watch path is repaired on the next ten-second safety read", async () => {
  const h = fixture();
  await h.open("a");
  h.tree.set(root + "/a", list("missed"));
  h.git = "?? a/missed\0";
  h.now += 9999;
  h.tick();
  await h.settle();
  assert.equal(h.reads.length, 0);
  h.now += 1;
  h.tick();
  await h.settle();
  assert.deepEqual(h.reads, [root, root + "/a"]);
  assert.equal(h.view.entries.get("a")[0].name, "missed");
  assert.equal(h.view.marks[root + "/a/missed"], "A");
});


test("a folder capped at 500 does not make unrelated edits relist the whole tree", async () => {
  const h = fixture();
  h.tree.set(root + "/a", list(...Array.from({ length: 501 }, (_, i) => String(i))));
  await h.open("a", "b");
  assert.ok(h.view.limited);
  await h.change(root + "/b/two");
  assert.deepEqual(h.reads, [root + "/b"]);
  assert.ok(h.view.limited);
  h.reset();
  h.tree.set(root + "/a", []);
  await h.change(root + "/a/1");
  assert.deepEqual(h.reads, [root + "/a"]);
  assert.equal(h.view.limited, false);
  await h.compareFull();
});

test("index and HEAD activity invalidate marks immediately without listing a folder", async () => {
  const h = fixture();
  await h.open("a");
  for (const path of [".git/index", ".git/HEAD", ".git/refs/heads/topic"]) {
    h.reset();
    h.git = "A  a/one\0";
    h.emit([root + "/" + path]);
    await h.settle();
    assert.deepEqual(h.calls, ["status"]);
    assert.equal(h.view.marks[root + "/a/one"], "A");
  }
});
