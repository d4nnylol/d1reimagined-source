// SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project
// SPDX-License-Identifier: GPL-2.0-or-later
//
// tools/timer-lint.mjs on small scripts written for these tests (none from any game), on one committed
// world and on the whole committed 56578 folder. Offline: it checks how the lint classifies a script,
// nothing about a game. Skips without a built BullShcript checkout (it needs BullShcript's parser).

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { before, describe, it } from "node:test";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { findBullshcript, loadBullshcript } from "../src/bullshcript.mjs";
import { analyseAst, lintWorld, worldDirs } from "../tools/timer-lint.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const TOOL = join(HERE, "../tools/timer-lint.mjs");
const SCRIPTS = join(HERE, "../../../ps4/scripts/56578");
const skip = findBullshcript() ? false : "no built BullShcript checkout (set D1_TIGER_DIR)";
if (skip) console.log(`# skipped: ${skip}`);

describe("timer-lint", { skip }, () => {
  let api;
  before(async () => {
    api = (await loadBullshcript()).api;
  });

  const lint = (text) => analyseAst("t.esp", api.parseBungieScript(text, "t.esp"), text);
  const classes = (text) => lint(text).steps.map((s) => s.class);
  const mission = (body) => `script init(): pass\n\nscript main():\n${body.map((l) => `    ${l}`).join("\n")}\n`;

  it("classes a step that waits on a predicate", () => {
    const r = lint(mission(["o.set_active()", "sleep_until(pt_a.is_triggered())", "o.finish()"]));
    assert.deepEqual(r.steps.map((s) => s.class), ["predicate"]);
    assert.deepEqual(r.flags, []);
  });

  it("classes a literal sleep before finish as a timer and flags it", () => {
    const r = lint(mission(["o.announce()", "sleep(5)", "o.finish()"]));
    assert.deepEqual(r.steps.map((s) => [s.class, s.seconds, s.line]), [["timer", 5, 4]]);
    assert.deepEqual(r.flags.map((f) => [f.kind, f.line]), [["timer-after-objective", 4]]);
  });

  it("classes sleep_until_timeout as a timeout race, and a predicate beats a timer", () => {
    assert.deepEqual(classes(mission(["o.announce()", "sleep_until_timeout(b.is_alive(), 30)", "o.finish()"])), ["timeout-race"]);
    assert.deepEqual(classes(mission(["o.announce()", "sleep(2)", "sleep_until(pt_a.is_triggered())", "o.finish()"])), ["predicate"]);
  });

  it("classes a step with nothing waited as none, and ends a step at the next start", () => {
    assert.deepEqual(classes(mission(["a.announce()", "b.announce()", "sleep_until(x.done())", "b.finish()"])), ["none", "predicate"]);
  });

  it("treats a constant sleep_until as no wait", () => {
    assert.deepEqual(classes(mission(["o.announce()", "sleep_until(true)", "o.finish()"])), ["none"]);
  });

  it("flags a literal sleep of 20 s or more anywhere, and not a shorter one", () => {
    const r = lint(mission(["sleep(20)", "sleep(19)", "sleep_until(x.go())"]));
    assert.deepEqual(r.flags.map((f) => [f.kind, f.line]), [["long-sleep", 4]]);
  });

  it("flags a line with an open value comment", () => {
    const r = lint(mission(["sleep_until(x.go())  # open value: ours"]));
    assert.deepEqual(r.flags.map((f) => [f.kind, f.line]), [["open-value", 4]]);
  });

  it("starts a phase step on start() of a phase-named receiver", () => {
    assert.deepEqual(classes(mission(["phase_two.start()", "sleep(3)", "phase_two.finish()"])), ["timer"]);
    assert.deepEqual(classes(mission(["door.start()", "sleep(3)"])), []);
  });

  it("leaves the shared helper methods and a def that only starts a step to their callers", () => {
    const text = "def announce():\n    o.set_active()\n\ndef open_it(o):\n    o.set_active()\n";
    assert.deepEqual(lint(text).steps, []);
  });

  it("reads a folder, reports a parse error per file and writes nothing", () => {
    const dir = mkdtempSync(join(tmpdir(), "timerlint-"));
    try {
      mkdirSync(join(dir, "es"), { recursive: true });
      writeFileSync(join(dir, "es", "a_mission1.esp"), mission(["o.announce()", "sleep(3)", "o.finish()"]));
      const r = lintWorld(api, dir);
      assert.equal(r.totals.timer, 1);
      assert.equal(r.totals.steps, 1);
      assert.equal(r.flags[0].file, "es/a_mission1.esp");
    } finally {
      rmSync(dir, { force: true, recursive: true });
    }
  });

  it("flags the scan step of act_moon_m5_strength mission1 (sleep(10) after announce)", () => {
    const r = lintWorld(api, join(SCRIPTS, "act_moon_m5_strength"));
    const hit = r.flags.filter((f) => f.kind === "timer-after-objective" && f.file.endsWith("_mission1.esp"));
    assert.equal(hit.length, 1);
    assert.match(hit[0].detail, /\(10 s\)/);
    const step = r.steps.find((s) => s.file.endsWith("_mission1.esp"));
    assert.equal(step.class, "timer");
    assert.equal(step.seconds, 10);
  });

  it("--all over the committed 56578 folder prints a table and exits 0; --fail-on-flag exits 1", () => {
    const run = (...args) => spawnSync(process.execPath, [TOOL, ...args], { encoding: "utf8" });
    const all = run("--all", SCRIPTS);
    assert.equal(all.status, 0, all.stderr);
    const rows = all.stdout.trim().split("\n");
    assert.match(rows[0], /^world\tsteps\tpredicate\ttimer\t/);
    assert.equal(rows.length - 1, worldDirs(SCRIPTS).length);
    assert.ok(rows.some((r) => r.startsWith("act_moon_m5_strength\t")));
    assert.equal(run("--all", SCRIPTS, "--fail-on-flag").status, 1);
    const json = run(join(SCRIPTS, "act_moon_m5_strength"), "--json");
    assert.equal(json.status, 0, json.stderr);
    assert.equal(JSON.parse(json.stdout).world, "act_moon_m5_strength");
  });
});
