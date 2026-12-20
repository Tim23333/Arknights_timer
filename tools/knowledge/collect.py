"""Compile source-attributed records. No profiles, runtime snapshots or network."""
from collections import Counter
from contextlib import closing
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import urlsplit
import zlib

from cli import HOME, ROOT, norm
from reference import BASIS, FORMAT, KINDS, changes, connect, fingerprints, metadata, sha, signature


def terms_from_raw(raw, sources):
    if not raw:
        return {}
    from ark_parser.enemy.extract_enemy_data import FB
    for folder in ('raw_hot_local','raw_base_current'):
        files = list((raw/folder).glob('gamedata_const*.dat'))
        if files:
            break
    if len(files)!=1:
        raise ValueError('同版解包需要唯一 gamedata_const')
    path = files[0]
    source = path.relative_to(raw).as_posix()
    sources[source] = sha(path)
    fb = FB(str(path))
    # Current CN GameDataConst.termDescriptionDict. Detect a shifted schema
    # instead of interpreting another dictionary as definitions.
    slot = fb.table_fields(fb.root)[103]
    terms = {}
    for key,value in fb.read_dict(fb.target_of(slot)):
        row = fb.parse_table(fb.target_of(value))
        if row.get(0)!=key or key in terms or not all(isinstance(row.get(i),str) for i in (1,2)):
            raise ValueError('术语字典结构或标识异常 '+key)
        terms[key] = dict(name=row[1],text=row[2],source=source)
    if not terms:
        raise ValueError('术语字典为空')
    return terms


def project(row, *keys):
    return {k:row[k] for k in keys if k in row and row[k] is not None}


def compact(value):
    if isinstance(value,dict):
        return {k:compact(v) for k,v in value.items() if v is not None and k!='value_raw'}
    if isinstance(value,list):
        return [compact(v) for v in value]
    if isinstance(value,float) and not math.isfinite(value):
        return None
    return value


def encode(data):
    return json.dumps(data,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))


def tags(text):
    return sorted(set(re.findall(r'<\$([^>]+)>',text or '')))


def handbook_lines(entry):
    rows = entry.get('13')
    return [r['0'] for r in rows if isinstance(r,dict) and isinstance(r.get('0'),str)] if isinstance(rows,list) else []


def module_lines(pack):
    # The generic extractor does not reliably decode all numeric fields here.
    # Keep literal effect strings and their original path, never infer bonuses.
    def visit(data,path):
        if isinstance(data,str) and re.search('[一-龥]',data):
            yield dict(path=path,text=data)
        elif isinstance(data,dict):
            for key,v in data.items():
                yield from visit(v,path+'.'+key)
        elif isinstance(data,list):
            for i,v in enumerate(data):
                yield from visit(v,f'{path}[{i}]')
    return list(visit(pack,'$'))


def enemy_levels(rows):
    data, attrs = {}, {}
    for row in rows:
        part = row['data']
        data.update({k:v for k,v in part.items() if v is not None and k!='attributes'})
        if not isinstance(data.get('description'),str):
            data.pop('description',None)
        attrs.update({k:v for k,v in (part.get('attributes') or {}).items() if v is not None})
        yield dict(level=row.get('level') or 0,attributes=dict(attrs),**data)


def stage_data(row,level,terrain,ids,enemy_info,conflict,clean,loc):
    level = level or {}
    diff = row.get('difficulty')
    runes = []
    for rune in level.get('runes') or []:
        mask = (rune.get('difficultyMask') or {}).get('value')
        if not mask or (diff and mask & diff):
            runes.append(rune)
    spawns, routes = [], {}
    for w,wave in enumerate(level.get('waves') or [],1):
        for n,fragment in enumerate(wave.get('fragments') or [],1):
            for action in fragment.get('actions') or []:
                if action['actionType']['name']!='SPAWN':
                    continue
                ri = action.get('routeIndex') or 0
                spawns.append(dict(wave=w,fragment=n,route=ri,**project(action,'key','count',
                    'preDelay','interval','hiddenGroup','randomSpawnGroupKey','notCountInTotal','randomType')))
                if not conflict and 0<=ri<len(level.get('routes') or []) and ri not in routes:
                    r = level['routes'][ri]
                    routes[ri] = [loc(r.get('startPosition')),
                        *[loc(c['position']) for c in r.get('checkpoints') or [] if c.get('position') and not c.get('type')],
                        loc(r.get('endPosition'))]
    refs = []
    for ref in level.get('enemyDbRefs') or []:
        key = ref.get('id')
        rank = ref.get('level')
        item = project(ref,'id','level','overwrittenData','useDb')
        if key in enemy_info:
            info = enemy_info[key]
            item.update(name=info['name'],abilities=info['abilities'])
            base = next((x for x in info['levels'] if x['level']==rank),None)
            if base and ref.get('useDb') is not False:
                attrs = dict(base['attributes'])
                override = (ref.get('overwrittenData') or {}).get('attributes') or {}
                attrs.update({k:v for k,v in override.items() if v is not None})
                item['attributesBeforeRunes'] = attrs
        refs.append(item)
    return dict(description=clean(row.get('description')),dangerLevel=row.get('dangerLevel'),
                options=level.get('options'),runes=runes if level else None,
                predefines=level.get('predefines'),enemyRefs=refs if level else None,
                spawnOnlyIds=sorted(set(ids)-{x.get('id') for x in refs}) if level else None,
                spawns=spawns if level else None,routes=routes if level and not conflict else None,
                terrain=terrain if terrain and not conflict else None)


def validate_note(item):
    keys = ('kind','id','topic','source','version','text','basis','checked','locator','condition','limits')
    if not isinstance(item,dict) or not all(isinstance(item.get(k),str) and item[k].strip() for k in keys):
        raise ValueError('需要非空字段 '+','.join(keys))
    if 'pinChecked' in item or 'recordFile' in item:
        raise ValueError('pinChecked 与 recordFile 由构建器生成')
    if item['kind'] not in KINDS or item['basis'] not in BASIS:
        raise ValueError('未知的实体或证据类别')
    date.fromisoformat(item['checked'])
    if item['basis']=='PRTS':
        url = urlsplit(item['source'])
        if url.scheme!='https' or url.hostname!='prts.wiki' or not url.path.startswith(('/w/','/index.php')):
            raise ValueError('PRTS 证据需要指向对应条目的 HTTPS 链接')
    elif item['basis']!='推断':
        if not re.fullmatch('[0-9a-f]{64}',str(item.get('sha256',''))):
            raise ValueError('本地证据需要 SHA-256')
    if item['basis']=='自行模拟' and not item.get('engine'):
        raise ValueError('自行模拟需要 engine 版本')
    if item['basis'] in ('实际测试','自行模拟') and not item.get('platform'):
        raise ValueError('需要标明对应平台及客户端版本')
    if 'ranks' in item:
        lo = 1 if item['kind']=='skill' else 0
        if (item['kind'] not in ('skill','enemy') or not isinstance(item['ranks'],list)
                or not item['ranks'] or not all(type(x) is int and x>=lo for x in item['ranks'])):
            raise ValueError('ranks 仅支持技能或敌人的有效等级列表')


def supplements(folder,version,shared=None):
    active, review = {}, []
    seen = set()
    files = sorted(folder.glob('*.json'))
    if shared:
        if not shared.is_dir():
            raise ValueError('模拟器证据目录不存在 '+str(shared))
        files.extend(sorted(shared.glob('*.json')))
    for path in files:
        rows = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(rows,list):
            raise ValueError(path.name+' 需要 JSON 数组')
        for n,item in enumerate(rows,1):
            try:
                validate_note(item)
            except ValueError as e:
                raise ValueError(f'{path.name} 第 {n} 条证据无效 {e}') from e
            key = encode(item)
            if key in seen:
                raise ValueError(f'{path.name} 第 {n} 条证据重复')
            seen.add(key)
            if item['version'] != version:
                review.append(dict(file=path.name,**project(item,'kind','id','version')))
                continue
            item['recordFile'] = ('Timer/' if path.parent==folder else 'Ark_emulator/')+path.name
            active.setdefault((item['kind'],item['id']),[]).append(item)
    return active,review


def check_pins(notes, sources, raw, shared):
    checked = {}
    for group in notes.values():
        for item in group:
            if item['basis'] in ('PRTS','推断'):
                continue
            item['pinChecked'] = False
            key = item['source']
            if key.startswith('game_data/catalogs/'):
                digest = sources.get(key.removeprefix('game_data/catalogs/'))
                if not digest:
                    raise ValueError('未知目录表 '+key)
            else:
                if key.startswith('Ark_emulator/evidence/') and shared:
                    root,relative = shared.parent,key.removeprefix('Ark_emulator/evidence/')
                elif key.startswith('Timer/'):
                    root,relative = ROOT/'desktop/out',key.removeprefix('Timer/')
                elif key.startswith(('raw_hot_local/','raw_base_current/')) and raw:
                    root,relative = raw,key
                else:
                    continue
                path = (root/relative).resolve()
                if not path.is_relative_to(root.resolve()):
                    raise ValueError('来源超出对应目录 '+key)
                if not path.is_file():
                    continue
                if path not in checked:
                    checked[path] = sha(path)
                digest = checked[path]
            if digest != item['sha256']:
                raise ValueError('证据指纹不一致 '+key)
            item['pinChecked'] = True


class Library:
    def __init__(self,terms,clean,version,shared=None):
        self.db = sqlite3.connect(':memory:')
        self.db.executescript("""
            CREATE TABLE facts(kind,id,name,key,names,identity,payload,hash,PRIMARY KEY(kind,id));
            CREATE TABLE evidence(kind,id,name,origin,text,tags,needle);
            CREATE TABLE claims(kind,id,basis,topic,needle,data);
            CREATE TABLE metadata(data);
        """)
        self.terms = terms
        self.clean = clean
        self.missing = set()
        self.count = Counter()
        self.evidence_count = Counter()
        self.start_signature = signature(shared)
        self.notes,self.review = supplements(HOME/'evidence',version,shared)

    def add(self,kind,key,name,data,evidence,aliases=(),**identity):
        name = name or key
        rec = dict(kind=kind,id=key,name=name,aliases=list(aliases),**identity)
        names = '\n'+'\n'.join(norm(x) for x in [name,key,rec.get('code'),*aliases] if x)+'\n'
        seen = set()
        refs = set()
        notes = self.notes.pop((kind,key),[])
        for note in notes:
            if 'ranks' in note and not set(note['ranks']) <= {x['level'] for x in data['levels']}:
                raise ValueError('证据引用了不存在的等级 '+key)
            self.evidence_count[note['basis']] += 1
            self.db.execute('INSERT INTO claims VALUES (?,?,?,?,?,?)',
                            (kind,key,note['basis'],note['topic'],names+norm(encode(note)),encode(note)))
        if notes:
            data['supplements'] = notes
            evidence = [*evidence,*(('supplement.'+x['basis'],x['text']) for x in notes)]
        for source,raw in [('identity',name),*evidence]:
            if not isinstance(raw,str) or not raw:
                continue
            text = self.clean(raw)
            codes = tags(raw)
            if (source,text) in seen:
                continue
            seen.add((source,text))
            refs.update(codes)
            labels = '\n'+'\n'.join(codes)+'\n'
            self.db.execute('INSERT INTO evidence VALUES (?,?,?,?,?,?,?)',
                            (kind,key,name,source,text,labels,names+norm(text)+labels))
        self.missing.update(refs-self.terms.keys())
        data['termIds'] = sorted(refs)
        if kind=='stage':
            rec['sourceTypes'] = (['解包'] if data.get('datSha256') or data.get('source')=='关卡表' else [])
            if data.get('mapSha256'):
                rec['sourceTypes'].append('ArkLoop 地图')
        elif kind=='tile':
            rec['sourceTypes'] = ['地图索引','推断']
        elif kind=='guide' and 'note' in data:
            rec['sourceTypes'] = ['推断']
        else:
            rec['sourceTypes'] = ['解包']
        payload = encode({k:compact(v) for k,v in data.items()}).encode()
        digest = hashlib.sha256(encode(rec).encode()+payload).hexdigest()
        self.db.execute('INSERT INTO facts VALUES (?,?,?,?,?,?,?,?)',
                        (kind,key,name,norm(key),names,encode(rec),zlib.compress(payload,3),digest))
        self.count[kind]+=1

    def save(self,path,manifest,sources,inputs):
        previous = None
        delta = []
        baseline = 'initial'
        if path.exists():
            with closing(connect(path)) as old:
                info = metadata(old)
                if info.get('format') != FORMAT:
                    baseline = 'format_changed'
                else:
                    previous = info['version']
                    delta = changes(fingerprints(old),fingerprints(self.db))
                    if previous != manifest['resource_data_version']:
                        baseline = 'resource_changed'
                    elif delta:
                        baseline = 'same_version_revision'
                    else:
                        previous,delta,baseline = info['previousVersion'],info['changes'],info['baseline']
        if self.start_signature != signature(inputs.get('emulatorKnowledge')):
            raise ValueError('构建期间清单或知识记录发生变化，请重新执行 --refresh')
        meta = dict(format=FORMAT,baseline=baseline,signature=self.start_signature,version=manifest['resource_data_version'],
                    client=manifest['pc_game_version'],sources=sources,inputs=inputs,
                    previousVersion=previous,changes=delta,counts=self.count,missingTerms=sorted(self.missing),
                    review=self.review,evidenceCounts=self.evidence_count)
        self.db.execute('INSERT INTO metadata VALUES (?)',(encode(meta),))
        self.db.commit()
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as temp:
            tmp = Path(temp.name)
        try:
            with closing(sqlite3.connect(tmp)) as out:
                self.db.backup(out)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
            self.db.close()
        print('结构化索引',dict(self.count),'未解析术语',len(self.missing),'变更',len(delta),flush=True)

    def characters(self,units,skills,equips,packs,render):
        owners = {}
        for uid,unit in units.items():
            kind = 'operator' if uid.startswith('char_') else 'device'
            evidence = [('characters.description',unit.get('description'))]
            data = project(unit,'description','profession','position','rarity','tagList','subProfessionId',
                           'phases','talents','potentialRanks','favorKeyFrames','trait')
            data['skills'], data['modules'] = [], []
            for i,group in enumerate(unit.get('talents') or [],1):
                for candidate in group.get('candidates') or []:
                    evidence.append((f'characters.talents.{i}',(candidate.get('name') or '')+' '+
                                     (candidate.get('description') or '')))
            for c in (unit.get('trait') or {}).get('candidates') or []:
                evidence.extend(('characters.trait',v) for v in c.values() if isinstance(v,str))
            for slot,ref in enumerate(unit.get('skills') or [],1):
                sid = ref.get('skillId')
                levels = skills.get(sid,{}).get('levels') or []
                unlock = [ref.get('initialUnlockCond') or {}]
                unlock.extend(x.get('unlockCond') or {} for x in unit.get('allSkillLvlup') or [])
                unlock.extend(x.get('unlockCond') or {} for x in ref.get('specializeLevelUpData') or [])
                info = dict(slot=slot,id=sid,unlockByRank=unlock,availableRanks=len(levels))
                if levels:
                    info['name'] = levels[-1].get('name')
                    owners.setdefault(sid,[]).append(dict(id=uid,slot=slot))
                    evidence.extend((f'skills.{sid}.S{slot}',(x.get('name') or '')+' '+(x.get('description') or ''))
                                    for x in levels)
                data['skills'].append(info)
            for entry in equips.get(uid,[]):
                mid = entry['0']
                title = entry.get('1') or mid
                texts = module_lines(packs.get(mid,{}))
                data['modules'].append(dict(id=mid,name=title,code=entry.get('4'),hasText=bool(texts)))
                lines = [('battle_equip.'+mid+x['path'],x['text']) for x in texts]
                evidence.extend(lines)
                self.add('module',mid,title,dict(owner=uid,code=entry.get('4'),texts=texts,
                         source='uniequip + battle_equip (literal text only)'),lines)
            data['source'] = 'characters'
            self.add(kind,uid,unit.get('name'),data,evidence,
                     [v for v in (unit.get('appellation'),unit.get('displayNumber')) if v])
        for sid,skill in skills.items():
            levels,lines = [],[]
            for rank,x in enumerate(skill.get('levels') or [],1):
                effect = render(x.get('description'),x.get('blackboard'))
                levels.append(dict(level=rank,effect=effect,**project(x,'spData','skillType','duration',
                               'rangeId','blackboard','prefabId','description','name')))
                lines.append(('skills.'+sid,x.get('description')))
            self.add('skill',sid,levels[-1].get('name') if levels else sid,
                     dict(source='skills',levels=levels,owners=owners.get(sid,[])),lines)

    def enemies(self,enemies,handbook,names,book):
        info = {}
        for key,rows in enemies.items():
            levels = list(enemy_levels(rows))
            abilities = handbook_lines(handbook.get(key,{}))
            hand = book.get(key,{})
            info[key] = dict(name=names[key],levels=levels,abilities=list(map(self.clean,abilities)))
            lines = [('enemy_handbook.13',x) for x in abilities]
            lines.append(('enemy_names.desc',hand.get('desc')))
            for entry in levels:
                lines.append(('enemy_database.description',entry.get('description')))
                lines.extend(('enemy_database.skills',s.get('prefabKey')) for s in entry.get('skills') or [])
                lines.extend(('enemy_database.attributes',k) for k,v in entry['attributes'].items()
                             if k.endswith('Immune') and v is True)
            self.add('enemy',key,names[key],dict(source='enemy_database + enemy_handbook',
                     levels=levels,abilities=info[key]['abilities'],description=hand.get('desc')),lines,
                     [hand['name']] if hand.get('name') else [],code=hand.get('code'))
        return info
