// SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project
// SPDX-License-Identifier: GPL-2.0-or-later
//
// How does each mission objective or phase end: on a PREDICATE (sleep_until on a player event,
// trigger or objective state) or on a TIMER (a literal sleep)? Objectives that finish on a timer
// complete without the player, so they are listed for review.
//
//   node tools/timer-lint.mjs <world dir> [--json]
//   node tools/timer-lint.mjs --all <dir containing worlds> [--json] [--top N] [--fail-on-flag]
//
// Read only: any script folder can be passed (a private set outside the repository included); nothing
// is written or copied. Parsing uses BullShcript's own parser (`parseBungieScript`), the same checkout
// the sidecar loads; only the "open value" comment scan reads the raw lines, because comments are not
// in the AST.
//
// A step starts at a call of `.announce()` or `.set_active()` (an objective), or `.start()` / `start_phase()`
// on something named like a phase, inside a script method (thread, def, command_script). It ends at the
// next finish / clear / set_complete call or the next step start, or the end of the method. The method body is
// read in source order, branches and loops flattened: a heuristic, not control-flow analysis. Steps inside
// a method named announce / finish / clear are skipped (the shared objective helpers; the caller owns the
// step), as is a step a def starts and returns from with nothing waited (its caller owns the wait). A step's class:
//   predicate     a sleep_until on something other than a constant before it ends
//   timeout-race  else a sleep_until_timeout (the timeout may win)
//   timer         else a sleep(N) (N a literal or not)
//   none          nothing waits before it ends
// Flags: timer-after-objective (a timer step started by announce / set_active), long-sleep (a literal
// sleep(N) with N >= 20, anywhere), open-value (a line whose comment says "open value").

import { readdirSync, statSync } from "node:fs";
import { basename, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { loadBullshcript } from "../src/bullshcript.mjs";

export const LONG_SLEEP_SECONDS = 20;
const OBJECTIVE_STARTERS = new Set(["announce", "set_active"]);
const ENDERS = new Set(["finish", "clear", "set_complete"]);
const HELPER_METHODS = new Set(["announce", "finish", "clear"]);
const CONSTANT_KINDS = new Set(["number", "string", "bool", "nil"]);

function* nodes(node) {
  if (Array.isArray(node)) {
    for (const n of node) yield* nodes(n);
  } else if (node && typeof node === "object") {
    yield node;
    for (const v of Object.values(node)) yield* nodes(v);
  }
}

function calleeInfo(call) {
  const c = call.callee;
  if (c?.kind === "name") return { name: c.name, receiver: undefined };
  if (c?.kind === "attr") {
    const o = c.object;
    return { name: c.name, receiver: o?.kind === "name" ? o.name : o?.kind === "attr" ? o.name : undefined };
  }
  return { name: undefined, receiver: undefined };
}

// The events of one method body, in evaluation order.
function events(body) {
  const out = [];
  for (const n of nodes(body)) {
    if (n.kind !== "call") continue;
    const { name, receiver } = calleeInfo(n);
    if (!name) continue;
    const arg0 = n.args?.[0];
    let ev;
    if (name === "sleep") {
      ev = { type: "sleep", seconds: arg0?.kind === "number" ? arg0.value : undefined };
    } else if (name === "sleep_until") {
      ev = CONSTANT_KINDS.has(arg0?.kind) ? undefined : { type: "predicate" };
    } else if (name === "sleep_until_timeout") {
      ev = { type: "timeout" };
    } else if (OBJECTIVE_STARTERS.has(name)) {
      ev = { type: "start", starter: name, receiver, objective: true };
    } else if (name === "start_phase" || (name === "start" && /phase/i.test(receiver ?? ""))) {
      ev = { type: "start", starter: name, receiver, objective: false };
    } else if (ENDERS.has(name)) {
      ev = { type: "end" };
    }
    if (ev) out.push({ ...ev, line: n.line, start: n.start, end: n.end });
  }
  return out.sort((a, b) => a.end - b.end || b.start - a.start);
}

function classify(waits) {
  if (waits.some((w) => w.type === "predicate")) return "predicate";
  if (waits.some((w) => w.type === "timeout")) return "timeout-race";
  if (waits.some((w) => w.type === "sleep")) return "timer";
  return "none";
}

// Steps and flags of one parsed file. `ast` is parseBungieScript's result, `text` the source.
export function analyseAst(path, ast, text) {
  const steps = [];
  const flags = [];
  for (const decl of ast.decls ?? []) {
    for (const m of decl.members ?? []) {
      if (!Array.isArray(m.body)) continue;
      const evs = events(m.body);
      for (const e of evs) {
        if (e.type === "sleep" && e.seconds !== undefined && e.seconds >= LONG_SLEEP_SECONDS) {
          flags.push({ file: path, kind: "long-sleep", line: e.line, detail: `sleep(${e.seconds}) in ${m.name}` });
        }
      }
      if (HELPER_METHODS.has(m.name)) continue;
      for (let i = 0; i < evs.length; i++) {
        const s = evs[i];
        if (s.type !== "start") continue;
        const waits = [];
        let j = i + 1;
        for (; j < evs.length && evs[j].type !== "start" && evs[j].type !== "end"; j++) waits.push(evs[j]);
        const cls = classify(waits);
        // A def that starts a step and returns with nothing in between hands the wait to its caller.
        if (m.kind === "def" && cls === "none" && j === evs.length) continue;
        const sleeps = waits.filter((w) => w.type === "sleep");
        const seconds = sleeps.every((w) => w.seconds !== undefined)
          ? sleeps.reduce((a, w) => a + w.seconds, 0)
          : undefined;
        steps.push({
          class: cls,
          file: path,
          line: s.line,
          method: m.name,
          objective: s.objective,
          receiver: s.receiver,
          seconds: cls === "timer" ? seconds : undefined,
          starter: s.starter,
        });
        if (cls === "timer" && s.objective) {
          flags.push({
            detail: `${s.receiver ?? "?"}.${s.starter}() in ${m.name} ends on a timer${seconds === undefined ? "" : ` (${seconds} s)`}`,
            file: path,
            kind: "timer-after-objective",
            line: s.line,
          });
        }
      }
    }
  }
  text.split(/\r?\n/).forEach((l, i) => {
    if (/open value/i.test(l)) flags.push({ detail: "open value", file: path, kind: "open-value", line: i + 1 });
  });
  return { flags, steps };
}

const CLASSES = ["predicate", "timer", "timeout-race", "none"];

function totals(steps, flags) {
  const t = { flagged: flags.length, steps: steps.length };
  for (const c of CLASSES) t[c] = steps.filter((s) => s.class === c).length;
  t.flags = {};
  for (const f of flags) t.flags[f.kind] = (t.flags[f.kind] ?? 0) + 1;
  return t;
}

// Lints every script file under `dir`; `api` is BullShcript's API.
export function lintWorld(api, dir) {
  const files = api.loadScriptFolder(dir).files;
  const steps = [];
  const flags = [];
  const parseErrors = [];
  for (const f of files) {
    let ast;
    try {
      ast = api.parseBungieScript(f.text, f.path);
    } catch (error) {
      parseErrors.push({ file: f.path, message: String(error?.message ?? error).split("\n")[0] });
      continue;
    }
    const r = analyseAst(f.path, ast, f.text);
    steps.push(...r.steps);
    flags.push(...r.flags);
  }
  flags.sort((a, b) => a.file.localeCompare(b.file) || a.line - b.line || a.kind.localeCompare(b.kind));
  return { files: files.length, flags, parseErrors, steps, totals: totals(steps, flags), world: basename(resolve(dir)) };
}

export function worldDirs(root) {
  return readdirSync(root)
    .filter((n) => statSync(join(root, n)).isDirectory())
    .sort();
}

function parseArgs(argv) {
  const o = { all: false, failOnFlag: false, json: false, top: 0, dir: undefined };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--all") o.all = true;
    else if (a === "--json") o.json = true;
    else if (a === "--fail-on-flag") o.failOnFlag = true;
    else if (a === "--top") o.top = Number(argv[++i]);
    else if (!a.startsWith("--") && !o.dir) o.dir = a;
    else throw new Error(`unknown argument ${a}`);
  }
  if (!o.dir) throw new Error("usage: timer-lint.mjs <world dir> | --all <dir of worlds> [--json] [--top N] [--fail-on-flag]");
  return o;
}

function printWorld(r) {
  const t = r.totals;
  console.log(
    `${r.world}: steps ${t.steps}, predicate ${t.predicate}, timer ${t.timer}, timeout-race ${t["timeout-race"]}, none ${t.none}, flagged ${t.flagged}` +
      ` (${Object.entries(t.flags).map(([k, v]) => `${k} ${v}`).join(", ") || "none"})`,
  );
  for (const f of r.flags) console.log(`  ${f.file}:${f.line}  ${f.kind}  ${f.detail}`);
  for (const e of r.parseErrors) console.log(`  ${e.file}  parse error: ${e.message}`);
}

async function main() {
  const o = parseArgs(process.argv.slice(2));
  const bs = await loadBullshcript();
  const root = resolve(o.dir);
  const results = (o.all ? worldDirs(root).map((n) => join(root, n)) : [root])
    .map((d) => lintWorld(bs.api, d))
    .filter((r) => !o.all || r.files > 0);
  if (o.json) {
    console.log(JSON.stringify(o.all ? results : results[0], null, 2));
  } else if (!o.all) {
    printWorld(results[0]);
  } else {
    console.log("world\tsteps\tpredicate\ttimer\ttimeout-race\tnone\tflagged\ttimer-after-objective");
    for (const r of results) {
      const t = r.totals;
      console.log(`${r.world}\t${t.steps}\t${t.predicate}\t${t.timer}\t${t["timeout-race"]}\t${t.none}\t${t.flagged}\t${t.flags["timer-after-objective"] ?? 0}`);
    }
    if (o.top > 0) {
      console.log(`\nworst ${o.top} by timer-after-objective:`);
      [...results]
        .sort((a, b) => (b.totals.flags["timer-after-objective"] ?? 0) - (a.totals.flags["timer-after-objective"] ?? 0))
        .slice(0, o.top)
        .forEach((r) => console.log(`${r.totals.flags["timer-after-objective"] ?? 0}\t${r.world}`));
    }
  }
  const flagged = results.reduce((n, r) => n + r.totals.flagged, 0);
  if (o.failOnFlag && flagged > 0) process.exit(1);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    console.error(error.message);
    process.exit(2);
  });
}
