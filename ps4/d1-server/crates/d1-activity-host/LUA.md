<!-- SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project -->
<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
# Lua mission layer (spike, step 1)

`src/lua_content.rs` loads a per-activity `ps4/content/<world>/content.lua` into a typed
`ContentPlan` (world facts, start region, phases, settings). It is offline only: nothing in the
live path calls it. `D1_AH_LUA` (default off, `1` = on) is the knob a later step will read through
`lua_content::enabled()`. With it unset the host behaves exactly as before.

- **Engine**: `mlua` 0.11 (MIT) with the vendored Lua 5.4 (MIT; a test asserts `_VERSION`). Vendored means a C compiler at
  build time and no system Lua. Compatible with GPL-2.0-or-later.
- **Sandbox**: only `table`, `string` and `math`; `io`, `os`, `package`, `debug`, `require`, `load`,
  `dofile` and `loadfile` are absent. 16 MiB memory limit, 5M-instruction budget; both fail with a
  named error.
- **Shape**: the script returns `{ world = {name, checksum, bubble_count, chosen}, start_region,
  phases = { {name, place, wait, complete}, ... }, settings = {...} }`. The prelude gives `range(a, b)`.
- **Worked example**: `ps4/content/act_cosmo_m1_dome_a/content.lua` (The Dark Within). The test
  `dome_a_lua_plan_equals_the_host_tables` checks it against `worlds::KNOWN_WORLDS` and
  `worlds::resolve`.
- Run: `cargo test -p d1-activity-host lua_content -- --nocapture` (prints the load time).
- Not available to scripts (so a script cannot hang or loop past the budget): `pcall`, `xpcall`,
  `error`, `print`, `warn`, `table.sort`, and every `string` function except `format`, `rep`, `sub`,
  `upper`, `lower`, `len`, `byte`, `char` (pattern matching runs in C and skips the instruction hook).
- `d1-activity-host lua-check <file>` (needs `D1_AH_LUA=1`) loads one file and prints the plan.
