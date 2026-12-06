"""link_entity_in_context の読み取りと帰属のテスト.

    python3 -m unittest discover -s pipeline/provenance/tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import link_entity_in_context as L  # noqa: E402

SEV = L.ENTITY_NS + 'Septimius_Severus'


def counts(leiden):
    return [(c['series'], c['n'], c['restored']) for c in L.read_counts(leiden, SEV)]


class ExpandTest(unittest.TestCase):
    def test_in_word_line_break_is_joined(self):
        t, _ = L.expand('L(ucio) Septimio Se/vero Pertina/ci / trib(unicia)')
        self.assertEqual(t, 'Lucio Septimio Severo Pertinaci tribunicia')

    def test_restored_mask(self):
        t, r = L.expand('co(n)s(uli) [II]')
        self.assertEqual(t, 'consuli II')
        self.assertEqual(r[-2:], [True, True])
        self.assertFalse(any(r[:7]))


class ReadCountsTest(unittest.TestCase):
    def test_edcs25600060(self):
        s = ('Imp(eratori) Caes(ari) / L(ucio) Septimio Se/vero Pertina/ci Aug(usto) '
             'pon[t(ifici) ma]x(imo) / trib(unicia) pot(estate) III [imp(eratori) 3] / '
             'co(n)s(uli) II p(atri) p(atriae) / d(ecreto) d(ecurionum) p(ecunia) p(ublica)')
        self.assertEqual(counts(s), [('trib. pot.', 3, False), ('cos.', 2, False)])

    def test_divus_genealogy_is_not_a_head(self):
        # 系譜の divi ... の後に本人の名と回数が来る
        s = ('Imp(eratori) Caes(ari) divi M(arci) Antonini Pii Germ(anici) fil(io) '
             'L(ucio) Septimio Severo Pio Pertinaci Aug(usto) trib(unicia) pot(estate) VI '
             'imp(eratori) XI co(n)s(uli) II')
        self.assertEqual([c[:2] for c in counts(s)],
                         [('trib. pot.', 6), ('imp.', 11), ('cos.', 2)])

    def test_son_titles_after_kinship_are_not_attributed(self):
        # カラカラの称号の中に父セウェルスの名が現れる
        s = ('Imp(eratori) Caes(ari) M(arco) Aurelio Antonino Aug(usto) Imp(eratoris) '
             'Caes(aris) L(uci) Septimi Severi Pii Pertinacis Aug(usti) fil(io) '
             'trib(unicia) pot(estate) VI co(n)s(uli) II')
        self.assertEqual(counts(s), [])

    def test_counts_after_another_emperor_belong_to_him(self):
        s = ('Imp(eratori) Caes(ari) L(ucio) Septimio Severo Aug(usto) trib(unicia) '
             'pot(estate) IX co(n)s(uli) II et Imp(eratori) Caes(ari) M(arco) Aurelio '
             'Antonino Aug(usto) trib(unicia) pot(estate) IIII')
        self.assertEqual([c[:2] for c in counts(s)], [('trib. pot.', 9), ('cos.', 2)])

    def test_pater_patriae_is_not_kinship(self):
        s = 'L(ucio) Septimio Severo Aug(usto) p(atri) p(atriae) co(n)s(uli) III imp(eratori) V'
        self.assertEqual([c[:2] for c in counts(s)], [('cos.', 3), ('imp.', 5)])

    def test_genitive_tribunicia(self):
        s = 'L(ucius) Septimius Severus Aug(ustus) tribuniciae potestatis VI imp(erator) XI'
        self.assertEqual([c[:2] for c in counts(s)], [('trib. pot.', 6), ('imp.', 11)])


class RomanTest(unittest.TestCase):
    def test_additive_and_subtractive(self):
        for s, n in (('IIII', 4), ('IV', 4), ('VIIII', 9), ('XIIII', 14), ('XIX', 19)):
            self.assertEqual(L.roman_to_int(s), n)
        self.assertEqual(L.int_to_roman(14), 'XIV')


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.cat = L.Catalog(L.CATALOG_PATH)

    def c(self, series, n):
        return {'series': series, 'n': n, 'evidence': '', 'restored': False}

    def test_range_label_and_missing(self):
        links, verdict, missing = L.resolve(
            [self.c('trib. pot.', 5), self.c('imp.', 6), self.c('cos.', 2)], SEV, self.cat)
        self.assertEqual([l['label'] for l in links], ['imp. V-VII', 'cos. II'])
        self.assertEqual(verdict, 'linked_partial')
        self.assertEqual(missing, ['trib. pot. V'])

    def test_disjoint_pair_links_nothing(self):
        links, verdict, _ = L.resolve([self.c('cos.', 3), self.c('imp.', 5)], SEV, self.cat)
        self.assertEqual((links, verdict), ([], 'inconsistent'))

    def test_count_beyond_series_links_nothing(self):
        links, verdict, detail = L.resolve([self.c('cos.', 4)], SEV, self.cat)
        self.assertEqual((links, verdict, detail), ([], 'impossible', ['cos. IV']))


if __name__ == '__main__':
    unittest.main()
