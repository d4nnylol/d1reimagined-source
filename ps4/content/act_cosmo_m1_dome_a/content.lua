-- SPDX-FileCopyrightText: Copyright 2026 Destiny 1 Preservation Project
-- SPDX-License-Identifier: GPL-2.0-or-later
--
-- The Dark Within: build 56578, activity index 168, world act_cosmo_m1_dome_a. The world's
-- scenario-record facts and the served start region, as the activity host's worlds table
-- (worlds.rs, ACT_COSMO_M1_DOME_A) holds them today. Spike: offline, not read by the live path.
-- `range(a, b)` comes from the prelude.
return {
  world = {
    name = "act_cosmo_m1_dome_a",
    -- PRIVATE checksum (scenario_record+0x0C), from run 2026-10-14-world-act_cosmo_m1_dome_a-1,
    -- see worlds.rs.
    checksum = 0x42FE77A5,
    bubble_count = 22,
    chosen = range(0, 21),
  },
  -- start_region is a private stand-in: bubbles 0, 6, 7, 11, 12 and 20 are PUBLIC, so the world
  -- cannot start in region 0 without a public session (see worlds.rs). Run 2026-10-14-dw-domea4.
  start_region = 8,
  phases = {
    { name = "cosmo_m1_phase00_dome_a" },
  },
  settings = {},
}
