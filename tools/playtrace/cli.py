# SPDX-License-Identifier: GPL-2.0-or-later
"""Command line: python -m tools.playtrace summary|waypoints|compare|route|harvest|best ..."""
import argparse
import json
import sys

from . import analysis, routes
from .reader import TraceError


def _dump(obj):
    print(json.dumps(obj, indent=2))


def _fmt_s(v):
    return '%.1fs' % v


def cmd_summary(args) -> int:
    s = analysis.summarize(args.file)
    if args.json:
        _dump(s)
        return 0
    h = s['header']
    print('file       %s' % s['file'])
    print('build      %s   emulator %s   start %s' % (h.get('build', '?'), h.get('emulator', '?'),
                                                    h.get('start_utc', '?')))
    print('duration   %s   samples %d   rate %s Hz (header %s)' % (
        _fmt_s(s['duration_s']), s['samples'], s['effective_rate_hz'], h.get('rate_hz', '?')))
    print('ended      %s' % s['ended'])
    if s['bad_lines']:
        print('bad lines  %d  %s' % (s['bad_lines'], '; '.join(s['bad_examples'])))
    if s['crash']:
        for c in s['crash']:
            print('CRASH      %s' % c)
    if s['t_backwards']:
        print('clock      t went backwards %d time(s), first at line %d' % (s['t_backwards'], s['t_backwards_first_line']))
    print('distance   %.1f m   jumps over %d m: %d   teleports: %d   unreadable samples: %d' % (
        s['distance_m'], analysis.JUMP_M, s['jumps'], s['teleports'], s['unreadable_samples']))
    print('segments')
    print('  %3s  %-30s %9s %9s %10s %6s %5s' % ('#', 'state', 'start', 'time', 'distance', 'jumps', 'tele'))
    for g in s['segments']:
        print('  %3d  %-30s %9s %9s %9.1fm %6d %5d' % (
            g['index'], g['name'][:30], _fmt_s(g['start_ms'] / 1000.0), _fmt_s(g['time_s']),
            g['distance_m'], g['jumps'], g['teleports']))
    hi = s['hitches']
    print('hitches    gap events %d (%d ms), frames over %d ms: %d, longest frame %.1f ms' % (
        hi['gap_events'], hi['gap_ms'], analysis.HITCH_FT_MS, hi['ft_over_%d_ms' % analysis.HITCH_FT_MS],
        hi['ft_max_ms']))
    sh = s['shaders_over_%d_ms' % analysis.SHADER_MS]
    print('shaders    %d over %d ms%s' % (sh['count'], analysis.SHADER_MS,
                                         ''.join('\n  t=%s %s ms %s' % (_fmt_s(x['t_ms'] / 1000.0), x['ms'], x['hash'])
                                                 for x in sh['first'])))
    i = s['input']
    print('input      %s   (pad only %.0f%%, pc only %.0f%%, both %.0f%%, idle %.0f%%)' % (
        i['class'], 100 * i['pad_only'], 100 * i['pc_only'], 100 * i['both'], 100 * i['idle']))
    return 0


def cmd_waypoints(args) -> int:
    pts = list(analysis.waypoints(args.file, args.min_dist, args.segment))
    if args.json:
        _dump(pts)
        return 0
    print('x\ty\tz\tyaw\tt\troute')
    for p in pts:
        yaw = '-' if p['yaw'] is None else '%.4f' % p['yaw']
        print('%.3f\t%.3f\t%.3f\t%s\t%d\t%d' % (p['x'], p['y'], p['z'], yaw, p['t_ms'], p['route']))
    return 0


def cmd_compare(args) -> int:
    c = analysis.compare([analysis.summarize(f) for f in args.files], args.all_segments)
    if args.json:
        _dump(c)
        return 0
    runs = c['runs']
    if not c['segments']:
        print('no segments in common (state sequences differ)')
        return 1
    w = max(len(r) for r in runs)
    print('  '.join(['%-28s' % 'segment'] + ['%-*s' % (max(w, 16), r) for r in runs]))
    for row in c['segments']:
        print('  '.join(['%-28s' % row['segment'][:28]] + [
            '%-*s' % (max(w, 16), '%s %s' % (_fmt_s(row['times_s'][r]), row['labels'][r])) for r in runs]))
    o = c['overall']
    print('  '.join(['%-28s' % 'OVERALL'] + [
        '%-*s' % (max(w, 16), '%s %s #%d' % (_fmt_s(o['times_s'][r]), o['labels'].get(r, '?'), o['rank'][r]))
        for r in runs]))
    print('overall scope: %s' % o['scope'])
    if c['not_common']:
        print('not in every run: ' + ', '.join(c['not_common']))
    return 0


def _point(text):
    try:
        v = [float(x) for x in text.split(',')]
    except ValueError:
        v = []
    if len(v) != 3:
        raise argparse.ArgumentTypeError('expected X,Y,Z')
    return tuple(v)


def cmd_route(args) -> int:
    res = routes.write_routes(args.file, args.out, args.min_dist, args.segment, args.route,
                              args.from_t, args.to_t)
    for r in res:
        print('%s  points %d  start %s  end %s  length %.1f m  duration %.1f s  t %d-%d ms' % (
            r['file'], r['points'], ','.join('%.1f' % v for v in r['start']),
            ','.join('%.1f' % v for v in r['end']), r['length_m'], r['duration_s'],
            r['t_from_ms'], r['t_to_ms']))
    return 0


def cmd_harvest(args) -> int:
    st = routes.harvest(args.reports_dir, args.corpus_dir, args.max_total_mb)
    print('zips %d  playtrace members %d  new traces %d  traces in corpus %d' % (
        st['zips'], st['members'], st['new'], st['traces']))
    for s in st['skipped']:
        print('skipped  %s' % s)
    return 0


def cmd_best(args) -> int:
    rows = routes.best(args.corpus_dir, args.near, args.radius)
    if args.json:
        _dump(rows)
        return 0
    if not rows:
        print('no in-world stretch passes within %g m of that point' % args.radius)
        return 1
    print('%-12s %4s %9s %9s %8s %9s' % ('trace', 'seg', 'from_ms', 'to_ms', 'time', 'length'))
    for r in rows[:args.top]:
        print('%-12s %4d %9d %9d %7.1fs %8.1fm' % (r['trace'], r['segment'], r['t_from_ms'],
                                                  r['t_to_ms'], r['time_s'], r['length_m']))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='playtrace', description='Read d1-playtrace v1 files.')
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('summary', help='validated summary of one trace')
    s.add_argument('file')
    s.add_argument('--json', action='store_true')
    s.set_defaults(fn=cmd_summary)
    w = sub.add_parser('waypoints', help='thinned route points as TSV (x y z yaw t route)')
    w.add_argument('file')
    w.add_argument('--min-dist', type=float, default=2.0, help='metres between kept points')
    w.add_argument('--segment', help='state name or 0-based segment index')
    w.add_argument('--json', action='store_true')
    w.set_defaults(fn=cmd_waypoints)
    c = sub.add_parser('compare', help='label runs best/slow/fast/mixed per common segment')
    c.add_argument('files', nargs='+')
    c.add_argument('--all-segments', action='store_true',
                   help='overall over every common segment, not only activity:in_world')
    c.add_argument('--json', action='store_true')
    c.set_defaults(fn=cmd_compare)
    r = sub.add_parser('route', help='write a walker route file ([[x, y, z], ...]) from a trace')
    r.add_argument('file')
    r.add_argument('--out', required=True, help='output .json; several sub-routes become <stem>-<n>.json')
    r.add_argument('--segment', help='state name or 0-based segment index')
    r.add_argument('--route', type=int, help='write only this sub-route (0-based)')
    r.add_argument('--from-t', type=int, help='first sample time to keep (ms)')
    r.add_argument('--to-t', type=int, help='last sample time to keep (ms)')
    r.add_argument('--min-dist', type=float, default=2.0, help='metres between kept points')
    r.set_defaults(fn=cmd_route)
    h = sub.add_parser('harvest', help='collect playtrace.txt from tester report zips into a corpus')
    h.add_argument('reports_dir')
    h.add_argument('corpus_dir')
    h.add_argument('--max-total-mb', type=int, default=routes.TOTAL_MB_DEFAULT,
                   help='stop extracting after this many MB of new traces (default %d)' % routes.TOTAL_MB_DEFAULT)
    h.set_defaults(fn=cmd_harvest)
    b = sub.add_parser('best', help='fastest in-world stretches through an area, across a corpus')
    b.add_argument('corpus_dir')
    b.add_argument('--near', required=True, type=_point, help='X,Y,Z')
    b.add_argument('--radius', type=float, default=30.0, help='metres (default 30)')
    b.add_argument('--top', type=int, default=10, help='rows to print (default 10)')
    b.add_argument('--json', action='store_true')
    b.set_defaults(fn=cmd_best)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (TraceError, ValueError, OSError) as e:
        print('playtrace: %s' % e, file=sys.stderr)
        return 2
