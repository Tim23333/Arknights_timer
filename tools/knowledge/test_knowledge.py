"""Static contract checks. Run after a full local build for the integration cases."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cli import OUT, SCHEMA, select
from build import cell, grid_text, render, mechanisms


class Contract(unittest.TestCase):
    def test_degree_and_identity(self):
        ordinary = dict(id="a", levelId="one", name="A", code="1-7",
                        aliases=[], kind="stage", difficulty=1)
        hard = dict(ordinary, id="a#f#", difficulty=2)
        self.assertEqual(select([hard, ordinary], "stage", "１-７"), [ordinary])
        self.assertEqual(select([hard, ordinary], "stage", "a#f#"), [hard])
        other = dict(ordinary, id="b", levelId="two")
        self.assertEqual(len(select([ordinary, other], "stage", "1-7")), 2)

    def test_coordinate(self):
        self.assertEqual(cell(0,0), "A1")
        _, sites = grid_text([[dict(tileKey='tile_start')],[dict(tileKey='tile_end')]])
        self.assertEqual(sites, {'tile_start':['B1'], 'tile_end':['A1']})

    def test_skill_and_mechanism(self):
        desc = '<@ba.vup>{atk:0%}</> / {-x} / {missing}'
        self.assertEqual(render(desc,[dict(key="atk",value=.5),dict(key="x",value=3)]),
                         "50% / -3 / {missing}")
        self.assertEqual(list(mechanisms(r'<@lv.item><A></>甲\n<@lv.item><B></>乙')),
                         [('A','甲'),('B','乙')])


@unittest.skipUnless((OUT/'index.json').is_file(), 'Generate the local guide first')
class LocalIndex(unittest.TestCase):
    def lookup(self,kind,query):
        result = subprocess.run([sys.executable,'-B',str(HERE/'cli.py'),kind,query,'--json'],
                                capture_output=True,encoding='utf8',cwd=HERE)
        self.assertEqual(result.returncode,0,result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual(doc['schema'], SCHEMA)
        return doc

    def test_map_and_variants(self):
        regular = self.lookup('stage','1-7')
        hard = self.lookup('stage','main_01-07#f#')
        self.assertEqual(regular['id'],'main_01-07')
        if regular['hasLevel']:
            self.assertEqual((regular['width'],regular['height'],regular['spawnCount']), (11,7,41))
            self.assertIn('D3 → D1',regular['markdown'])
            self.assertEqual(len(regular['enemyIds']),6)
        self.assertNotIn('自然回复速度减半',regular['markdown'])
        self.assertIn('自然回复速度减半',hard['markdown'])
        self.assertEqual(self.lookup('stage','0-1')['id'],'main_00-01')

    def test_related_and_missing(self):
        self.assertIn('1-7',self.lookup('guide','震撼装置')['markdown'])
        self.assertIn('闭膛连发',self.lookup('operator','风笛')['markdown'])
        self.assertIn('18点',self.lookup('operator','极境')['markdown'])
        self.assertEqual(self.lookup('enemy','源石虫')['id'],'enemy_1007_slime')
        self.assertEqual(self.lookup('enemy','机动盾兵')['id'],'enemy_1029_shdsbr')
        self.assertTrue(self.lookup('search','先锋 回费')['results'])
        for kind,key in [('device','障碍物'),('stage','no-such-stage')]:
            result=subprocess.run([sys.executable,'-B',str(HERE/'cli.py'),kind,key,'--json'],
                                  capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertFalse(result.stdout)

    def test_references(self):
        index=json.loads((OUT/'index.json').read_text(encoding='utf8'))
        self.assertEqual(len(set(r['path'] for r in index['records'])),len(index['records']))
        for record in index['records']:
            self.assertTrue((OUT/record['path']).is_file(),record['id'])
            if '冲突' in record.get('mapStatus',''):
                self.assertNotIn('地面路线有共同部署候选',(OUT/record['path']).read_text(encoding='utf8'))


if __name__ == '__main__':
    unittest.main()
