# SPDX-License-Identifier: GPL-2.0-or-later
"""Routes for the walker from play traces: route files, a corpus harvested from tester reports, and
the fastest in-world stretch through an area. Standard library only."""
import hashlib
import json
import math
import os
import re
import tempfile
import zipfile
from typing import Dict, List, Optional

from . import analysis
from .reader import TraceError, iter_records

MEMBER_NAME = 'playtrace.txt'
# One extracted trace. The emulator's own cap is D1_PLAYTRACE_MAX_MB, default 200 (PLAYTRACE.md).
MEMBER_CAP = 256 * 1024 * 1024
TOTAL_MB_DEFAULT = 4096   # per harvest run, all new members together
REPORT_ID = re.compile(r'^[A-Za-z]+-[A-Za-z0-9_-]+$')   # R-XXXXXXXX
HASH_LEN = 12


# ---- route ------------------------------------------------------------------------------------

def split_routes(points: List[dict]) -> List[List[dict]]:
    """Group waypoints() output by its route number, in order."""
    out: Dict[int, List[dict]] = {}
    for p in points:
        out.setdefault(p['route'], []).append(p)
    return [out[k] for k in sorted(out)]


def route_stats(route: List[dict]) -> dict:
    length = sum(math.dist((a['x'], a['y'], a['z']), (b['x'], b['y'], b['z']))
                 for a, b in zip(route, route[1:]))
    return {'points': len(route),
            'start': [route[0]['x'], route[0]['y'], route[0]['z']],
            'end': [route[-1]['x'], route[-1]['y'], route[-1]['z']],
            'length_m': round(length, 1),
            'duration_s': round((route[-1]['t_ms'] - route[0]['t_ms']) / 1000.0, 1),
            't_from_ms': route[0]['t_ms'], 't_to_ms': route[-1]['t_ms']}


def walker_points(route: List[dict]) -> List[List[float]]:
    """The walker's route format: a list of [x, y, z]."""
    return [[p['x'], p['y'], p['z']] for p in route]


def write_routes(trace, out: str, min_dist: float, segment: Optional[str] = None,
                 which: Optional[int] = None, t_from: Optional[int] = None,
                 t_to: Optional[int] = None) -> List[dict]:
    """Write route file(s) and return one stats dict (with the file name) per file."""
    routes = split_routes(list(analysis.waypoints(trace, min_dist, segment, t_from, t_to, keep_last=True)))
    if not routes:
        raise ValueError('no readable positions in the selection')
    if which is not None:
        if not 0 <= which < len(routes):
            raise ValueError('--route %d out of range (%d sub-routes)' % (which, len(routes)))
        chosen = [(out, routes[which])]
    elif len(routes) == 1:
        chosen = [(out, routes[0])]
    else:
        stem, ext = os.path.splitext(out)
        chosen = [('%s-%d%s' % (stem, i, ext or '.json'), r) for i, r in enumerate(routes)]
    if which is None:    # drop <stem>-N files left by an earlier run with more sub-routes
        stem, ext = os.path.splitext(out)
        keep = {os.path.abspath(n) for n, _ in chosen}
        pat = re.compile(r'^%s-\d+%s$' % (re.escape(os.path.basename(stem)), re.escape(ext or '.json')))
        d = os.path.dirname(stem) or '.'
        if os.path.isdir(d):
            for fn in os.listdir(d):
                full = os.path.abspath(os.path.join(d, fn))
                if pat.match(fn) and full not in keep and os.path.isfile(full):
                    os.unlink(full)
    res = []
    for name, r in chosen:
        d = os.path.dirname(name)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(name, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(walker_points(r), f)
            f.write('\n')
        st = route_stats(r)
        st['file'] = name
        res.append(st)
    return res


# ---- harvest ----------------------------------------------------------------------------------

def _safe_member(info: zipfile.ZipInfo) -> bool:
    """Only a plain file called playtrace.txt; the member path is never used to write anywhere."""
    n = info.filename.replace('\\', '/')
    if info.is_dir() or n.startswith('/') or re.match(r'^[A-Za-z]:', n) or '..' in n.split('/'):
        return False
    if n.split('/')[-1] != MEMBER_NAME:
        return False
    return not ((info.external_attr >> 16) & 0o170000 == 0o120000)   # not a symlink


def extract_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, corpus: str, budget: int = MEMBER_CAP):
    """Stream one member into corpus/<sha256[:12]>.txt. Returns (id, bytes read, new file?).
    Raises OSError over the cap (the header size can lie); any zip error propagates to the caller."""
    cap = min(MEMBER_CAP, budget)
    if info.file_size > cap:
        raise OSError('member over the size cap or run budget')
    h = hashlib.sha256()
    n = 0
    fd, tmp = tempfile.mkstemp(dir=corpus, prefix='.part-')
    try:
        with os.fdopen(fd, 'wb') as out, zf.open(info) as src:
            while True:
                b = src.read(1 << 20)
                if not b:
                    break
                n += len(b)
                if n > cap:
                    raise OSError('member over the size cap or run budget')
                h.update(b)
                out.write(b)
        tid = h.hexdigest()[:HASH_LEN]
        dest = os.path.join(corpus, tid + '.txt')
        fresh = not os.path.exists(dest)
        if fresh:
            os.replace(tmp, dest)
        return tid, n, fresh
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def index_entry(path: str) -> dict:
    s = analysis.summarize(path)
    h = s['header']
    return {'build': h.get('build'), 'emulator': h.get('emulator'), 'start_utc': h.get('start_utc'),
            'duration_s': s['duration_s'], 'ended': s['ended'], 'crash': s['crash'],
            'in_world': [{'index': g['index'], 'start_s': round(g['start_ms'] / 1000.0, 3),
                          'time_s': g['time_s'], 'distance_m': g['distance_m']}
                         for g in s['segments'] if g['name'] == analysis.PLAY_STATE],
            'input': s['input']}


def harvest(reports_dir: str, corpus: str, max_total_mb: int = TOTAL_MB_DEFAULT) -> dict:
    """Extract every playtrace.txt from R-*/files/*.zip into the corpus and rewrite index.json.
    A bad zip or member is recorded in `skipped` and never stops the run."""
    os.makedirs(corpus, exist_ok=True)
    idx_path = os.path.join(corpus, 'index.json')
    old = {}
    stats = {'zips': 0, 'members': 0, 'new': 0, 'skipped': []}
    if os.path.isfile(idx_path):
        try:
            with open(idx_path, encoding='utf-8') as f:
                old = json.load(f)['traces']
            if not isinstance(old, dict):
                raise ValueError('traces is not an object')
        except (OSError, ValueError, KeyError, TypeError) as e:
            os.replace(idx_path, idx_path + '.bad')
            old = {}
            stats['skipped'].append('index.json unreadable (%s); moved to index.json.bad, rebuilding' % e)
    reports: Dict[str, set] = {k: set(v.get('reports', [])) for k, v in old.items()
                               if isinstance(v, dict)}
    budget = max_total_mb * 1024 * 1024
    for rid in sorted(os.listdir(reports_dir)):
        fdir = os.path.join(reports_dir, rid, 'files')
        if not REPORT_ID.match(rid) or not os.path.isdir(fdir):
            continue
        for zn in sorted(os.listdir(fdir)):
            if not zn.lower().endswith('.zip'):
                continue
            stats['zips'] += 1
            try:
                zf = zipfile.ZipFile(os.path.join(fdir, zn))
                infos = [i for i in zf.infolist() if _safe_member(i)]
            except Exception as e:     # untrusted input: nothing here may stop the run
                stats['skipped'].append('%s/%s: %s: %s' % (rid, zn, type(e).__name__, e))
                continue
            with zf:
                for info in infos:
                    stats['members'] += 1
                    try:
                        tid, n, fresh = extract_member(zf, info, corpus, budget)
                    except Exception as e:     # RuntimeError (encrypted), zlib.error, EOFError, ...
                        stats['skipped'].append('%s/%s: %s: %s' % (rid, zn, type(e).__name__, e))
                        continue
                    budget -= n if fresh else 0
                    if tid not in reports:
                        stats['new'] += 1
                    reports.setdefault(tid, set()).add(rid)
    traces = {}
    for tid in sorted(reports):
        ent = old.get(tid)
        if not isinstance(ent, dict) or 'error' in ent:
            try:
                ent = index_entry(os.path.join(corpus, tid + '.txt'))
            except Exception as e:
                ent = {'error': str(e)}
        ent = dict(ent)
        ent['reports'] = sorted(reports[tid])
        traces[tid] = ent
    with open(idx_path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'traces': traces}, f, indent=2)
        f.write('\n')
    stats['traces'] = len(traces)
    return stats


# ---- best -------------------------------------------------------------------------------------

def stretches_near(path, point, radius: float) -> List[dict]:
    """In-world stretches (no jump, teleport or state change inside) that pass within radius of
    point. One result per stretch: from the first sample within the radius to the last, with the
    path length between them (the walk outside the radius between two visits counts)."""
    tr = analysis.Tracker()
    out: List[dict] = []
    cur: Optional[dict] = None

    def close():
        nonlocal cur
        if cur and cur['n'] >= 2 and cur['t_to'] > cur['t_from']:
            out.append({'segment': cur['seg'], 't_from_ms': cur['t_from'], 't_to_ms': cur['t_to'],
                        'time_s': round((cur['t_to'] - cur['t_from']) / 1000.0, 3),
                        'length_m': round(cur['len_in'], 1)})
        cur = None

    for rec in iter_records(path):
        m = tr.feed(rec)
        if m is None:
            continue
        in_world = tr.segments[m.seg]['name'] == analysis.PLAY_STATE
        if m.split or m.gap or not in_world or (cur is not None and cur['seg'] != m.seg):
            close()
        if not in_world:
            continue
        s = m.sample
        near = math.dist(point, (s.x, s.y, s.z)) <= radius
        if cur is None:
            if not near:
                continue
            cur = {'seg': m.seg, 'n': 1, 't_from': s.t, 't_to': s.t, 'len': 0.0, 'len_in': 0.0}
            continue
        cur['len'] += m.dist
        if near:
            cur['n'] += 1
            cur['t_to'] = s.t
            cur['len_in'] = cur['len']
    close()
    return out


def best(corpus: str, point, radius: float) -> List[dict]:
    """Rank stretches across the corpus by time inside the area, fastest first."""
    rows = []
    for name in sorted(os.listdir(corpus)):
        if not name.endswith('.txt') or name.startswith('.'):
            continue
        tid = name[:-4]
        try:
            for st in stretches_near(os.path.join(corpus, name), point, radius):
                st['trace'] = tid
                rows.append(st)
        except (TraceError, ValueError, OSError):
            continue
    rows.sort(key=lambda r: (r['time_s'], r['length_m']))
    return rows
