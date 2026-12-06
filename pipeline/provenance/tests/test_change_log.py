"""change_log の単体テスト.  python3 -m unittest discover -s pipeline/provenance/tests"""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import change_log as cl  # noqa: E402


def base_record():
    return {
        'edcs_id': 'EDCS-1',
        'original_data': {'inscription': 'x'},
        'persons': [
            {'person_id': 0, 'person_name': 'A',
             'career_path': [{'position': 'adlectus', 'order': 1}]},
            {'person_id': 1, 'person_name': 'B', 'career_path': []},
        ],
        'person_relationships': [{'source_person_id': 0, 'target_person_id': 1, 'type': 'family'}],
    }


class PathTest(unittest.TestCase):
    def test_roundtrip(self):
        p = 'persons[2].career_path[0].position_tier'
        self.assertEqual(cl.parse_path(p), ['persons', 2, 'career_path', 0, 'position_tier'])
        self.assertEqual(cl.format_path(cl.parse_path(p)), p)

    def test_template_match(self):
        self.assertTrue(cl.matches_template('persons[0].career_path[1].location',
                                            'career_path[].location'))
        self.assertTrue(cl.matches_template('persons[0].benefactions[1].objects[0].object_category',
                                            'benefactions[].objects'))
        self.assertFalse(cl.matches_template('persons[0].divinity', 'persons[].divinity_type'))
        self.assertTrue(cl.matches_template('communities[0].benefactions', 'communities[].benefactions'))

    def test_touches(self):
        self.assertTrue(cl.touches('persons[0].career_path[0].x', 'persons[0].career_path[0]'))
        self.assertTrue(cl.touches('persons[0].career_path', 'persons[0].career_path[0]'))
        self.assertFalse(cl.touches('persons[0].career_path[1].x', 'persons[0].career_path[0]'))
        self.assertFalse(cl.touches('persons[1]', 'persons[10]'))


class RunTimestampTest(unittest.TestCase):
    def test_from_activity_id(self):
        self.assertEqual(cl.run_timestamp('classify_position-v1.1-rulebased-2026-11-22T063618Z'),
                         '2026-11-22T06:36:18Z')
        self.assertIsNone(cl.run_timestamp('extract_career_graph-extract-claude-20260421T181811Z'))


class DiffTest(unittest.TestCase):
    def test_kinds(self):
        b = base_record()
        a = copy.deepcopy(b)
        a['persons'][0]['career_path'][0]['position_tier'] = 'municipal'      # add
        a['persons'][0]['person_name'] = 'A2'                                  # replace
        del a['persons'][1]['career_path']                                     # remove
        a['person_relationships'].append({'source_person_id': 1})              # 長さ変化
        a['original_data']['inscription'] = 'changed'                          # 対象外
        ch = cl.diff(cl.snapshot(b), cl.snapshot(a))
        self.assertEqual(ch['add'], ['persons[0].career_path[0].position_tier'])
        self.assertEqual(ch['replace']['persons[0].person_name'], 'A')
        self.assertEqual(ch['remove'], {'persons[1].career_path': []})
        self.assertIn('person_relationships', ch['replace'])
        self.assertNotIn('original_data', str(ch))

    def test_type_change_is_replace(self):
        ch = cl.diff({'x': 1}, {'x': '1'})
        self.assertEqual(ch['replace'], {'x': 1})


class CommitReconstructTest(unittest.TestCase):
    def run_history(self):
        """抽出 → 補完 → 分類 v1.0 → 分類 v1.1 を記録しながら行う。"""
        r = base_record()
        cl.commit(r, None, {'activity_id': 'extract', 'type': 'extract',
                            'timestamp': '2026-04-21T00:00:00Z'})
        with cl.recorded_act(r, {'activity_id': 'loc', 'type': 'enrich_career_location',
                                 'timestamp': '2026-04-22T00:00:00Z'}):
            r['persons'][0]['career_path'][0]['location'] = 'Karthago'
        with cl.recorded_act(r, {'activity_id': 'v1.0', 'type': 'classify_position',
                                 'timestamp': '2026-10-17T00:00:00Z'}):
            r['persons'][0]['career_path'][0]['position_tier'] = 'senatorial'
        with cl.recorded_act(r, {'activity_id': 'v1.0-again', 'type': 'classify_position',
                                 'timestamp': '2026-10-18T00:00:00Z'}):
            r['persons'][0]['career_path'][0]['position_tier'] = 'senatorial'   # 変化なし
        with cl.recorded_act(r, {'activity_id': 'v1.1', 'type': 'classify_position',
                                 'timestamp': '2026-11-22T00:00:00Z'}):
            r['persons'][0]['career_path'][0]['position_tier'] = 'municipal'
        return r

    def test_no_change_not_recorded(self):
        r = self.run_history()
        ids = [a['activity_id'] for a in r['_provenance']['activities']]
        self.assertEqual(ids, ['extract', 'loc', 'v1.0', 'v1.1'])

    def test_states(self):
        r = self.run_history()
        t = cl.reconstruct(r)
        self.assertIsNone(t.broken_at)
        tier = lambda i: cl.get_at(t.state_after(i), 'persons[0].career_path[0]').get('position_tier')
        loc = lambda i: cl.get_at(t.state_after(i), 'persons[0].career_path[0]').get('location')
        self.assertEqual([tier(i) for i in range(4)], [None, None, 'senatorial', 'municipal'])
        self.assertEqual([loc(i) for i in range(4)], [None, 'Karthago', 'Karthago', 'Karthago'])
        # 最も古い状態は抽出直後のレコードと一致する
        self.assertEqual(t.state_after(0), cl.snapshot(base_record()))

    def test_last_toucher(self):
        t = cl.reconstruct(self.run_history())
        self.assertEqual(t.last_toucher('persons[0].career_path[0].position_tier', 3), 2)
        self.assertEqual(t.last_toucher('persons[0].person_name', 3), 0)   # 作成

    def test_unrecorded_change_detected(self):
        r = self.run_history()
        r['persons'][0]['career_path'][0]['position_tier'] = 'equestrian'  # 記録の外の変更
        t = cl.reconstruct(r)
        self.assertEqual(t.broken_at, 3)
        self.assertFalse(t.known(3))
        self.assertFalse(t.known(0))

    def test_list_length_change_roundtrip(self):
        r = base_record()
        cl.commit(r, None, {'activity_id': 'e', 'timestamp': '1'})
        with cl.recorded_act(r, {'activity_id': 're', 'timestamp': '2'}):
            r['person_relationships'] = [{'source_person_id': 1, 'target_person_id': 0},
                                         {'source_person_id': 0, 'target_community_id': 0}]
        t = cl.reconstruct(r)
        self.assertEqual(t.state_after(0)['person_relationships'],
                         base_record()['person_relationships'])

    def test_grouped(self):
        r = base_record()
        cl.commit(r, None, {'activity_id': 'e', 'timestamp': '1'})
        before = cl.snapshot(r)
        r['persons'][0]['divinity'] = False
        r['persons'][0]['career_path'][0]['location'] = 'X'
        r['persons'][0]['vital_events_reasoning'] = 'none'
        acts = [{'activity_id': 'div', 'timestamp': '2', 'generated_fields': ['persons[].divinity']},
                {'activity_id': 'loc', 'timestamp': '3', 'generated_fields': ['career_path[].location']}]
        added = cl.commit_grouped(r, before, acts, fallback={'activity_id': 'other', 'timestamp': '4'})
        self.assertEqual([a['activity_id'] for a in added], ['div', 'loc', 'other'])
        self.assertEqual(added[2]['changes']['add'], ['persons[0].vital_events_reasoning'])
        with self.assertRaises(ValueError):
            r2 = base_record()
            b2 = cl.snapshot(r2)
            r2['x'] = 1
            cl.commit_grouped(r2, b2, acts)
        t = cl.reconstruct(r)
        self.assertIsNone(t.broken_at)
        self.assertEqual(t.state_after(0), cl.snapshot(base_record()))


if __name__ == '__main__':
    unittest.main()
