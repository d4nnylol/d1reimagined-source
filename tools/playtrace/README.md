<!-- SPDX-FileCopyrightText: Copyright 2026 D1 Reimagined contributors -->
<!-- SPDX-License-Identifier: GPL-2.0-or-later -->

# playtrace

Readers for `d1-playtrace` v1 files, the per-session recording the emulator fork writes when
`D1_PLAYTRACE=<path>` is set. Standard library only, Python 3.10+. Tester traces are private data:
never commit one; the tests build synthetic traces.

Run from the repository root:

```sh
python -m tools.playtrace summary <file> [--json]
python -m tools.playtrace waypoints <file> --min-dist 2.0 [--segment <state name or index>] [--json]
python -m tools.playtrace compare <file1> <file2> ... [--json]
python -m tools.playtrace route <file> --out <file.json> [--segment NAME|INDEX] [--route N] [--from-t MS --to-t MS] [--min-dist 2.0]
python -m tools.playtrace harvest <reports_dir> <corpus_dir>
python -m tools.playtrace best <corpus_dir> --near X,Y,Z [--radius 30] [--top 10] [--json]
```

- **summary**: duration, samples, effective rate, how it ended (stop kind, or truncated when the last
  line was cut off), states with timestamps, per-segment time and distance, hitches (gap events,
  frames over 100 ms), shaders over 50 ms, crash lines, and the input mix (pad, keyboard and mouse,
  or mixed). Distance sums 3D steps between consecutive readable positions; a step over 50 m in one
  sample, or the first position after a `teleport` event, is excluded and counted as a jump or
  teleport. A segment runs from one `state` event to the next (`(start)` before the first one,
  `(all)` when the trace has no state events).
- **waypoints**: x y z yaw t (ms) and a route number. A point is kept when it is at least
  `--min-dist` metres from the last kept one. A new route starts after unreadable positions, a jump
  or a teleport. `--segment` takes a state name (every occurrence) or a segment index from `summary`.
- **compare**: segments are matched by state name and occurrence number, and only those present in
  every file are compared. Per segment: `best` is the fastest, `fast` is within 10% of the best,
  `slow` is the slowest (more than 10% off), `mid` is anything between. A run that is best on some
  segment and slow on another is `mixed` overall; otherwise the overall label comes from the total
  time over the play segments. Play segments are the common `activity:in_world` ones (menus and
  Orbit waiting are left out of the overall); with none in common, every common segment is used and
  the output says so. `--all-segments` always uses every common segment. Runs with equal totals
  share a rank. In `summary`, `t_backwards` counts times `t` went back by more than 1 s (first line
  number given), and the duration is taken from the last `t`.
- **route**: writes the walker's route format, a JSON list of `[x, y, z]` (see `missions/routes/`),
  from the same thinned points as `waypoints`, so it splits at jumps, teleports and unreadable gaps
  in the same places. One route writes `--out` as given; several write `<stem>-<n>.json` and print
  each file's point count, start, end, length (metres), duration and t window. `--route N` writes
  only sub-route N (numbered as in `waypoints`, within the selection). The last position of each
  sub-route is always kept, and stale `<stem>-N.json` files from an earlier run are removed. `--from-t` / `--to-t` keep
  only samples in a time window (ms), e.g. the one `best` prints. `--segment` takes a state name
  (every occurrence, each its own sub-route) or one segment index from `summary`.
- **harvest**: scans `<reports_dir>/R-*/files/*.zip` and copies only members named `playtrace.txt`
  to `<corpus_dir>/<sha256[:12]>.txt`, deduplicated by content (several reports can carry the same
  trace). The zip is untrusted: the member path is never used for output, `..` and absolute names
  and symlinks are skipped, one member is capped at 512 MB (also while streaming), nothing is
  executed. `index.json` lists per trace its report ids, build, emulator, `start_utc`, duration,
  how it ended, crash lines, its `activity:in_world` segments (index, start, time, distance) and the
  input mix. Running it again adds new traces and merges report ids.
- **best**: over a corpus, finds `activity:in_world` stretches (no jump, teleport or state change
  inside) that pass within `--radius` metres (default 30) of a point, and ranks them by time from the
  first sample inside the radius to the last, fastest first, with the path length between. It prints
  the trace id, segment, and the `from_ms`/`to_ms` window for `route --from-t/--to-t`. A stretch
  needs at least two samples in the radius. Write a negative coordinate as `--near=-5,0,0`.

A truncated last line (a crash mid-write) is dropped and reported, never an error. Unknown `#` lines,
line types and `E` kinds are ignored. A file whose first line is not `# d1-playtrace 1` is rejected.
