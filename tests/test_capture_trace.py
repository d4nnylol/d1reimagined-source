# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline controls for d1_capture_trace; every trace, name and time below is synthetic."""
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).parents[1] / 'tools' / 'ps4_setup'
spec = importlib.util.spec_from_file_location('d1_capture_trace', TOOLS / 'd1_capture_trace.py')
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)

G = 0x1234


def entry(kind, index, bits, group=G):
    return dict(hash=hex(group), i8=kind, sub=index, body_bits=bits)


def trace(*events):
    return [(t, name) for t, name in events]


class Names(unittest.TestCase):
    def test_row_name_from_bundle_then_fallback(self):
        rows = {(G, 32, 0): 'phase_a.obj'}
        self.assertEqual(C.row_name(rows, G, 32, 0), 'phase_a.obj')
        self.assertEqual(C.row_name(rows, G, 32, 1), 'kind:32/0x00001234/1')
        self.assertEqual(C.row_name(rows, 0xAB, 5, 7), 'kind:5/0x000000ab/7')

    def test_incident_name_from_join_then_fallback(self):
        self.assertEqual(C.incident_name({10: 'activity_join'}, 10), 'activity_join')
        self.assertEqual(C.incident_name({10: 'activity_join'}, 11), 'incident:11')

    def test_incident_join_skips_unnamed_rows(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'join.tsv'
            p.write_text('index_51539\tindex_56578\tname_hash\tname\n0\t0\t0x1\t\n5\t9\t0x2\tfoo\n',
                         encoding='utf-8')
            self.assertEqual(C.load_incident_names(p), {5: 'foo'})

    def test_bundle_rows_keyed_by_group_kind_index(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'w.json').write_text(
                '{"bundles":[{"bundle":%d,"rows":[{"typeId":32,"typeIndex":3,"name":"n"}]}]}' % G,
                encoding='utf-8')
            self.assertEqual(C.load_rows(d, 'w'), {(G, 32, 3): 'n'})
            self.assertEqual(C.load_rows(d, 'w.json'), {(G, 32, 3): 'n'})

    def test_objective_classes(self):
        self.assertEqual(C.objective_class(21, None), 'announce')
        self.assertEqual(C.objective_class(85, 21), 'complete')
        self.assertEqual(C.objective_class(3160, 85), 'idle')
        self.assertEqual(C.objective_class(2000, 21), 'active')
        self.assertEqual(C.objective_class(2000, 3160), 'active')
        self.assertEqual(C.objective_class(2100, 2000), 'update')


class Sensors(unittest.TestCase):
    def test_objective_states_and_changes_only(self):
        rows = {(G, 32, 0): 'obj'}
        frames = [(1.0, [entry(32, 0, 3160)]),            # idle on first sight: not an event
                  (2.0, [entry(32, 0, 21)]),
                  (3.0, [entry(32, 0, 21)]),              # unchanged
                  (4.0, [entry(32, 0, 2400)]),
                  (5.0, [entry(32, 0, 2300)]),
                  (6.0, [entry(32, 0, 85)])]
        got = C.sensor_events(frames, rows)
        self.assertEqual([(t, n, d) for t, _, n, d in got],
                         [(2.0, 'obj', 'announce'), (4.0, 'obj', 'active'),
                          (5.0, 'obj', 'update'), (6.0, 'obj', 'complete')])

    def test_other_kinds_only_after_first_sight_and_by_kind_filter(self):
        frames = [(1.0, [entry(5, 0, 99), entry(1, 0, 10)]), (2.0, [entry(5, 0, 131), entry(1, 0, 11)])]
        got = C.sensor_events(frames, {})
        self.assertEqual(got, [(2.0, 5, 'kind:5/0x00001234/0', 'bits=131')])
        got = C.sensor_events(frames, {}, kinds=(1,))
        self.assertEqual([k for _, k, _, _ in got], [1])


class Incidents(unittest.TestCase):
    def test_kill_reports_collapse(self):
        names = {1: 'any_kill', 2: 'kill', 3: 'flanked_kill', 9: 'interaction'}
        words = {(18, b'a'): {0: 3 | (1 << 32), 8: 2 | (3 << 32)},   # count 3: types 1, 2, 3
                 (18, b'b'): {0: 1 | (9 << 32)},
                 (18, b'c'): None}
        got = C.incident_events([(1.0, 'c2s', b'a'), (2.0, 'c2s', b'b'), (3.0, 'c2s', b'c')], words, names)
        self.assertEqual([(t, n) for t, _, _, n, _ in got], [(1.0, 'kill'), (2.0, 'interaction')])


class Classify(unittest.TestCase):
    def test_tolerance_edge(self):
        self.assertEqual(C.classify([2.1, 2.4], 0.3), 'constant')       # spread exactly the tolerance
        self.assertEqual(C.classify([2.1, 2.5], 0.3), 'variable')
        self.assertEqual(C.classify([2.1, 2.2, 2.4], 0.3), 'constant')
        self.assertEqual(C.classify([2.1, 2.2, 2.5], 0.3), 'variable')
        self.assertEqual(C.classify([5.0], 0.3), 'single')

    def test_known_pair_numbers(self):
        self.assertEqual(C.classify([10.8, 10.8]), 'constant')
        self.assertEqual(C.classify([2.1, 2.2]), 'constant')
        self.assertEqual(C.classify([449.0, 58.7]), 'variable')
        self.assertEqual(C.classify([76.1, 30.5]), 'variable')


class Align(unittest.TestCase):
    def test_constant_and_variable(self):
        r1 = trace((0.0, 'join'), (10.8, 'announce'), (20.0, 'active'), (469.0, 'combat'), (471.0, 'done'))
        r2 = trace((0.0, 'join'), (10.8, 'announce'), (20.0, 'active'), (78.7, 'combat'), (80.7, 'done'))
        rows = C.align([r1, r2])
        self.assertEqual([(a, b, c) for a, b, _, c in rows],
                         [('join', 'announce', 'constant'), ('announce', 'active', 'constant'),
                          ('active', 'combat', 'variable'), ('combat', 'done', 'constant')])
        self.assertEqual(rows[2][2], [449.0, 58.7])

    def test_inserted_extra_event_is_left_out_not_mispaired(self):
        r1 = trace((0.0, 'a'), (5.0, 'b'), (10.0, 'c'))
        r2 = trace((0.0, 'a'), (2.0, 'extra'), (5.0, 'b'), (10.0, 'c'))
        rows = C.align([r1, r2])
        self.assertEqual([(a, b, g) for a, b, g, _ in rows], [('a', 'b', [5.0, 5.0]), ('b', 'c', [5.0, 5.0])])

    def test_extra_event_in_reference_run(self):
        r1 = trace((0.0, 'a'), (1.0, 'extra'), (5.0, 'b'))
        r2 = trace((0.0, 'a'), (5.0, 'b'))
        self.assertEqual([(a, b, g) for a, b, g, _ in C.align([r1, r2])], [('a', 'b', [5.0, 5.0])])

    def test_three_runs_and_events_missing_from_one(self):
        r1 = trace((0.0, 'a'), (3.0, 'b'), (9.0, 'c'))
        r2 = trace((0.0, 'a'), (3.1, 'b'), (9.5, 'c'))
        r3 = trace((0.0, 'a'), (9.0, 'c'))
        rows = C.align([r1, r2, r3])
        self.assertEqual([(a, b, g, c) for a, b, g, c in rows], [('a', 'c', [9.0, 9.5, 9.0], 'variable')])

    def test_repeated_names_match_in_order(self):
        r1 = trace((0.0, 'x'), (2.0, 'x'), (9.0, 'y'))
        r2 = trace((0.0, 'x'), (2.0, 'x'), (9.2, 'y'))
        rows = C.align([r1, r2])
        self.assertEqual([(a, b, g) for a, b, g, _ in rows], [('x', 'x', [2.0, 2.0]), ('x', 'y', [7.0, 7.2])])

    def test_lcs_pairs(self):
        self.assertEqual(C.lcs_pairs(list('abc'), list('axbc')), [(0, 0), (1, 2), (2, 3)])
        self.assertEqual(C.lcs_pairs(list('ab'), list('cd')), [])


class Intra(unittest.TestCase):
    def test_repeated_pairs_are_samples(self):
        t = trace((0.0, 'wave'), (4.0, 'clear'), (10.0, 'wave'), (14.0, 'clear'), (30.0, 'wave'),
                  (34.5, 'clear'), (40.0, 'end'))
        rows = {(a, b): (g, c) for a, b, g, c in C.intra(t)}
        self.assertEqual(rows[('wave', 'clear')], ([4.0, 4.0, 4.5], 'variable'))
        self.assertEqual(rows[('clear', 'wave')], ([6.0, 16.0], 'variable'))
        self.assertNotIn(('clear', 'end'), rows)                         # a pair seen once is no sample set

    def test_constant_repeats(self):
        t = trace((0.0, 'a'), (2.0, 'b'), (5.0, 'a'), (7.1, 'b'))
        self.assertEqual(C.intra(t)[0][2:], ([2.0, 2.1], 'constant'))


class Files(unittest.TestCase):
    def test_trace_round_trip_and_skip(self):
        rows = [('0.0', 'f04c', 's2c', 'incident', 'activity_join', ''),
                ('1.5', 'f04c', 'c2s', 'incident', 'kill', ''),
                ('2.0', 'f04c', 's2c', 'objective', 'obj', 'announce')]
        out = io.StringIO()
        C.write_trace(rows, out)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 't.tsv'
            p.write_text(out.getvalue(), encoding='utf-8')
            self.assertEqual(C.read_trace(p), [(0.0, 'activity_join'), (1.5, 'kill'), (2.0, 'obj announce')])
            self.assertEqual(C.read_trace(p, ['kill']), [(0.0, 'activity_join'), (2.0, 'obj announce')])
            self.assertEqual(C.read_trace(p, ['a*', 'k*']), [(2.0, 'obj announce')])

    def test_write_rows(self):
        out = io.StringIO()
        C.write_rows([('a', 'b', [1.0, 1.1], 'constant')], out, 'intra-run', ['a', 'b', 'g1', 'g2', 'class'])
        self.assertEqual(out.getvalue(), '# intra-run\na\tb\tg1\tg2\tclass\na\tb\t1.0\t1.1\tconstant\n')

    def test_main_align_and_intra(self):
        with tempfile.TemporaryDirectory() as d:
            head = 't_rel\thost\tdir\tkind\tname\tdetail\n'
            for n, mid in (('1', '5.0'), ('2', '5.1')):
                (Path(d) / f'{n}.tsv').write_text(
                    head + '0.0\th\ts2c\tincident\ta\t\n' + f'{mid}\th\ts2c\tincident\tb\t\n', encoding='utf-8')
            out = Path(d) / 'o.tsv'
            C.main(['align', str(Path(d) / '1.tsv'), str(Path(d) / '2.tsv'), '--out', str(out)])
            self.assertIn('a\tb\t5.0\t5.1\tconstant', out.read_text(encoding='utf-8'))
            C.main(['intra', str(Path(d) / '1.tsv'), '--out', str(out)])
            self.assertTrue(out.read_text(encoding='utf-8').startswith('# intra-run'))


if __name__ == '__main__':
    unittest.main()
