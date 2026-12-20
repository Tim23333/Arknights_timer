"""Run after the full build. All fixtures and lookups are local."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from collect import supplements, check_pins, validate_note
from reference import DB, changes, connect, current, lookup, metadata, signature

HERE = Path(__file__).resolve().parent


class UpdateTests(unittest.TestCase):
    sample = dict(kind='term',id='test',topic='test',basis='解包',text='sample',
                  source='game_data/catalogs/test.json',version='1',sha256='a'*64,
                  checked='2026-12-15',condition='base',limits='unverified',locator='sample')

    def test_basis_and_source(self):
        for change in [dict(basis='mixed'), dict(basis='PRTS'), dict(basis='自行模拟'),
                       dict(basis='实际测试'), dict(locator=''), dict(checked='2026-02-30'),
                       dict(sha256='123'),dict(kind='skill',ranks=[0]),dict(pinChecked=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_note({**self.sample,**change})
        with self.assertRaises(ValueError):
            check_pins({'test':[dict(self.sample)]}, {'test.json':'b'*64},None,None)

    def test_shared_file_change_and_pins(self):
        with TemporaryDirectory() as folder:
            shared = Path(folder)/'shared'
            shared.mkdir()
            before = signature(shared)
            path = shared/'a.json'
            path.write_text(json.dumps([self.sample]),encoding='utf8')
            self.assertNotEqual(before,signature(shared))
            notes,_ = supplements(Path(folder),'1',shared)
            check_pins(notes,{'test.json':'a'*64},None,shared)
            row = notes['term','test'][0]
            self.assertEqual(row['recordFile'],'Ark_emulator/a.json')
            self.assertTrue(row['pinChecked'])
            self.assertEqual(json.loads(path.read_bytes()),[self.sample])

    def test_changes(self):
        before = {('operator','a'):('A','1'), ('skill','x'):('X','1'), ('term','b'):('B','1')}
        after = {('operator','a'):('A','1'), ('operator','c'):('C','2'), ('skill','x'):('X','2')}
        self.assertEqual([(r['id'],r['change']) for r in changes(before,after)],
                         [('c','added'),('x','modified'),('b','removed')])
        self.assertEqual(changes(after,after),[])

    def test_old_supplement_isolated(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'test.json'
            row = self.sample
            path.write_text(json.dumps([row]),encoding='utf8')
            self.assertEqual(supplements(Path(folder),'1'),({('term','test'):[dict(row,recordFile='Timer/test.json')]},[]))
            active,review = supplements(Path(folder),'2')
            self.assertEqual(active,{})
            self.assertEqual(review[0]['version'],'1')


@unittest.skipUnless(DB.exists(),'Build local data first')
class LocalTests(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)

    def query(self,*args,code=0):
        child = subprocess.run([sys.executable,'-B',str(HERE/'reference.py'),*args],
                               capture_output=True,encoding='utf8')
        self.assertEqual(child.returncode,code,child.stderr or child.stdout[:200])
        return json.loads(child.stdout)

    def test_guard(self):
        meta = metadata(self.db)
        self.assertTrue(current(meta))
        self.assertFalse(current(dict(meta,signature={})))
        self.assertFalse(self.query('status','--version','invalid',code=2)['current'])
        self.assertIn('error',self.query('operator','极境','--version','invalid',code=2))
        self.assertEqual(self.db.execute('PRAGMA quick_check').fetchone()[0],'ok')

    def test_terms_and_search(self):
        if not metadata(self.db)['counts'].get('term'):
            self.skipTest('Needs game constants')
        term = self.query('term','隐匿','--scope','operator','--limit','100')
        self.assertEqual(term['id'],'ba.invisible')
        self.assertIn('char_401_elysm',[x['id'] for x in term['mentions']['results']])
        self.assertTrue(all('ba.invisible' in e['termIds'] for x in term['mentions']['results']
                            for e in x['evidence']))
        self.assertNotEqual(term['facts']['definition'],self.query('term','迷彩')['facts']['definition'])
        hits = self.query('find','隐匿 失效','--scope','enemy','--limit','100')
        self.assertIn('enemy_1020_obsv',[x['id'] for x in hits['results']])
        self.assertIn('error',self.query('term','特殊加成',code=2))

    def test_ranks_and_modules(self):
        skill = self.query('skill','聆听','--rank','7')
        self.assertEqual(skill['facts']['owners'],[dict(id='char_401_elysm',slot=2)])
        self.assertEqual(len(skill['facts']['levels']),1)
        self.assertIn('-25%',skill['facts']['levels'][0]['effect'])
        self.assertIn('-35%',self.query('skill','聆听','--rank','10')['facts']['levels'][0]['effect'])
        self.assertIn('error',self.query('skill','聆听','--rank','11',code=2))
        self.assertEqual(lookup(self.db,'module','破城矛弹夹')['facts']['owner'],'char_222_bpipe')
        self.assertIn('隐匿',lookup(self.db,'enemy','技术侦察兵')['facts']['abilities'][0])

    def test_stage_variants(self):
        ordinary = lookup(self.db,'stage','1-7')
        if not ordinary['hasLevel']:
            self.skipTest('Needs level data')
        self.assertEqual(ordinary['id'],'main_01-07')
        self.assertEqual(ordinary['facts']['runes'],[])
        self.assertEqual(ordinary['facts']['options']['initialCost'],10)
        self.assertEqual(sum(x.get('count',0) for x in ordinary['facts']['spawns']),41)
        hard = lookup(self.db,'stage','main_01-07#f#')
        self.assertIn('cbuff_cost_recovery',[x['key'] for x in hard['facts']['runes']])
        self.assertTrue(all(x['id']=='main_01-07#f#' for x in hard['facts'].get('supplements',[])))
        mismatch = lookup(self.db,'stage','3-7')
        if '冲突' in mismatch['mapStatus']:
            self.assertIsNone(mismatch['facts']['routes'])
            self.assertIsNone(mismatch['facts']['terrain'])

    def test_source_filters_and_forks(self):
        hit = self.query('evidence','sktok_emp','--basis','PRTS')
        self.assertTrue(hit['results'])
        self.assertTrue(all(x['basis']=='PRTS' and 'oldid=' in x['source'] for x in hit['results']))
        self.assertEqual(set(hit['byBasis']),{'PRTS'})
        self.assertFalse(self.query('evidence','sktok_emp','--basis','实际测试','--scope','enemy')['results'])
        if metadata(self.db)['inputs'].get('emulatorKnowledge'):
            rows = self.query('evidence','风笛三技能面板时序')['results']
            self.assertEqual({x['basis'] for x in rows},{'解包','PRTS','自行模拟','实际测试'})
            seven = self.query('skill','skchr_bpipe_3','--rank','7')['facts']['supplements']
            self.assertFalse(any(x['topic']=='风笛三技能面板时序' for x in seven))


if __name__=='__main__':
    unittest.main()
