# SPDX-License-Identifier: GPL-2.0-or-later
"""Turn a live activity-host capture into a named event trace, and compare traces of one mission.

    d1_capture_trace.py trace CAPTURE.pcap --bundles DIR --world NAME [--out TRACE.tsv]
    d1_capture_trace.py align TRACE.tsv TRACE.tsv [...] [--tolerance 0.3] [--out FILE]
    d1_capture_trace.py intra TRACE.tsv [--tolerance 0.3] [--out FILE]

`trace` reads one SRCP capture (d1_srcp.py; notes/d1-live-captures-2026-11-05.md) and writes the
mission host's story as TSV, `t_rel host dir kind name detail`:

- t_rel is seconds at 0.1 s resolution from the host's first activity_join incident (51539's 2426);
- the rows are the host's sensor rows that changed (udt 5: objective, sequence, lifetime, squad,
  trigger, scoreboard kinds), the incidents either side reported (udt 18), and the slice sets the
  client walked (udt 21 +0xB8);
- a row is named from the bundle export (`group/kind/index`, the world's `bundles-56578/<world>.json`),
  an incident from the 51539 -> 56578 name-hash join (ps4/fixtures/56578/incidents-51539-to-56578.tsv;
  the name hash joins the builds, never a position); else `kind:<k>/<group>/<index>` or `incident:<id>`;
- an objective row's body size is its state: 21 bits announce, 85 complete, 3160 idle, anything else
  active (the first after an announce or idle) or update.

`align` matches the events of two or more traces of the same mission by name (a longest common
subsequence, never by time), and classifies the gap between each consecutive matched pair: `constant`
when every run's gap agrees within the tolerance (a script timer), `variable` when they do not
(a player wait), `single` with one run. `intra` does the same inside one trace, taking each repeated
identical (a, b) pair as a sample. Both are offline reads of one or two solo players' runs: a
`constant` is a candidate timer, not proof. Decoding uses the 56578 codec through d1-oracle (D1_EBOOT,
D1_ORACLE), as d1-srcp.py. The captures carry account data: write traces outside the repository.
"""
import argparse
import csv
import fnmatch
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import d1paths  # noqa: E402

COLUMNS = ('t_rel', 'host', 'dir', 'kind', 'name', 'detail')
KIND_NAMES = {32: 'objective', 5: 'sequence', 16: 'lifetime', 1: 'squad', 0x1D: 'trigger', 15: 'scoreboard'}
# Scoreboard and squad rows change with every hit; ask for them with --kinds.
DEFAULT_KINDS = (32, 5, 16, 0x1D)
OBJECTIVE = 32
ANNOUNCE_BITS, COMPLETE_BITS, IDLE_BITS = 21, 85, 3160
ACTIVITY_JOIN = 2426
KILL_NAMES = {'kill', 'any_kill'}
SLICE_SET = 0xB8
TOLERANCE = 0.3
EPS = 1e-9

_srcp = None


def srcp():
    """d1-srcp.py as a module (its file name has a dash), loaded on first use."""
    global _srcp
    if _srcp is None:
        spec = importlib.util.spec_from_file_location('d1srcp_cli', HERE / 'd1-srcp.py')
        _srcp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_srcp)
    return _srcp


# ---- names ---------------------------------------------------------------------------------------

def load_rows(bundles_dir, world):
    """{(group hash, kind, index): row name} from a bundle export (`world` is the file's stem or name)."""
    path = Path(bundles_dir) / (world if world.endswith('.json') else world + '.json')
    doc = json.loads(path.read_text(encoding='utf-8'))
    return {(b['bundle'], r['typeId'], r['typeIndex']): r['name'] for b in doc['bundles'] for r in b['rows']}


def load_incident_names(path=None):
    """{51539 incident id: name} from the name-hash join; ids without a name are left out."""
    path = Path(path) if path else Path(d1paths.fixtures()) / 'incidents-51539-to-56578.tsv'
    out = {}
    with open(path, encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f, delimiter='\t'):
            if row.get('name'):
                out[int(row['index_51539'])] = row['name']
    return out


def row_name(rows, group, kind, index):
    """The bundle's name for a row, else `kind:<k>/<group>/<index>`."""
    return rows.get((group, kind, index)) or f'kind:{kind}/{group:#010x}/{index}'


def incident_name(names, incident):
    """The joined name of a 51539 incident id, else `incident:<id>`."""
    return names.get(incident) or f'incident:{incident}'


def objective_class(bits, previous):
    """announce / complete / idle / active (first after an announce or idle) / update."""
    if bits == ANNOUNCE_BITS:
        return 'announce'
    if bits == COMPLETE_BITS:
        return 'complete'
    if bits == IDLE_BITS:
        return 'idle'
    return 'active' if previous in (None, ANNOUNCE_BITS, IDLE_BITS) else 'update'


# ---- trace building ------------------------------------------------------------------------------

def sensor_events(frames, rows, kinds=DEFAULT_KINDS):
    """Row events from time-ordered sensor frames [(t, [entry, ...])], entries as d1-oracle's
    `sensor decode-batch` gives them (hash, i8, sub, body_bits). An objective is reported when it
    first appears (unless idle) and on every change; any other kind on every change after first sight.
    Returns [(t, kind number, name, detail)]."""
    last, out = {}, []
    for t, entries in frames:
        for e in entries:
            kind = e['i8']
            if kind not in kinds:
                continue
            group, index, bits = int(str(e['hash']), 0), e['sub'], e['body_bits']
            key = (group, kind, index)
            seen = key in last
            if seen and last[key] == bits:
                continue
            previous, last[key] = last.get(key), bits
            if kind == OBJECTIVE:
                cls = objective_class(bits, previous)
                if cls == 'idle' and not seen:
                    continue
                detail = cls
            elif not seen:
                continue
            else:
                detail = f'bits={bits}'
            out.append((t, kind, row_name(rows, group, kind, index), detail))
    return out


def incident_events(messages, words, names):
    """Incident events from a host's udt 18 messages [(t, dir, body)] and their decoded words
    {(18, body): words or None}: [(t, dir, kind, name, detail)] in message order. A kill report
    carries a dozen incident types (kill, any_kill, flanked_kill, ...): the kills reported at one
    time are one `kill` event."""
    sx = srcp()
    out = []
    for t, d, body in messages:
        w = words.get((18, body))
        if not w:
            continue
        named = [incident_name(names, ty) for ty in sx.incident_types(w)]
        if any(n in KILL_NAMES or n.endswith('_kill') for n in named):
            named = ['kill']
        out.extend((t, d, 'incident', n, '') for n in named
                   if n != 'kill' or not out or out[-1][:4] != (t, d, 'incident', 'kill'))
    return out


def slice_events(messages, decoded):
    """Slice-set changes from the client's udt 21 messages [(t, ...)] and their decoded images
    (d1-srcp decode_ordered, same order): [(t, set index)] where the reported set changes."""
    out, cur = [], None
    for (t, *_), w in zip(messages, decoded):
        if not w or SLICE_SET not in w:
            continue
        s = w[SLICE_SET] & 0x3FF
        if s not in (0, 0x3FF) and s != cur:
            cur = s
            out.append((t, s))
    return out


def fmt_t(t):
    return f'{round(t, 1):.1f}'


def build_trace(data, rows, names, kinds=DEFAULT_KINDS, host=None):
    """The mission host's trace of a pcap image: rows [(t_rel, host, dir, kind, name, detail)].
    The mission host is the earliest host serving a sensor group the bundle export knows (or `host`,
    a hex id suffix); t_rel starts at its first activity_join incident, else at its first message."""
    sx = srcp()
    d1 = sx.d1_srcp
    msgs = d1.host_messages(data)
    frames_by = sx.sensor_frames(b for _, d, _, _, u, b in msgs if d == 's2c' and u == sx.SENSOR)
    groups = {g for g, _, _ in rows}
    mission = None
    for t, d, _, h, u, b in msgs:
        if d != 's2c' or u != sx.SENSOR:
            continue
        if host is not None and (h & 0xFFFF) != host:
            continue
        if any(int(str(e['hash']), 0) in groups for e in (frames_by[b] or {}).get('entries', [])):
            mission = h
            break
    if mission is None:
        raise SystemExit('no host serves a group of this world; check --world')
    mine = [m for m in msgs if m[3] == mission]
    inc = [(t, d, b) for t, d, _, _, u, b in mine if u == sx.INCIDENT]
    words = sx.decode_all((18, b) for _, _, b in inc)
    incidents = incident_events(inc, words, names)
    start = None
    for (t, _, b) in inc:
        w = words.get((18, b))
        if w and ACTIVITY_JOIN in sx.incident_types(w):
            start = t
            break
    start = mine[0][0] if start is None else start
    cl = [(t, d, b) for t, d, _, _, u, b in mine if d == 'c2s' and u == 21]
    decoded = sx.decode_ordered((f'{mission:x}', 21, b) for _, _, b in cl)
    events = []
    for t, d, kind, name, detail in incidents:
        events.append((t, d, kind, name, detail))
    for t, s in slice_events(cl, decoded):
        events.append((t, 'c2s', 'slice', f'slice_set:{s}', ''))
    frames = [(t, (frames_by[b] or {}).get('entries', [])) for t, d, _, h, u, b in mine
              if d == 's2c' and u == sx.SENSOR]
    for t, kind, name, detail in sensor_events(frames, rows, kinds):
        events.append((t, 's2c', KIND_NAMES.get(kind, f'kind{kind}'), name, detail))
    events.sort(key=lambda e: e[0])
    return [(fmt_t(t - start), f'{mission & 0xFFFF:04x}', d, kind, name, detail)
            for t, d, kind, name, detail in events]


def write_trace(rows, out):
    out.write('\t'.join(COLUMNS) + '\n')
    for r in rows:
        out.write('\t'.join(map(str, r)) + '\n')


def read_trace(path, skip=()):
    """[(t, key)] from a trace TSV: key is the event's name, plus `detail` when it has one. Events
    whose name matches a `skip` glob (`kill`, `incident:*`) are left out."""
    out = []
    with open(path, encoding='utf-8', newline='') as f:
        for row in csv.DictReader((ln for ln in f if not ln.startswith('#')), delimiter='\t'):
            if not any(fnmatch.fnmatchcase(row['name'], g) for g in skip):
                out.append((float(row['t_rel']), event_key(row['name'], row.get('detail') or '')))
    return out


def event_key(name, detail):
    return f'{name} {detail}' if detail else name


# ---- alignment -----------------------------------------------------------------------------------

def lcs_pairs(a, b):
    """Index pairs [(i, j)] of a longest common subsequence of two key lists."""
    n, m = len(a), len(b)
    tab = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            tab[i][j] = tab[i + 1][j + 1] + 1 if a[i] == b[j] else max(tab[i + 1][j], tab[i][j + 1])
    out, i, j = [], 0, 0
    while i < n and j < m:
        if a[i] == b[j]:
            out.append((i, j))
            i, j = i + 1, j + 1
        elif tab[i + 1][j] >= tab[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def classify(gaps, tolerance=TOLERANCE):
    """constant when the gaps agree within `tolerance` seconds (spread <= tolerance), variable if not,
    single with one sample."""
    if len(gaps) < 2:
        return 'single'
    return 'constant' if max(gaps) - min(gaps) <= tolerance + EPS else 'variable'


def align(traces, tolerance=TOLERANCE):
    """Rows [(a, b, [gap per run], class)] for each consecutive pair of the events every trace shares,
    matched by name against the first trace (events in only some runs are left out). `traces` is a
    list of [(t, key)]."""
    ref = traces[0]
    keep = list(range(len(ref)))
    index = [{i: i for i in range(len(ref))}]
    for tr in traces[1:]:
        match = dict(lcs_pairs([k for _, k in ref], [k for _, k in tr]))
        keep = [i for i in keep if i in match]
        index.append(match)
    rows = []
    for i, j in zip(keep, keep[1:]):
        gaps = [round(tr[ix[j]][0] - tr[ix[i]][0], 1) for tr, ix in zip(traces, index)]
        rows.append((ref[i][1], ref[j][1], gaps, classify(gaps, tolerance)))
    return rows


def intra(trace, tolerance=TOLERANCE):
    """Rows [(a, b, [gaps], class)] for each (a, b) consecutive pair that repeats within one trace,
    the repeats being the samples."""
    samples = {}
    for (t1, a), (t2, b) in zip(trace, trace[1:]):
        samples.setdefault((a, b), []).append(round(t2 - t1, 1))
    return [(a, b, gaps, classify(gaps, tolerance)) for (a, b), gaps in samples.items() if len(gaps) > 1]


def write_rows(rows, out, label, header):
    out.write(f'# {label}\n')
    out.write('\t'.join(header) + '\n')
    for a, b, gaps, cls in rows:
        out.write('\t'.join([a, b, *(f'{g:.1f}' for g in gaps), cls]) + '\n')


# ---- command line --------------------------------------------------------------------------------

def opener(path):
    return open(path, 'w', encoding='utf-8', newline='') if path else sys.stdout


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('trace', help='pcap -> named event trace (TSV)')
    t.add_argument('capture', type=Path)
    t.add_argument('--bundles', type=Path, required=True, help='folder of <world>.json bundle exports')
    t.add_argument('--world', required=True)
    t.add_argument('--incidents', type=Path, help='name-hash join TSV (default: the repo fixture)')
    t.add_argument('--kinds', help='comma separated sensor row kinds (default 32,5,16,29)')
    t.add_argument('--host', help='mission host id suffix, hex (default: the first host serving the world)')
    t.add_argument('--out', type=Path)
    a = sub.add_parser('align', help='classify gaps between events shared by several traces')
    a.add_argument('traces', type=Path, nargs='+')
    a.add_argument('--tolerance', type=float, default=TOLERANCE)
    a.add_argument('--skip', action='append', default=[], metavar='NAME', help='leave out events whose name matches this glob (repeatable)')
    a.add_argument('--out', type=Path)
    i = sub.add_parser('intra', help='classify repeated identical pairs inside one trace')
    i.add_argument('trace', type=Path)
    i.add_argument('--tolerance', type=float, default=TOLERANCE)
    i.add_argument('--skip', action='append', default=[], metavar='NAME', help='leave out events whose name matches this glob (repeatable)')
    i.add_argument('--out', type=Path)
    args = ap.parse_args(argv)
    if args.cmd == 'trace':
        kinds = tuple(int(k, 0) for k in args.kinds.split(',')) if args.kinds else DEFAULT_KINDS
        rows = build_trace(args.capture.read_bytes(), load_rows(args.bundles, args.world),
                           load_incident_names(args.incidents), kinds,
                           int(args.host, 16) if args.host else None)
        with opener(args.out) as out:
            write_trace(rows, out)
    elif args.cmd == 'align':
        if len(args.traces) < 2:
            ap.error('align needs two or more traces')
        rows = align([read_trace(p, args.skip) for p in args.traces], args.tolerance)
        with opener(args.out) as out:
            write_rows(rows, out, f'cross-run, {len(args.traces)} runs, tolerance {args.tolerance} s',
                       ['a', 'b', *(f'gap_run{n + 1}' for n in range(len(args.traces))), 'class'])
    else:
        rows = intra(read_trace(args.trace, args.skip), args.tolerance)
        with opener(args.out) as out:
            write_rows(rows, out, f'intra-run, repeated identical pairs, tolerance {args.tolerance} s',
                       ['a', 'b', 'gap_sample1', 'gap_sample2...', 'class'])


if __name__ == '__main__':
    main()
