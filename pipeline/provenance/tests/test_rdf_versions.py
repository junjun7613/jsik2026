"""create_rdf_himiko の版・旧値・revises が変更記録から作られることのテスト.

    python3 -m unittest discover -s pipeline/provenance/tests
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import change_log as cl  # noqa: E402
import create_rdf_himiko as rdf  # noqa: E402


def make_record():
    """抽出 → 所在地補完 → 分類 v1.0（senatorial）→ 分類 v1.1（municipal）→ 再抽出。"""
    r = {
        'edcs_id': 'EDCS-1',
        'persons': [{'person_id': 0, 'person_name': 'Sex(tus) Memmius', 'has_career': True,
                     'social_status': 'decurio',
                     'career_path': [{'position': 'adlectus de[curio]', 'order': 1}]}],
        'person_relationships': [
            {'source_person_id': 0, 'target_person_id': None, 'target_community_id': 0,
             'type': 'affiliation', 'property': 'decurion'}],
        'communities': [{'community_id': 0, 'community_name': 'Karthago'}],
    }
    cl.commit(r, None, {'activity_id': 'extract', 'type': 'extract',
                        'timestamp': '2026-04-21T00:00:00Z'})
    cp = r['persons'][0]['career_path'][0]
    with cl.recorded_act(r, {'activity_id': 'loc', 'type': 'enrich_career_location',
                             'timestamp': '2026-04-22T00:00:00Z'}):
        cp['location'] = 'Karthago'
    with cl.recorded_act(r, {'activity_id': 'reextract', 'type': 'reextract_relationships',
                             'timestamp': '2026-05-14T00:00:00Z'}):
        r['person_relationships'] = [
            {'source_person_id': 0, 'target_person_id': None, 'target_community_id': 0,
             'type': 'affiliation', 'property': 'decurion'},
            {'source_person_id': 0, 'target_person_id': 0, 'target_community_id': None,
             'type': 'family', 'property': 'self'}]
    with cl.recorded_act(r, {'activity_id': 'v1.0', 'type': 'classify_position',
                             'timestamp': '2026-10-17T00:00:00Z'}):
        cp['position_tier'] = 'senatorial'
    with cl.recorded_act(r, {'activity_id': 'v1.1', 'type': 'classify_position',
                             'timestamp': '2026-11-22T00:00:00Z'}):
        cp['position_tier'] = 'municipal'
    with cl.recorded_act(r, {'activity_id': 'edit', 'type': 'manual_edit',
                             'timestamp': '2026-12-01T00:00:00Z'}):
        r['persons'][0]['social_status'] = 'citizen'
    return r


def blocks(lines):
    """主語 URI → その述語の行。"""
    out, cur = {}, None
    for ln in lines:
        m = re.match(r'^  (<[^>]+>)$', ln)
        if m:
            cur = m.group(1)
            out[cur] = []
        elif cur and ln.startswith('    '):
            out[cur].append(ln.strip())
    return out


class VersionTest(unittest.TestCase):
    def setUp(self):
        rdf._STMT_PATHS.clear()
        self.r = make_record()
        self.h = rdf.RecordHistory(self.r)

    def test_career_versions_follow_changes(self):
        lines, latest = rdf._build_career_statements(self.r, self.h)
        b = blocks(lines)
        uri = lambda v: f'<{rdf.MK_NS}EDCS-1/career/0_v{v}>'
        self.assertEqual(latest, [uri(3)])
        self.assertNotIn(uri(4), b)
        tier = lambda v: [x for x in b[uri(v)] if 'positionTier' in x]
        self.assertEqual(tier(0), [])
        self.assertEqual(tier(1), [])
        self.assertIn('tier_senatorial', tier(2)[0])
        self.assertIn('tier_municipal', tier(3)[0])
        self.assertFalse(any('location' in x for x in b[uri(0)]))
        gen = lambda v: next(x for x in b[uri(v)] if x.startswith('prov:wasGeneratedBy'))
        for v, act in enumerate(['extract', 'loc', 'v1.0', 'v1.1']):
            self.assertIn(f'activity/{act}>', gen(v))
        self.assertIn(f'prov:wasRevisionOf {uri(2)}', b[uri(3)][-1])

    def test_relationships_matched_by_identity(self):
        lines, latest = rdf._build_relationship_statements(self.r, self.h)
        b = blocks(lines)
        # 抽出時からある関係は再抽出で中身が変わらないので版は 1 つ（抽出）
        r0 = f'<{rdf.MK_NS}EDCS-1/relationship/0_v0>'
        self.assertIn('activity/extract>', ' '.join(b[r0]))
        self.assertNotIn(f'<{rdf.MK_NS}EDCS-1/relationship/0_v1>', b)
        # 再抽出で初めて現れた関係は再抽出が作り手
        r1 = f'<{rdf.MK_NS}EDCS-1/relationship/1_v0>'
        self.assertIn('activity/reextract>', ' '.join(b[r1]))

    def test_community_dedicator(self):
        """共同体が奉献者の関係は source が共同体になり、番号は人物が主体の関係の後に付く。"""
        ded = {'source_person_id': None, 'target_community_id': 0, 'type': 'dedication', 'property': 'dedicator'}
        rec = {'edcs_id': 'EDCS-1', 'person_relationships': [
            {**ded, 'target_person_id': 0},
            {'source_person_id': 0, 'target_person_id': 1, 'type': 'family'},
            {**ded, 'target_person_id': None},
            {**ded, 'target_person_id': 0, 'property': 'dedicatee'}]}
        lines, latest = rdf._build_relationship_statements(rec, rdf.RecordHistory(rec))
        b = blocks(lines)
        person, community = rdf._eref_person('EDCS-1', 0), rdf._eref_community('EDCS-1', 0)
        self.assertEqual(len(latest), 3)
        text = {u: ' '.join(str(x) for x in b[u]) if not isinstance(b[u], str) else b[u] for u in latest}
        self.assertIn(f'epig:source {person}', text[latest[0]])
        self.assertIn(f'epig:source {community}', text[latest[1]])
        self.assertIn(f'epig:target {person}', text[latest[1]])
        self.assertNotIn('epig:target', text[latest[2]])

    def test_history_graph_for_reference_attribute(self):
        lines = rdf.build_history_graph(self.r, self.h)
        b = blocks(lines)
        st = f'<{rdf.ENTITYREF_NS}EDCS-1/person/0/social_status/0>'
        body = ' '.join(b[st])
        self.assertIn('epig:socialStatus "decurio"', body)
        self.assertIn('prov:wasGeneratedBy <https://epigratlas.com/activity/extract>', body)
        self.assertIn('prov:generatedAtTime "2026-04-21T00:00:00Z"^^<http://www.w3.org/2001/XMLSchema#dateTime>', body)
        self.assertIn('prov:wasInvalidatedBy <https://epigratlas.com/activity/edit>', body)
        # 経歴の分類は版で表すので履歴グラフには出さない
        self.assertNotIn('position_tier', ' '.join(lines))

    def test_reference_generation_and_influence(self):
        b = blocks(rdf._build_entity_refs(self.r, self.h))
        act = lambda a: f'<https://epigratlas.com/activity/{a}>'
        person = b[f'<{rdf.ENTITYREF_NS}EDCS-1/person/0>']
        # 作成は抽出の一つだけ（PROV の生成の一意性）
        self.assertEqual([x for x in person if x.startswith('prov:wasGeneratedBy')],
                         [f'prov:wasGeneratedBy {act("extract")} ;'])
        influenced = [x for x in person if x.startswith('prov:wasInfluencedBy')]
        # 身分を変えた edit は数え、経歴（Statement の版で表す）だけを変えた行為は数えない
        self.assertEqual(len(influenced), 1)
        self.assertIn(act('edit'), influenced[0])
        community = ' '.join(b[f'<{rdf.ENTITYREF_NS}EDCS-1/community/0>'])
        self.assertIn(f'prov:wasGeneratedBy {act("extract")}', community)
        self.assertNotIn('prov:wasInfluencedBy', community)
        self.assertNotIn('hmkia:generatedBy', ' '.join(sum(b.values(), [])))

    def test_provenance_graph_uses_prov_vocabulary(self):
        acts = {'extract': {'activity_id': 'extract', 'type': 'extract', 'creation': True,
                            'model_id': 'claude-x', 'timestamp': '2026-04-21T00:00:00Z'},
                'scrape': {'activity_id': 'scrape', 'type': 'fix', 'date': '2026-01-15'}}
        text = '\n'.join(rdf.build_provenance_graph(
            acts, [{'uri': 'http://example.org/r', 'name': 'R'}]))
        self.assertIn('prov:startedAtTime "2026-04-21T00:00:00Z"^^<http://www.w3.org/2001/XMLSchema#dateTime>', text)
        self.assertIn('prov:startedAtTime "2026-01-15T00:00:00Z"^^<http://www.w3.org/2001/XMLSchema#dateTime>', text)
        self.assertIn('a prov:SoftwareAgent ;', text)
        self.assertIn('a prov:Person ;', text)
        for old in ('hmkia:hasDate', 'prov:generatedAtTime', 'hmkia:agentName', 'hmkia:SoftwareAgent',
                    'hmkia:HumanAgent', 'hmkia:associatedWith', 'hasType'):
            self.assertNotIn(old, text)
        self.assertIn('epig:activityType "extract" ;', text)

    def test_revises_points_to_replaced_producer(self):
        rev = rdf.compute_revises([self.r])
        self.assertEqual(rev['v1.1'], {'v1.0'})
        self.assertEqual(rev['v1.0'], {'extract'})        # 足しただけ → 作成
        self.assertEqual(rev['reextract'], {'extract'})   # 置き換えた関係の作り手
        self.assertEqual(rev['edit'], {'extract'})


class SurfaceFormTest(unittest.TestCase):
    """碑文上の表記は hmki:surfaceForm、読みやすい形は rdfs:label（epig:personName は廃止）。"""

    def person(self, **names):
        out = blocks(rdf._build_entity_refs(
            {'edcs_id': 'EDCS-1', 'persons': [{'person_id': 0, **names}]}))
        return out[f'<{rdf.ENTITYREF_NS}EDCS-1/person/0>']

    def values(self, body, predicate):
        return [ln for ln in body if ln.startswith(predicate + ' ')]

    def test_surface_form_is_the_spelling_on_the_stone(self):
        body = self.person(person_name='Iulia L(uci) f(ilia) Sev[era]',
                           person_name_readable='Iulia Severa, daughter of Lucius')
        self.assertEqual(self.values(body, 'hmki:surfaceForm'),
                         ['hmki:surfaceForm "Iulia L(uci) f(ilia) Sev[era]" ;'])
        self.assertIn('rdfs:label "Iulia Severa, daughter of Lucius"', ' '.join(body))
        self.assertNotIn('epig:personName', ' '.join(body))

    def test_no_label_when_the_readable_form_adds_nothing(self):
        for readable in ('Memmius', '', None):
            body = self.person(person_name='Memmius', person_name_readable=readable)
            self.assertEqual(self.values(body, 'rdfs:label'), [])

    def test_readable_form_stands_in_for_an_empty_name(self):
        body = ' '.join(self.person(person_name='', person_name_readable='Memmius'))
        self.assertIn('hmki:surfaceForm "Memmius"', body)
        self.assertNotIn('rdfs:label', body)

    def test_history_uses_the_same_predicates(self):
        self.assertEqual(rdf.HISTORY_FIELD_PREDICATE['persons[].person_name'], 'hmki:surfaceForm')
        self.assertEqual(rdf.HISTORY_FIELD_PREDICATE['persons[].person_name_readable'], 'rdfs:label')


class InscriptionTextTest(unittest.TestCase):
    def test_inscription_does_not_carry_the_text(self):
        """本文はテキストの版（hmkp:textContent、atag）が持つ（epig:inscriptionText は廃止）。"""
        text = '\n'.join(rdf.build_source_graph(
            {'edcs_id': 'EDCS-1', 'original_data': {'inscription': 'D(is) M(anibus)', 'place': 'Thugga'}},
            '2026-01-15', [], [], [], []))
        self.assertIn('epig:edcsId "EDCS-1"', text)
        self.assertIn('epig:findspot', text)
        self.assertNotIn('inscriptionText', text)
        self.assertNotIn('D(is) M(anibus)', text)


if __name__ == '__main__':
    unittest.main()
