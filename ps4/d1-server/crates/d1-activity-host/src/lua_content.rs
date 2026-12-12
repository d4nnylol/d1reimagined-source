// SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project
// SPDX-License-Identifier: GPL-2.0-or-later

//! The Lua mission layer, step 1 (spike): a per-activity `content.lua` loaded into a typed
//! [`ContentPlan`]. Offline only. Nothing in the live path calls this, and `D1_AH_LUA` (default off)
//! is the knob a later step will read through [`enabled`].
//!
//! The script runs in a sandbox: only the `table`, `string` and `math` libraries, no `io`, `os`,
//! `package`, `debug`, `require`, `load`, `dofile` or `loadfile`. It has a memory limit and an
//! instruction budget, so a bad script fails with an error and never hangs or exhausts the host.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use anyhow::{anyhow, Context, Result};
use mlua::{HookTriggers, Lua, LuaOptions, LuaSerdeExt, StdLib, Value, VmState};
use serde::Deserialize;

/// The knob that will switch the Lua layer on. Default off.
pub const KNOB: &str = "D1_AH_LUA";
/// Memory a content script may use.
pub const MEMORY_LIMIT: usize = 16 * 1024 * 1024;
/// VM instructions a content script may run.
pub const INSTRUCTION_BUDGET: u64 = 5_000_000;

/// Helpers every content script may use. Plain Lua, run in the same sandbox.
const PRELUDE: &str = "function range(a, b) local t = {} for i = a, b do t[#t + 1] = i end return t end";

/// The world's scenario-record facts (the fields of `worlds::KnownWorld` the client checks).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WorldPlan {
    pub name: String,
    pub checksum: u32,
    pub bubble_count: u32,
    pub chosen: Vec<usize>,
}

/// One phase of an activity. `place` rows are free-form for now: the placement API is a later step.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PhasePlan {
    pub name: String,
    #[serde(default)]
    pub place: Vec<BTreeMap<String, serde_json::Value>>,
    #[serde(default)]
    pub wait: Option<String>,
    #[serde(default)]
    pub complete: bool,
}

/// What one `content.lua` declares.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ContentPlan {
    pub world: WorldPlan,
    pub start_region: u32,
    #[serde(default)]
    pub phases: Vec<PhasePlan>,
    #[serde(default)]
    pub settings: BTreeMap<String, serde_json::Value>,
}

/// Is the Lua layer switched on (`D1_AH_LUA=1`)? Default off.
pub fn enabled() -> bool {
    std::env::var(KNOB).is_ok_and(|v| v == "1")
}

/// Where an activity's content lives under a content root: `<root>/<world>/content.lua`.
pub fn content_path(root: &Path, world: &str) -> std::path::PathBuf {
    root.join(world).join("content.lua")
}

fn sandbox() -> Result<Lua> {
    let lua = Lua::new_with(StdLib::TABLE | StdLib::STRING | StdLib::MATH, LuaOptions::default())
        .map_err(|e| anyhow!("lua init: {e}"))?;
    lua.set_memory_limit(MEMORY_LIMIT).map_err(|e| anyhow!("lua memory limit: {e}"))?;
    let used = Arc::new(AtomicU64::new(0));
    const STEP: u32 = 1000;
    lua.set_hook(HookTriggers::new().every_nth_instruction(STEP), move |_, _| {
        if used.fetch_add(STEP as u64, Ordering::Relaxed) >= INSTRUCTION_BUDGET {
            Err(mlua::Error::runtime("instruction budget exceeded"))
        } else {
            Ok(VmState::Continue)
        }
    })
    .map_err(|e| anyhow!("lua instruction hook: {e}"))?;
    // The base library still carries loaders that reach the file system or compile text, and the
    // error catchers (`pcall`, `xpcall`, `error`) that would let a script swallow the budget error.
    // With no catcher the hook's error cannot be caught, and it keeps firing once the budget is spent.
    let g = lua.globals();
    for name in [
        "dofile", "loadfile", "load", "loadstring", "require", "collectgarbage", "pcall", "xpcall",
        "error", "print", "warn",
    ] {
        g.set(name, Value::Nil).map_err(|e| anyhow!("lua sandbox: {e}"))?;
    }
    // Pattern matching runs in C and never reaches the instruction hook (a pathological pattern is
    // exponential), so only the safe string functions stay. The string metatable's `__index` is this
    // same table, so `("x"):find` goes too. `table.sort` calls back into Lua from C: removed.
    let string: mlua::Table = g.get("string").map_err(|e| anyhow!("lua sandbox: {e}"))?;
    let keep = ["format", "rep", "sub", "upper", "lower", "len", "byte", "char"];
    let names: Vec<String> = string
        .pairs::<String, Value>()
        .filter_map(|kv| kv.ok().map(|(k, _)| k))
        .collect();
    for name in names.into_iter().filter(|n| !keep.contains(&n.as_str())) {
        string.set(name, Value::Nil).map_err(|e| anyhow!("lua sandbox: {e}"))?;
    }
    let table: mlua::Table = g.get("table").map_err(|e| anyhow!("lua sandbox: {e}"))?;
    table.set("sort", Value::Nil).map_err(|e| anyhow!("lua sandbox: {e}"))?;
    Ok(lua)
}

impl ContentPlan {
    /// Load a `content.lua` from `path`.
    pub fn load_file(path: &Path) -> Result<Self> {
        let src = std::fs::read_to_string(path).with_context(|| format!("reading {}", path.display()))?;
        Self::load_str(&path.display().to_string(), &src)
    }

    /// Run `src` (named `file` in errors) in the sandbox and convert the table it returns.
    pub fn load_str(file: &str, src: &str) -> Result<Self> {
        let lua = sandbox()?;
        lua.load(PRELUDE).set_name("prelude").exec().map_err(|e| anyhow!("prelude: {e}"))?;
        let value: Value = lua
            .load(src)
            .set_name(format!("@{file}"))
            .eval()
            .map_err(|e| anyhow!("{file}: {e}"))?;
        if !matches!(value, Value::Table(_)) {
            return Err(anyhow!("{file}: content.lua must return a table"));
        }
        lua.from_value(value).map_err(|e| anyhow!("{file}: bad content table: {e}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::worlds;

    const DOME_A: &str = "act_cosmo_m1_dome_a";

    fn dome_a_path() -> std::path::PathBuf {
        content_path(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../content"), DOME_A)
    }

    #[test]
    fn parses_a_content_table() {
        let src = r#"return {
            world = { name = "w", checksum = 7, bubble_count = 3, chosen = range(0, 2) },
            start_region = 4,
            phases = { { name = "p", place = { { squad = "s", region = 4 } }, wait = "dead", complete = true } },
            settings = { public = true },
        }"#;
        let p = ContentPlan::load_str("t.lua", src).unwrap();
        assert_eq!(p.world.chosen, vec![0, 1, 2]);
        assert_eq!(p.start_region, 4);
        assert_eq!(p.phases[0].wait.as_deref(), Some("dead"));
        assert!(p.phases[0].complete);
        assert_eq!(p.phases[0].place[0]["squad"], "s");
        assert_eq!(p.settings["public"], true);
    }

    #[test]
    fn errors_name_the_file_and_field() {
        let e = ContentPlan::load_str("x.lua", "return { start_region = 1 }").unwrap_err().to_string();
        assert!(e.contains("x.lua") && e.contains("world"), "{e}");
        let e = ContentPlan::load_str("y.lua", r#"return { world = { name = "w", checksum = 1, bubble_count = 1, chosen = {}, bogus = 1 }, start_region = 0 }"#)
            .unwrap_err()
            .to_string();
        assert!(e.contains("y.lua") && e.contains("bogus"), "{e}");
        let e = ContentPlan::load_str("z.lua", "return 5").unwrap_err().to_string();
        assert!(e.contains("z.lua"), "{e}");
        let e = ContentPlan::load_str("s.lua", "return {").unwrap_err().to_string();
        assert!(e.contains("s.lua"), "{e}");
    }

    #[test]
    fn sandbox_has_no_io_os_or_loaders() {
        for name in ["io", "os", "require", "package", "debug", "dofile", "loadfile", "load"] {
            let src = format!("assert({name} == nil, '{name} is reachable') return nil");
            let e = ContentPlan::load_str("sb.lua", &src).unwrap_err().to_string();
            // The assert passes; the only failure is "must return a table".
            assert!(e.contains("must return a table"), "{name}: {e}");
        }
    }

    #[test]
    fn runaway_scripts_fail_cleanly() {
        let e = ContentPlan::load_str("loop.lua", "while true do end").unwrap_err().to_string();
        assert!(e.contains("instruction budget"), "{e}");
        let e = ContentPlan::load_str("mem.lua", "local s = string.rep('x', 1024 * 1024 * 1024) return {}")
            .unwrap_err()
            .to_string();
        assert!(e.to_lowercase().contains("memory"), "{e}");
        let e = ContentPlan::load_str("mem2.lua", "local t = {} for i = 1, 1e9 do t[i] = {i} end return t")
            .unwrap_err()
            .to_string();
        assert!(e.to_lowercase().contains("memory") || e.contains("instruction budget"), "{e}");
    }

    /// The Lua plan for The Dark Within equals the world row the host holds today
    /// (`worlds::ACT_COSMO_M1_DOME_A`: name, checksum, bubbles, chosen set and start region).
    #[test]
    fn dome_a_lua_plan_equals_the_host_tables() {
        let started = std::time::Instant::now();
        let plan = ContentPlan::load_file(&dome_a_path()).unwrap();
        println!("content.lua load: {:?}", started.elapsed());

        let w = worlds::lookup(DOME_A).expect("dome_a row");
        assert_eq!(plan.world.name, w.name);
        assert_eq!(plan.world.checksum, w.checksum);
        assert_eq!(plan.world.bubble_count, w.bubble_count);
        assert_eq!(plan.world.chosen, w.chosen.to_vec());

        assert_eq!(Some(plan.start_region), w.start_region);
        // The host has no table of phases yet, so only their presence is checked.
        assert!(!plan.phases.is_empty());
    }

    /// The budget error cannot be swallowed: no `pcall` to catch it, and the hook keeps failing.
    #[test]
    fn a_script_cannot_catch_the_budget_error() {
        let src = "while true do pcall(function() local i=0 while true do i=i+1 end end) end return {}";
        let started = std::time::Instant::now();
        assert!(ContentPlan::load_str("catch.lua", src).is_err());
        assert!(started.elapsed() < std::time::Duration::from_secs(20));
        for name in ["pcall", "xpcall", "error", "print", "warn"] {
            let src = format!("assert({name} == nil) return nil");
            let e = ContentPlan::load_str("c.lua", &src).unwrap_err().to_string();
            assert!(e.contains("must return a table"), "{name}: {e}");
        }
    }

    /// Pattern matching and the other C-side string/table functions that skip the hook are gone.
    #[test]
    fn unsafe_string_functions_are_unavailable() {
        for src in [
            r#"return { x = ("x"):find("x") }"#,
            r#"return { x = string.find("x", "x") }"#,
            r#"return { x = string.match("x", "x") }"#,
            r#"return { x = string.gmatch("x", "x") }"#,
            r#"return { x = string.gsub("x", "x", "y") }"#,
            r#"return { x = string.dump() }"#,
            r#"table.sort({3, 1, 2}) return {}"#,
        ] {
            assert!(ContentPlan::load_str("p.lua", src).is_err(), "{src}");
        }
        let src = r#"return { world = { name = string.upper(string.sub(string.format("%sabc", "x"), 1, 2)), checksum = 1, bubble_count = 1, chosen = {} }, start_region = 0 }"#;
        assert_eq!(ContentPlan::load_str("ok.lua", src).unwrap().world.name, "XA");
    }

    /// `lua54` must really build Lua 5.4 (lua-src 550 would be 5.5).
    #[test]
    fn the_vendored_lua_is_5_4() {
        let lua = sandbox().unwrap();
        let v: String = lua.load("return _VERSION").eval().unwrap();
        assert_eq!(v, "Lua 5.4");
    }

    #[test]
    fn knob_defaults_off() {
        if std::env::var(KNOB).is_err() {
            assert!(!enabled());
        }
    }
}
