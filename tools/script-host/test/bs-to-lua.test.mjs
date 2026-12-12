// SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project
// SPDX-License-Identifier: GPL-2.0-or-later
//
// tools/bs-to-lua.mjs on small scripts written for these tests (none from any game or
// reconstructed script), and on one committed world. Offline: it checks what BullShcript's
// compiler emits and that compileLua accepts it, nothing about a game. Skips without a
// built BullShcript checkout.

import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";
import { describe, it } from "node:test";
import { bsToLua, checkOut, REPO_ROOT, SCRIPTS_56578, summarise, worldDirs, writeWorld } from "../tools/bs-to-lua.mjs";
import { findBullshcript, loadBullshcript } from "../src/bullshcript.mjs";
import { ScriptSet } from "../src/scripts.mjs";

const skip = findBullshcript() ? false : "no built BullShcript checkout (set D1_TIGER_DIR)";
if (skip) console.log(`# skipped: ${skip}`);

function world(files) {
  const dir = mkdtempSync(join(tmpdir(), "bs2lua-"));
  for (const [path, text] of Object.entries(files)) {
    const full = join(dir, path);
    mkdirSync(dirname(full), { recursive: true });
    writeFileSync(full, text);
  }
  return dir;
}

describe("bs-to-lua", { skip }, () => {
  it("emits Lua with the class shape for a small .esp, and compileLua accepts it", async () => {
    const dir = world({
      "es/tw/tw_mission1.esp": "script init(): pass\n\nscript main():\n    print(\"hello\")\n",
      "es/utility_scripts/tw_util.esu": "def twice(x):\n    return x + x\n",
    });
    try {
      const bs = await loadBullshcript();
      const result = bsToLua(bs, ScriptSet.fromDir(bs.api, dir));
      assert.deepEqual(result.diagnostics.filter((d) => d.severity === "error"), []);
      const names = result.decls.map((d) => d.decl).sort();
      assert.deepEqual(names, ["tw_mission1", "tw_util"]);
      const mission = result.decls.find((d) => d.decl === "tw_mission1");
      assert.equal(mission.source, "es/tw/tw_mission1.esp");
      assert.match(mission.lua, /^local _M = \{\}/);
      assert.match(mission.lua, /function _M\.instance:main_d_execute_impl\(\)/);
      assert.match(mission.lua, /return _M\s*$/);
      assert.ok(result.decls.every((d) => d.luaOk), "compileLua accepts every output");
      assert.ok(mission.lineMap.length > 1);
      const out = join(dir, "out");
      writeWorld(result, out, "tw");
      const index = JSON.parse(readFileSync(join(out, "index.json"), "utf8"));
      assert.equal(index.files.length, 2);
      for (const f of index.files) {
        assert.ok(existsSync(join(out, f.file)));
        assert.equal(f.luaOk, true);
      }
      assert.equal(summarise("tw", result).failures, 0);
    } finally {
      rmSync(dir, { force: true, recursive: true });
    }
  });

  it("reports a broken script with its path and line", async () => {
    const dir = world({
      "es/tw/tw_bad_mission1.esp": "script main():\n    x = = 1\n",
    });
    try {
      const bs = await loadBullshcript();
      const result = bsToLua(bs, ScriptSet.fromDir(bs.api, dir));
      const errors = result.diagnostics.filter((d) => d.severity === "error");
      assert.ok(errors.length > 0, "an error diagnostic");
      assert.match(errors[0].text, /^es\/tw\/tw_bad_mission1\.esp:\d+: error: /);
      assert.ok(summarise("tw", result).failures > 0);
    } finally {
      rmSync(dir, { force: true, recursive: true });
    }
  });

  it("compiles a whole committed world with no failures", async () => {
    const bs = await loadBullshcript();
    const name = "act_cosmo_m0_highway";
    assert.ok(worldDirs().includes(name));
    const result = bsToLua(bs, ScriptSet.fromDir(bs.api, join(SCRIPTS_56578, name)));
    const s = summarise(name, result);
    assert.ok(s.decls > 0);
    assert.equal(s.failures, 0);
  });
});

describe("bs-to-lua output safety", { skip }, () => {
  const tmp = () => mkdtempSync(join(tmpdir(), "bs2lua-out-"));
  const result = { decls: [], diagnostics: [] };

  it("refuses a file, the world folder, its parent and a non-empty folder with no index", () => {
    const base = tmp();
    try {
      const w = join(base, "world");
      mkdirSync(join(w, "es"), { recursive: true });
      writeFileSync(join(w, "es", "a.esp"), "script main(): pass\n");
      const file = join(base, "afile");
      writeFileSync(file, "keep");
      assert.throws(() => checkOut(file, w), /is a file/);
      assert.throws(() => checkOut(w, w), /world folder/);
      assert.throws(() => checkOut(join(w, "es"), w), /world folder/);
      assert.throws(() => checkOut(base, w), /world folder/);
      const other = join(base, "other");
      mkdirSync(other);
      writeFileSync(join(other, "precious.txt"), "keep");
      assert.throws(() => writeWorld(result, other, "x", w), /no index\.json/);
      assert.equal(readFileSync(join(other, "precious.txt"), "utf8"), "keep");
      assert.equal(readFileSync(join(w, "es", "a.esp"), "utf8"), "script main(): pass\n");
    } finally {
      rmSync(base, { force: true, recursive: true });
    }
  });

  it("refuses an output folder inside the repository", () => {
    assert.throws(() => checkOut(REPO_ROOT, undefined), /inside the repository/);
    assert.throws(() => checkOut(join(REPO_ROOT, "tools", "x-out"), undefined), /inside the repository/);
    assert.throws(() => checkOut(join(REPO_ROOT, "..", basename(REPO_ROOT), "tools", "y"), undefined), /inside the repository/);
    // a child whose name starts with two dots is still inside
    assert.throws(() => checkOut(join(REPO_ROOT, "..x"), undefined), /inside the repository/);
    assert.throws(() => checkOut(join(REPO_ROOT, "..x", "y"), undefined), /inside the repository/);
  });

  it("a rerun removes only the files the last index listed", () => {
    const out = join(tmp(), "out");
    try {
      const mk = (names) => ({
        decls: names.map((n) => ({ decl: n, file: `${n}.lua`, lua: "return 1", luaLines: 1, luaOk: true, globals: [], lineMap: [] })),
        diagnostics: [],
      });
      writeWorld(mk(["a", "b"]), out, "w", undefined);
      writeFileSync(join(out, "mine.txt"), "keep");
      writeWorld(mk(["a"]), out, "w", undefined);
      assert.ok(existsSync(join(out, "a.lua")));
      assert.ok(!existsSync(join(out, "b.lua")), "a file only the old run wrote is cleared");
      assert.ok(existsSync(join(out, "mine.txt")), "a file the tool never wrote stays");
      // a hand-edited index can't make it delete anything but generated .lua
      writeFileSync(join(out, "index.json"), JSON.stringify({ files: [{ file: "mine.txt" }, { file: "../x.lua" }] }));
      writeWorld(mk(["a"]), out, "w", undefined);
      assert.ok(existsSync(join(out, "mine.txt")), "a non-.lua entry in the index is never deleted");
    } finally {
      rmSync(dirname(out), { force: true, recursive: true });
    }
  });

  it("names duplicates with the next free name", async () => {
    const dir = world({
      "es/tw/x.esp": "script main(): pass\n",
      "es/tw2/x.esp": "script main(): pass\n",
      "es/tw3/x.1.esp": "script main(): pass\n",
    });
    try {
      const bs = await loadBullshcript();
      const r = bsToLua(bs, ScriptSet.fromDir(bs.api, dir));
      const files = r.decls.map((d) => d.file);
      assert.equal(new Set(files).size, files.length, `unique: ${files}`);
    } finally {
      rmSync(dir, { force: true, recursive: true });
    }
  });

  it("treats an empty D1_BULLSHCRIPT_DIR as no checkout", () => {
    assert.equal(findBullshcript({ D1_BULLSHCRIPT_DIR: "" }), undefined);
  });
});
