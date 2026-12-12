# SPDX-License-Identifier: GPL-2.0-or-later
"""route, harvest and best on synthetic traces built here (no real trace is ever in the repository)."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from tests.test_playtrace import HEADER, S, walk   # noqa: E402
from tools.playtrace import cli, routes             # noqa: E402


def trace(parts):
    """parts: list of (state, [sample lines]); ends with a clean stop."""
    lines, t = list(HEADER), 0
    for name, body in parts:
        lines.append('E %d state %s' % (t, name))
        lines += body
        t += 100 * len(body)
    lines.append('E %d stop clean' % t)
    return '\n'.join(lines) + '\n'


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = cli.main(list(argv))
    return rc, out.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def trace_file(self, text, name='t.txt'):
        p = self.dir / name
        p.write_text(text, encoding='utf-8', newline='\n')
        return p


class RouteTests(Base):
    def test_single_route_is_list_of_xyz(self):
        p = self.trace_file(trace([('activity:in_world', walk(0, 10000, speed=2.0))]))
        out = self.dir / 'r.json'
        rc, text = run('route', str(p), '--out', str(out), '--min-dist', '2.0')
        self.assertEqual(rc, 0)
        pts = json.loads(out.read_text())
        self.assertGreater(len(pts), 5)
        self.assertTrue(all(len(q) == 3 and all(isinstance(v, float) for v in q) for q in pts))
        self.assertIn('length', text)

    def test_splits_at_jump_into_files(self):
        body = walk(0, 3000, speed=2.0) + [S(3000 + i * 100, (500.0 + i * 0.2, 0.0, 5.0)) for i in range(30)]
        p = self.trace_file(trace([('activity:in_world', body)]))
        out = self.dir / 'r.json'
        rc, text = run('route', str(p), '--out', str(out))
        self.assertEqual(rc, 0)
        self.assertTrue((self.dir / 'r-0.json').exists() and (self.dir / 'r-1.json').exists())
        self.assertFalse(out.exists())
        self.assertEqual(len(text.strip().splitlines()), 2)
        rc, _ = run('route', str(p), '--out', str(self.dir / 'one.json'), '--route', '1')
        self.assertEqual(rc, 0)
        self.assertGreater(json.loads((self.dir / 'one.json').read_text())[0][0], 400)
        self.assertEqual(run('route', str(p), '--out', str(self.dir / 'x.json'), '--route', '9')[0], 2)

    def test_last_point_kept_and_stale_files_removed(self):
        p = self.trace_file(trace([('activity:in_world', walk(0, 10000, speed=1.0))]))   # 0..9.9 m
        out = self.dir / 'r.json'
        (self.dir / 'r-3.json').write_text('[]')
        (self.dir / 'other-3.json').write_text('[]')
        run('route', str(p), '--out', str(out), '--min-dist', '4')
        pts = json.loads(out.read_text())
        self.assertAlmostEqual(pts[-1][0], 9.9, delta=0.01)
        self.assertFalse((self.dir / 'r-3.json').exists())
        self.assertTrue((self.dir / 'other-3.json').exists())

    def test_segment_and_time_window(self):
        p = self.trace_file(trace([('menu', walk(0, 2000)), ('activity:in_world', walk(2000, 12000, speed=2.0))]))
        out = self.dir / 'r.json'
        rc, _ = run('route', str(p), '--out', str(out), '--segment', 'activity:in_world',
                    '--from-t', '4000', '--to-t', '6000', '--min-dist', '0.5')
        self.assertEqual(rc, 0)
        pts = json.loads(out.read_text())
        xs = [q[0] for q in pts]
        self.assertGreaterEqual(min(xs), 4.0 - 0.1)     # x = 2 m/s from t=2000
        self.assertLessEqual(max(xs), 8.0 + 0.1)
        self.assertEqual(run('route', str(p), '--out', str(out), '--segment', 'nope')[0], 2)


def make_report(root, rid, zipname, members):
    d = Path(root) / rid / 'files'
    d.mkdir(parents=True)
    with zipfile.ZipFile(d / zipname, 'w') as z:
        for name, data in members.items():
            z.writestr(name, data)


class HarvestTests(Base):
    def test_harvest_dedup_index_and_only_playtrace(self):
        text = trace([('activity:in_world', walk(0, 5000, speed=1.0))])
        other = trace([('menu', walk(0, 1000)), ('activity:in_world', walk(0, 4000))])
        reports = self.dir / 'reports'
        make_report(reports, 'X-REP-A', 'a.zip', {'run/boot/playtrace.txt': text, 'run/boot/secret.log': 'x'})
        make_report(reports, 'X-REP-B', 'b.zip', {'run-sibling/play-1/playtrace.txt': text,
                                               '../../evil/playtrace.txt': 'evil',
                                               'run/other.txt': 'y'})
        make_report(reports, 'X-REP-C', 'c.zip', {'playtrace.txt': other})
        corpus = self.dir / 'corpus'
        rc, out = run('harvest', str(reports), str(corpus))
        self.assertEqual(rc, 0)
        tid = hashlib.sha256(text.encode()).hexdigest()[:12]
        build = next(l for l in HEADER if l.startswith('# build ')).split(' ', 2)[2]
        files = sorted(p.name for p in corpus.iterdir())
        self.assertIn(tid + '.txt', files)
        self.assertEqual(len(files), 3)   # two traces + index.json
        self.assertFalse((self.dir / 'evil').exists())
        idx = json.loads((corpus / 'index.json').read_text())['traces']
        self.assertEqual(idx[tid]['reports'], ['X-REP-A', 'X-REP-B'])
        self.assertEqual(idx[tid]['build'], build)
        self.assertEqual(idx[tid]['ended'], 'stop clean')
        self.assertEqual(idx[tid]['in_world'][0]['index'], 0)
        self.assertAlmostEqual(idx[tid]['in_world'][0]['distance_m'], 4.9, delta=0.2)
        self.assertIn('class', idx[tid]['input'])
        # a second run changes nothing
        run('harvest', str(reports), str(corpus))
        self.assertEqual(json.loads((corpus / 'index.json').read_text())['traces'], idx)

    def test_member_cap_and_bad_zip(self):
        reports = self.dir / 'reports'
        make_report(reports, 'X-REP-A', 'a.zip', {'playtrace.txt': 'x' * 100})
        d = reports / 'X-REP-B' / 'files'
        d.mkdir(parents=True)
        (d / 'bad.zip').write_bytes(b'not a zip')
        old = routes.MEMBER_CAP
        routes.MEMBER_CAP = 10
        try:
            st = routes.harvest(str(reports), str(self.dir / 'corpus'))
        finally:
            routes.MEMBER_CAP = old
        self.assertEqual(st['new'], 0)
        self.assertEqual(len(st['skipped']), 2)
        self.assertEqual([p.name for p in (self.dir / 'corpus').iterdir()], ['index.json'])

    def test_bad_members_never_stop_the_run(self):
        good = trace([('activity:in_world', walk(0, 3000))])
        reports = self.dir / 'reports'
        make_report(reports, 'X-REP-A', 'enc.zip', {'playtrace.txt': good})
        zp = reports / 'X-REP-A' / 'files' / 'enc.zip'
        raw = bytearray(zp.read_bytes())
        i = raw.index(b'PK\x01\x02')
        raw[i + 8] |= 1                      # encrypted flag in the central directory
        zp.write_bytes(bytes(raw))
        noise = bytes((i * 37 + (i >> 3)) % 251 for i in range(20000))
        d = reports / 'X-REP-B' / 'files'
        d.mkdir(parents=True)
        with zipfile.ZipFile(d / 'bad.zip', 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('playtrace.txt', noise)
        raw = bytearray((d / 'bad.zip').read_bytes())
        for k in range(60, 160):             # inside the deflate stream
            raw[k] ^= 0xA5
        (d / 'bad.zip').write_bytes(bytes(raw))
        make_report(reports, 'X-REP-C', 'ok.zip', {'playtrace.txt': good})
        st = routes.harvest(str(reports), str(self.dir / 'corpus'))
        self.assertEqual(st['new'], 1)
        self.assertEqual(len(st['skipped']), 2)
        self.assertEqual([p.name for p in (self.dir / 'corpus').iterdir() if p.name.startswith('.part')], [])

    def test_corrupt_index_moved_aside_and_budget(self):
        text = trace([('activity:in_world', walk(0, 3000))])
        reports = self.dir / 'reports'
        make_report(reports, 'X-REP-A', 'a.zip', {'playtrace.txt': text})
        corpus = self.dir / 'corpus'
        corpus.mkdir()
        (corpus / 'index.json').write_text('{not json', encoding='utf-8')
        st = routes.harvest(str(reports), str(corpus))
        self.assertEqual(st['new'], 1)
        self.assertTrue((corpus / 'index.json.bad').exists())
        self.assertIn('traces', json.loads((corpus / 'index.json').read_text()))
        other = self.dir / 'reports2'
        make_report(other, 'X-REP-A', 'a.zip', {'playtrace.txt': text})
        st = routes.harvest(str(other), str(self.dir / 'corpus2'), max_total_mb=0)
        self.assertEqual(st['new'], 0)
        self.assertEqual(len(st['skipped']), 1)


class BestTests(Base):
    def corpus(self):
        c = self.dir / 'corpus'
        c.mkdir()
        slow = trace([('activity:in_world', walk(0, 20000, speed=1.0))])
        fast = trace([('activity:in_world', walk(0, 20000, speed=2.0))])
        # fast but a teleport away from the area: never passes
        far = trace([('activity:in_world', [S(t, (900.0 + t / 1000.0, 0.0, 5.0)) for t in range(0, 5000, 100)])])
        for n, tx in (('slow', slow), ('fast', fast), ('far', far)):
            (c / (n + '.txt')).write_text(tx, encoding='utf-8', newline='\n')
        return c

    def test_ranks_fastest_first(self):
        c = self.corpus()
        rows = routes.best(str(c), (10.0, 0.0, 5.0), 5.0)
        self.assertEqual([r['trace'] for r in rows], ['fast', 'slow'])
        self.assertAlmostEqual(rows[0]['time_s'], 5.0, delta=0.2)    # 10 m at 2 m/s
        self.assertAlmostEqual(rows[1]['time_s'], 10.0, delta=0.2)
        self.assertAlmostEqual(rows[0]['length_m'], 10.0, delta=0.5)
        rc, out = run('best', str(c), '--near', '10,0,5', '--radius', '5')
        self.assertEqual(rc, 0)
        self.assertIn('fast', out.splitlines()[1])
        self.assertEqual(run('best', str(c), '--near', '-500,0,5')[0], 1)

    def test_window_feeds_route(self):
        c = self.corpus()
        r = routes.best(str(c), (10.0, 0.0, 5.0), 5.0)[0]
        out = self.dir / 'cut.json'
        rc, _ = run('route', str(c / (r['trace'] + '.txt')), '--out', str(out), '--from-t', str(r['t_from_ms']),
                    '--to-t', str(r['t_to_ms']), '--min-dist', '1')
        self.assertEqual(rc, 0)
        xs = [q[0] for q in json.loads(out.read_text())]
        self.assertGreaterEqual(min(xs), 5.0 - 0.1)
        self.assertLessEqual(max(xs), 15.0 + 0.1)

    def test_not_in_world_ignored(self):
        c = self.dir / 'corpus'
        c.mkdir()
        (c / 'menu.txt').write_text(trace([('menu', walk(0, 20000, speed=2.0))]), encoding='utf-8', newline='\n')
        self.assertEqual(routes.best(str(c), (10.0, 0.0, 5.0), 5.0), [])

    def test_gap_closes_stretch(self):
        c = self.dir / 'corpus'
        c.mkdir()
        body = [S(0, (1.0, 0.0, 0.0)), S(100, (2.0, 0.0, 0.0)), S(200, None),
                S(60000, (5.0, 0.0, 0.0)), S(60100, (6.0, 0.0, 0.0))]
        (c / 'gap.txt').write_text(trace([('activity:in_world', body)]), encoding='utf-8', newline='\n')
        rows = routes.best(str(c), (3.0, 0.0, 0.0), 10.0)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['time_s'] < 1 for r in rows))

    def test_bad_point(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            run('best', str(self.dir), '--near', '1,2')


if __name__ == '__main__':
    unittest.main()
