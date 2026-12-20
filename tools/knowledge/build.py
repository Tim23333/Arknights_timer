"""Build a local, versioned guide using only static files. Run from any directory."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import sys

from cli import HOME, OUT, ROOT, SCHEMA
from collect import Library, check_pins, terms_from_raw, stage_data
from reference import connect, metadata
from contextlib import closing

sys.path.insert(0, str(ROOT))
from ark_parser.enemy.extract_level_data import parse_level_file

C = ROOT / 'game_data' / 'catalogs'
PROF = {1:'近卫', 2:'狙击', 4:'重装', 8:'医疗', 16:'辅助', 32:'术师', 64:'特种', 512:'先锋'}
POSITION = {1:'近战', 2:'远程', 3:'不限'}
SP = {1:'自动回复', 2:'攻击回复', 4:'受击回复', 8:'特殊回复'}
ACT = {1:'手动', 2:'自动', None:'被动'}
TILES = {
    'tile_start':('敌方入口','按路线起点复核出敌方向，不能只数红门。'),
    'tile_end':('保护目标','先找通向此处的最后一个可阻挡格，再向外延伸防线。'),
    'tile_wall':('高台','核对远程可部署标记和朝向。'), 'tile_road':('道路','结合路线与地面部署标记寻找交会格。'),
    'tile_floor':('地板','按本关部署标记判断可用性。'), 'tile_forbidden':('禁区','不能作为默认部署格。'),
    'tile_hole':('地穴','先核对敌人重量、位移方向和落点。飞行目标不能按地面推落处理。'),
    'tile_gazebo':('防空符文','优先检查对空覆盖，注意攻击速度代价。'),
    'tile_infection':('活性源石','敌我都可能受持续伤害并获得攻速和攻击力提升，检查治疗覆盖和敌人路线。'),
    'tile_healing':('医疗符文','核实关卡说明中的恢复条件。'),
    'tile_fence':('围栏','核实阻挡与跨越条件。'),
}
LABEL = dict(stage='关卡',operator='干员',device='装置与召唤物',enemy='敌人',tile='地形',guide='战术')
def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def safe(key):
    encoded = re.sub(r'[^a-zA-Z0-9_.-]', lambda m: '~%x' % ord(m.group()), key)
    return encoded


def rel(kind, key):
    return f'{kind}/{safe(key)}.md'


def link(kind, key, name):
    return f"[{name}](../{rel(kind,key)})"


def clean(value):
    s = re.sub(r'<(?:@|\$|/)[^>]*>', '', str(value or ''))
    return re.sub(r'\s+', ' ', s.replace('\\n',' ')).strip().replace('|','／').replace('<','〈').replace('>','〉')


def num(x):
    if not isinstance(x, (int,float)) or not math.isfinite(x):
        return '—'
    return f'{x:.6g}'


def params(data):
    return {str(p['key']).lower():p.get('value') for p in data or [] if p.get('key')}


def render(desc, blackboard):
    values = params(blackboard)
    def sub(m):
        value = values.get(m[2].lower())
        if not isinstance(value, (int,float)) or not math.isfinite(value):
            return m[0]
        value = -value if m[1] else value
        return num(value * 100) + '%' if '%' in m[3] else num(value)
    return re.sub(r'\{(-?)([^}:]+)([^}]*)\}', sub, clean(desc))


def fmt(values):
    return '、'.join(f"{k}={num(v)}" for k,v in values.items() if num(v)!='—')


def table(columns, rows):
    return ['| '+' | '.join(columns)+' |','|'+'---|'*len(columns),
            *['| '+' | '.join(map(str, row))+' |' for row in rows]]


def cell(row, col):
    return chr(65+row)+str(col+1) if 0<=row<26 and col>=0 else f'({row},{col})'


def loc(p):
    if not p:
        return '未知'
    return cell(p['row'],p['col'])


def doc_title(row):
    return ' '.join(v for v in [row.get('code'),row['name']] if v)


def mechanism_id(name):
    return 'env-'+hashlib.sha256(name.encode()).hexdigest()[:12]


def mechanisms(description):
    for line in (description or '').replace('\\n','\n').splitlines():
        for name,detail in re.findall(r'<@lv\.item><([^<>]+)></>(.*?)(?=<@lv\.item>|$)',line):
            if clean(name):
                yield clean(name),clean(detail)


def role_text(unit, skills, equips, uid):
    position = POSITION.get(unit.get('position'),'未标明')
    prof = PROF.get(unit.get('profession'),'装置或召唤物')
    tags = [v for v in unit.get('tagList') or [] if isinstance(v,str)]
    role = [prof,position,*tags]
    if uid.startswith('char_'):
        role += [str((unit.get('rarity') or 0)+1)+'星']
    if unit.get('isNotObtainable'):
        role.append('不可常规获取')
    lines = [' · '.join(role),clean(unit.get('description')), '分支 ID　'+str(unit.get('subProfessionId') or '—')]
    stat_rows = []
    for i,phase in enumerate(unit.get('phases') or []):
        keys = phase.get('attributesKeyFrames') or []
        if not keys:
            continue
        data = keys[-1]['data']
        stat_rows.append([f"精{i} Lv.{keys[-1]['level']}",*[num(data.get(k)) for k in
                         ('maxHp','atk','def','magicResistance','cost','blockCnt','baseAttackTime','respawnTime')],
                         phase.get('rangeId') or '—'])
    if stat_rows:
        lines += ['## 各阶段基础面板','不计信赖、潜能、模组、天赋与局内修正。— 表示未解出或表中省略。']
        lines += table(['阶段','生命','攻击','防御','法抗','费','阻挡','间隔/s','再部署/s','范围 ID'],stat_rows)
    if unit.get('talents'):
        lines.append('## 天赋与解锁条件')
    for talent in unit.get('talents') or []:
        group = talent.get('candidates') or []
        for t in group:
            if t.get('name') or t.get('description'):
                cond=t.get('unlockCondition') or {}
                lines.append(f"- 天赋 · {clean(t.get('name'))}　精{cond.get('phase') or 0} / 潜能 {1+(t.get('requiredPotentialRank') or 0)}　{render(t.get('description'),t.get('blackboard'))}")
    for i,ref in enumerate(unit.get('skills') or [],1):
        sid = ref.get('skillId')
        levels = skills.get(sid,{}).get('levels') or []
        if not levels:
            if sid:
                lines.append('技能表缺失　'+sid)
            continue
        name = clean(levels[-1].get('name')) or sid
        role.append(name)
        lines += [f'## S{i}　{name}',sid]
        rows=[]
        for j,skill in enumerate(levels,1):
            sp = skill.get('spData') or {}
            activation = ACT.get(skill.get('skillType'),'未标明')
            charge = SP.get(sp.get('spType'),'—')
            duration = skill.get('duration')
            rows.append([j,activation,charge,num(sp.get('initSp')),num(sp.get('spCost')),num(duration),
                         render(skill.get('description'),skill.get('blackboard')) or '—'])
        lines += table(['等级','触发','技力','初始','消耗','持续/s','效果'],rows)
        bb = fmt(params(levels[-1].get('blackboard')))
        if bb:
            lines.append('最高等级参数　'+bb)
    pots = [clean(v.get('description')) for v in unit.get('potentialRanks') or []]
    if pots:
        lines += ['## 潜能与模组','潜能 2 起　'+' → '.join(pots)]
    for equip in equips.get(uid,[]):
        lines.append(f"- {equip.get('4','')} · {clean(equip.get('1'))}　{equip.get('0')}")
    if equips.get(uid):
        lines.append('以上是可选项，不代表本局已装备。')
    if '费用回复' in tags:
        role.append('回费')
    return lines,role


def enemy_text(rows, handbook):
    lines = [clean(rows[0]['data'].get('description'))]
    if clean(handbook.get('desc')) and clean(handbook['desc']) != lines[0]:
        lines.append(clean(handbook['desc']))
    info,attrs,stats,traits = {},{},[],[]
    names = set()
    for row in rows:
        d = row['data']
        info.update({k:v for k,v in d.items() if v is not None})
        attrs.update({k:v for k,v in (d.get('attributes') or {}).items() if v is not None})
        rank = row.get('level') or 0
        stats.append([rank,*[num(attrs.get(k)) for k in ('maxHp','atk','def','magicResistance','moveSpeed','baseAttackTime','massLevel')],num(info.get('lifePointReduce'))])
        if info.get('motion')==1:
            names.add('飞行')
        for skill in d.get('skills') or []:
            key=skill.get('prefabKey') or '未知技能'
            names.add(key)
            traits.append(f"- Lv.{rank} · {key}　冷却 {num(skill.get('cooldown'))} s　{fmt(params(skill.get('blackboard')))}")
        if d.get('talentBlackboard'):
            traits.append(f"- Lv.{rank} · 天赋参数　{fmt(params(d['talentBlackboard']))}")
    lines += ['## 等级数据','按敌人 ID 分级，未提供的高等级字段沿用前级。— 不等于已确认的零值。关卡覆盖值、词条与局中增益另计。']
    lines += table(['等级','生命','攻击','防御','法抗','移速','间隔/s','重量','扣耐久'],stats)
    if '飞行' in names:
        lines.append('飞行标记 · 检查对空能力，不依赖地面阻挡。')
    if traits:
        lines+=['## 机制线索','以下为技能标识及参数，触发条件仍要核对机制脚本。',*traits]
    return lines,sorted(names)


def grid_data(level):
    data=level.get('mapData') or {}
    mat=data.get('map') or {}
    w,h=mat.get('cols'),mat.get('rows')
    cells=mat.get('cells') or []
    tiles=data.get('tiles') or []
    if not w or not h or len(cells)!=w*h or any(t>=len(tiles) for t in cells):
        return []
    return [[tiles[i] for i in cells[n:n+w]] for n in range(0,len(cells),w)]


def grid_text(grid):
    terrain=defaultdict(list)
    lines=[]
    for i,row in enumerate(grid):
        symbols=[]
        for j,t in enumerate(row):
            key=t.get('tileKey') or 'unknown'
            terrain[key].append(cell(len(grid)-1-i,j))
            sym={'tile_start':'入','tile_end':'终','tile_hole':'坑','tile_forbidden':'封'}.get(key)
            symbols.append(sym or {1:'地',2:'台',3:'双'}.get(t.get('buildableType'),'·'))
        lines.append([chr(64+len(grid)-i),*symbols])
    text=['## 地图','左下 A1，向上递增行，向右递增列。入 / 终为起点和终点地块，地 / 台 / 双为地面、高台、两用部署标记，坑为地穴，封为禁区，· 为其他。实际可用格还受禁放区、装置和占格影响。']
    text += table(['行',*map(str,range(1,len(grid[0])+1))],lines)
    for key,points in sorted(terrain.items()):
        name=TILES.get(key,(key,''))[0]
        where='、'.join(points) if key not in ('tile_wall','tile_road','tile_forbidden','tile_floor') else f'{len(points)} 格'
        text.append(f"- {link('tile',key,name)}　{where}")
    return text,terrain


def wave_text(level,names):
    lines,rows,seen,paths = [],[],set(),{}
    total=0
    routes=level.get('routes') or []
    for wi,wave in enumerate(level.get('waves') or [],1):
        for fi,frag in enumerate(wave.get('fragments') or [],1):
            for x in frag.get('actions') or []:
                if x['actionType']['name']!='SPAWN':
                    continue
                key=x.get('key') or '未知'
                if key in names:
                    seen.add(key)
                count=x.get('count')
                total+=count or 0
                ri=x.get('routeIndex') or 0
                path='—'
                if 0<=ri<len(routes):
                    r=routes[ri]
                    points=[loc(r.get('startPosition'))]
                    points.extend(loc(cp['position']) for cp in r.get('checkpoints') or [] if cp.get('position') and not cp.get('type'))
                    points.append(loc(r.get('endPosition')))
                    path=' → '.join(points)
                    paths.setdefault(path,[]).append(ri)
                flags=[]
                if x.get('notCountInTotal'):
                    flags.append('不计数')
                if x.get('randomSpawnGroupKey') or x.get('hiddenGroup') or x.get('randomType',{}).get('value'):
                    flags.append('条件')
                rows.append([f'{wi}.{fi}',names.get(key,key),num(count),num(x.get('preDelay') or 0),num(x.get('interval') or 0),ri,'、'.join(flags) or '—'])
    if rows:
        lines=['## 波次与路线',f'主波次 SPAWN 声明数量之和 {total}。条件分支、召唤物、不计数单位及关卡覆盖可能改变结算数。延迟为片段内参数，不能当作绝对出场时刻。']
        lines+=table(['波.段','敌人','数量','延迟/s','间隔/s','路线','标志'],rows)
        lines+=['路线号从 0 开始。仅列起终点和移动检查点，实际经过的格子受地形、障碍和行动脚本影响。']
        lines += ['- R'+','.join(map(str,dict.fromkeys(ids)))+'　'+path for path,ids in paths.items()]
    return lines,seen,total

def choke_points(level,grid):
    """Group distinct ground routes by goal. Only compare explicit checkpoints."""
    routes=level.get('routes') or []
    groups=defaultdict(set)
    for wave in level.get('waves') or []:
        for frag in wave.get('fragments') or []:
            for act in frag.get('actions') or []:
                idx=act.get('routeIndex') or 0
                if act['actionType']['name']!='SPAWN' or not 0<=idx<len(routes):
                    continue
                route=routes[idx]
                if (route.get('motionMode') or {}).get('value') or not route.get('endPosition'):
                    continue
                points=[c['position'] for c in route.get('checkpoints') or [] if c.get('position') and not c.get('type')]
                groups[loc(route['endPosition'])].add(tuple((p['row'],p['col']) for p in points))
    for target,paths in groups.items():
        shared=set.intersection(*(set(seq) for seq in paths))
        options=[cell(r,c) for r,c in sorted(shared)
                 if 0<=r<len(grid) and 0<=c<len(grid[-r-1]) and grid[-r-1][c].get('buildableType') in (1,3)]
        if options:
            yield target,options


def advice(level,grid,terrain,air):
    tips=[]
    if air:
        tips.append('有飞行单位引用，先核对航线与射程。'+link('guide','air','对空与位移'))
    if 'tile_hole' in terrain and not air:
        tips.append('存在地穴，检查可拉推目标与重量。'+link('guide','air','对空与位移'))
    if 'tile_infection' in terrain or (level.get('predefines') or {}).get('tokenCards'):
        tips.append('检查额外装置卡或地块影响。'+link('guide','terrain','改道与环境代价'))
    for target,options in choke_points(level,grid):
        tips.append(f"通向 {target} 的地面路线有共同部署候选 {'、'.join(options)}。检查能否阻挡、占格和禁放条件。"+link('guide','choke','堵口与交火'))
    return tips


def training_data(unit,skills,equips):
    """Public unlock tables only. Never include observed or user-supplied units."""
    phases=[]
    for phase in unit.get('phases') or []:
        frames=[]
        for frame in phase.get('attributesKeyFrames') or []:
            fields={k:frame['data'].get(k) for k in ('maxHp','atk','def','cost','blockCnt')}
            frames.append(dict(level=frame['level'],**fields))
        phases.append(dict(max=phase['maxLevel'],frames=frames))
    potential=[]
    for step in unit.get('potentialRanks') or []:
        match=re.fullmatch(r'部署费用-(\d+)',clean(step.get('description')))
        potential.append(int(match[1]) if match else 0)
    choices=[]
    for ref in unit.get('skills') or []:
        sid=ref.get('skillId')
        levels=[]
        gates=[ref.get('initialUnlockCond') or {}]
        gates.extend(item.get('unlockCond') or {} for item in unit.get('allSkillLvlup') or [])
        gates.extend(item.get('unlockCond') or {} for item in ref.get('specializeLevelUpData') or [])
        for n,skill in enumerate(skills.get(sid,{}).get('levels') or [],1):
            sp=skill.get('spData') or {}
            levels.append(dict(name=clean(skill.get('name')),cost=sp.get('spCost'),initial=sp.get('initSp'),
                               effect=render(skill.get('description'),skill.get('blackboard')),
                               duration=skill.get('duration'),activation=ACT.get(skill.get('skillType')),
                               charge=SP.get(sp.get('spType')),requires=gates[:n]))
        choices.append(dict(id=sid,levels=levels))
    return dict(name=unit['name'],branch=unit.get('subProfessionId'),profession=unit.get('profession'),
                position=unit.get('position'),tags=unit.get('tagList') or [],phases=phases,
                discounts=potential,skills=choices,modules={e['0']:e['1'] for e in equips if e.get('1')})


def make_stage(row,level,grid,names,enemies,source,strategies):
    key = row['stageId']
    diff = row.get('difficulty')
    lines = [f"{source} · {row.get('zoneId') or '未知区域'} · {row.get('levelId') or '无战斗关卡路径'}",
             clean(row.get('description')) or '关卡表未给出说明。']
    tags=[clean(row.get('description')),row.get('zoneId') or '']
    if key in strategies:
        lines+=['## 战前建议',strategies[key].replace('](../generated/','](../')]
        tags.append('有打法')
    armor=None
    if level:
        opts=level.get('options') or {}
        lines+=['## 基础环境','下列参数来自共享关卡文件，附加条件、局内效果和装置可改变有效值。']
        lines+=table(['初始费','费用上限','回费间隔/s','部署上限','目标耐久','推荐等级'],[[
            *[num(opts.get(k)) for k in ('initialCost','maxCost','costIncreaseTime','characterLimit','maxLifePoint')],
            row.get('dangerLevel') or '—']])
        if level.get('predefines'):
            pre=level['predefines']
            lines.append(f"预放干员 {pre['characterInsts']} · 预放装置或召唤物 {pre['tokenInsts']} · 额外装置卡 {pre['tokenCards']}")
        for rune in level.get('runes') or []:
            mask=rune.get('difficultyMask') or {}
            if mask.get('value') and (not diff or not mask['value'] & diff):
                continue
            lines.append(f"- 环境参数　{rune.get('key')}　{fmt(params(rune.get('blackboard')))}")
        wave,seen,total=wave_text(level,names)
        lines.append('## 敌人')
        known=set()
        stats=[]
        for ref in level.get('enemyDbRefs') or []:
            eid=ref.get('id')
            if not eid:
                continue
            known.add(eid)
            override=ref.get('overwrittenData') or {}
            name=names.get(eid,eid)
            if eid in names:
                seen.add(eid)
                tags += [name,eid]
                attrs={}
                rank=ref.get('level')
                for part in enemies[eid]:
                    if (part.get('level') or 0)>rank:
                        break
                    attrs.update({k:v for k,v in (part['data'].get('attributes') or {}).items() if v is not None})
                attrs.update({k:v for k,v in (override.get('attributes') or {}).items() if v is not None})
                defense=attrs.get('def')
                if defense and math.isfinite(defense) and (not armor or defense>armor['defense']):
                    armor=dict(name=name,defense=defense)
                stats.append([name,rank,*[num(attrs.get(k)) for k in ('maxHp','atk','def','magicResistance','moveSpeed')],
                              '有覆盖' if override else '基础'])
                name=link('enemy',eid,name)
                if enemies[eid][0]['data'].get('motion')==1:
                    tags.append('飞行')
                    name+=' · 飞行'
            lines.append(f"- {name}　Lv.{ref.get('level')}　{eid}"+(' · 关卡有覆盖，不能直接套用基础值' if override else ''))
        for eid in sorted(seen-known):
            lines.append('- '+link('enemy',eid,names[eid])+' · 只见于出怪动作')
        if not known and not seen:
            lines.append('未解出敌人引用，不能据此判定无敌人。')
        if stats:
            lines+=['按引用等级合并可解析的覆盖字段。未叠加词条、增益、难度和阶段变化。']
            lines+=table(['敌人','Lv','生命','攻击','防御','法抗','移速','来源'],stats)
    else:
        lines.append('## 数据缺口')
        lines.append('没有匹配到同版关卡文件。出怪、费用、目标耐久与路线未知，请勿用同名关卡补齐。')
        wave,seen,total=[],set(),None
    terrain={}
    if grid:
        text,terrain=grid_text(grid)
        lines+=text
        tags.extend(TILES.get(k,(k,''))[0] for k in terrain if k not in ('tile_wall','tile_road','tile_forbidden','tile_floor'))
        tips=advice(level or {},grid,terrain,'飞行' in tags)
        if tips:
            lines[2:2]=['## 读图提示（推断）',*['- '+tip for tip in tips]]
    lines+=wave
    return lines,seen,terrain,total,tags,armor


def write(path, data):
    path.parent.mkdir(exist_ok=True,parents=True)
    if not path.exists() or path.read_bytes()!=data.encode('utf8'):
        path.write_bytes(data.encode('utf8'))


def encode(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':'))


def build(raw, maps, out, shared=None):
    manifest=read(C.parent/'manifest.json')
    version=manifest['resource_data_version']
    sources={}
    def catalog(name):
        file=C/(name+'.json')
        sha=digest(file)
        if sha!=manifest['files']['catalogs/'+file.name]['sha256']:
            raise ValueError('目录表与版本清单不一致 '+file.name)
        sources[file.name]=sha
        return read(file)
    units=catalog('characters')
    skills=catalog('skills')
    equips=defaultdict(list)
    for equip in catalog('uniequip').values():
        equips[equip.get('10')].append(equip)
    enemies=catalog('enemy_database')
    book=catalog('enemy_names')
    handbook=catalog('enemy_handbook')
    packs=catalog('battle_equip')
    names={k:v[0]['data']['name'] or book.get(k,{}).get('name') or k for k,v in enemies.items()}
    stages=catalog('stage_enemy_usage')
    dats={}
    if raw:
        if digest(raw/'hot_update_list.json')!=manifest['resource_sources']['hot']['sha256'] or read(raw/'base_source.json')['manifestSha256']!=manifest['resource_sources']['base']['sha256']:
            raise ValueError('关卡资源版本与 game_data 不符')
        for folder in ['raw_base_current','raw_hot_local']:
            if not (raw/folder).is_dir():
                raise FileNotFoundError(raw/folder)
            dats.update({p.stem.lower():p for p in (raw/folder).glob('level_*.dat')})
    overview={}
    if maps:
        sources['map/overview.json']=digest(maps/'overview.json')
        for entry in read(maps/'overview.json').values():
            overview[entry['stageId']]=entry
    definitions=terms_from_raw(raw,sources)
    lib=Library(definitions,clean,version,shared)
    check_pins(lib.notes,sources,raw,shared)
    lib.characters(units,skills,equips,packs,render)
    enemy_info=lib.enemies(enemies,handbook,names,book)
    records=[]
    documents=[]
    planning=dict(version=version,operators={},stages={})
    report=Counter()
    issues=[]
    def add(kind,key,name,body,aliases=(),tags=(),**extra):
        record=dict(kind=kind,id=key,name=name,path=rel(kind,key),aliases=sorted(set(x for x in aliases if x and x!=name)),
                    keywords=' '.join(dict.fromkeys(x for x in tags if x)),**extra)
        head=f"# {doc_title(record)}\n\n{record.get('category',LABEL[kind])} · {key} · 静态表 {version}"
        text=head+'\n\n'
        last=''
        for line in body:
            if line:
                if last and last.startswith(('|','- ')) and line[0]!=last[0]:
                    text+='\n'
                text+=line.rstrip()+('\n' if line.startswith(('| ','|---','- ')) else '\n\n')
                last=line
        text=text.rstrip()+'\n'
        records.append(record)
        documents.append(text)
        report[kind]+=1

    strategies={}
    for p in sorted((HOME/'strategies').glob('*.md')):
        header,body=p.read_text(encoding='utf-8-sig').split('\n',1)
        if header.strip()=='<!-- resVersion '+version+' -->':
            strategies[p.stem]=body.strip()
        else:
            lib.review.append(dict(file=p.name,kind='stage',id=p.stem))
    for uid,unit in units.items():
        kind='operator' if uid.startswith('char_') else 'device'
        if kind=='operator':
            planning['operators'][uid]=training_data(unit,skills,equips.get(uid,[]))
        body,tags=role_text(unit,skills,equips,uid)
        add(kind,uid,unit.get('name') or uid,body,[unit.get('appellation'),unit.get('displayNumber')],tags)
    used=defaultdict(list)
    tiles=defaultdict(list)
    mechanism_pages=defaultdict(lambda: defaultdict(list))
    for key in sorted(stages.keys() | overview.keys()):
        info=overview.get(key)
        row=stages.get(key) or dict(info)
        source='关卡表' if key in stages else '仅地图索引身份'
        level_id=row.get('levelId') or ''
        code=row.get('code') or ''
        name=row.get('name') or key
        diff=row.get('difficulty')
        bad_identity=False
        if info and (info['levelId'].lower()!=level_id.lower() or (code and code!=info.get('code'))):
            issues.append([key,'地图身份不一致'])
            bad_identity=True
            info=None
        if info:
            level_id=info['levelId']
        path=dats.get(level_id.rsplit('/',1)[-1].lower())
        level=None
        metadata={}
        if path:
            level,_,_=parse_level_file(str(path))
            if level and level.get('levelId') and level['levelId'].lower() not in (path.stem.lower(),level_id.lower()):
                issues.append([key,'关卡文件内 ID 不符',level['levelId']])
                level=None
            if level and not level.get('mapData'):
                level=None
            if level:
                metadata['datSha256']=digest(path)
                metadata['datFile']=path.parent.name+'/'+path.name
            else:
                issues.append([key,'无有效关卡结构'])
        grid=grid_data(level) if level else []
        map_state='关卡解包' if grid else '未提供'
        if info:
            mp=maps/info['filename']
            if mp.resolve().parent!=maps.resolve():
                raise ValueError(info['filename'])
            mapped=read(mp)
            if any(mapped.get(k)!=info.get(k) for k in ('stageId','levelId','width','height','code')):
                issues.append([key,'地图文件身份不符'])
                bad_identity=True
                info=None
            else:
                other=mapped['tiles']
                def shape(g):
                    return [[(t.get('tileKey'),t.get('buildableType') or 0) for t in r]for r in g]
                if grid and shape(grid)!=shape(other):
                    map_state='地图冲突，禁用格号联动'
                    issues.append([key,'格子或部署标记冲突'])
                else:
                    map_state='双源格位一致' if grid else '仅 ArkLoop 地图'
                    if not grid:
                        grid=other
                    metadata['mapSha256']=digest(mp)
        if bad_identity:
            map_state='地图冲突，禁用格号联动'
        report[map_state]+=1
        if level:
            report['level']+=1
        if grid:
            report['grid']+=1
        label={1:'普通',2:'突袭',8:'难度 8'}.get(diff,'地图变体' if '#' in key else '难度未标明')
        body,ids,terrain,total,tags,armor=make_stage(row,level,grid,names,enemies,source,strategies)
        if '冲突' in map_state:
            body=[line for line in body if '地面路线有共同部署候选' not in line]
        body.insert(0,label+' · '+map_state)
        if code and key in stages:
            variants=[s for s in (row.get('hardStagedId'),row.get('mainStageId'),key.split('#')[0]) if s and s!=key and s in stages]
            if variants:
                body.insert(1,'同关变体　'+' · '.join(link('stage',s,s) for s in dict.fromkeys(variants)))
        entry=link('stage',key,f'{code} {name} / {label}')
        terms=[]
        for term,detail in dict.fromkeys(mechanisms(row.get('description'))):
            mechanism_pages[term][detail].append((key,entry))
            terms.append(link('guide',mechanism_id(term),term))
        if terms:
            body.insert(2,'查相同机制　'+' · '.join(dict.fromkeys(terms)))
        for eid in sorted(ids):
            used[eid].append(entry)
        for tile in terrain:
            tiles[tile].append(entry)
        if key in strategies:
            report['strategy']+=1
        opts=(level or {}).get('options') or {}
        planning['stages'][key]=dict(
            initial=opts.get('initialCost'),limit=opts.get('characterLimit'),armor=armor,
            air=sorted(names[e] for e in ids if enemies[e][0]['data'].get('motion')==1),
            ground=any(enemies[e][0]['data'].get('motion')!=1 for e in ids),
            crowd=any(x['actionType']['name']=='SPAWN' and (x.get('count') or 0)>=3
                      for w in (level or {}).get('waves') or [] for f in w.get('fragments') or []
                      for x in f.get('actions') or []),
            chokes=dict(choke_points(level,grid)) if level and map_state=='双源格位一致' else {},
            goals=len(terrain.get('tile_end',[])),description=clean(row.get('description')),
            terrain=sorted(terrain),danger=row.get('dangerLevel'))
        facts=stage_data(row,level,terrain,ids,enemy_info,'冲突' in map_state,clean,loc)
        facts.update(source=source,**metadata)
        if key in strategies:
            facts['strategyNote']=dict(source='strategies/'+key+'.md',text=strategies[key])
        lib.add('stage',key,name,facts,[('stage_enemy_usage.description',row.get('description')),
                ('strategyNote',strategies.get(key)),
                *(('level.runes',r.get('key')) for r in facts['runes'] or [])],
                code=code,difficulty=diff,levelId=level_id,mapStatus=map_state,
                width=len(grid[0]) if grid else None,height=len(grid) if grid else None,
                hasLevel=bool(level),spawnCount=total,enemyIds=sorted(ids))
        add('stage',key,name,body,tags=[label,*tags],code=code,difficulty=diff,levelId=level_id,
            width=len(grid[0]) if grid else None,height=len(grid) if grid else None,
            mapStatus=map_state,hasLevel=bool(level),hasStrategy=key in strategies,
            spawnCount=total,enemyIds=sorted(ids),**metadata)
    for key,rows in enemies.items():
        hand=book.get(key,{})
        body,traits=enemy_text(rows,hand)
        abilities=enemy_info[key]['abilities']
        if abilities:
            body+=['## 图鉴机制',*['- '+x for x in abilities]]
            traits+=abilities
        alias=hand.get('name')
        if alias and alias!=names[key]:
            body.insert(0,'图鉴别名　'+alias)
        if used[key]:
            body+=['## 关卡引用','包含敌人引用或出怪动作，不保证每次都会出现。',*['- '+x for x in used[key]]]
        add('enemy',key,names[key],body,[alias],traits,code=hand.get('code') or '')
    for tile in sorted(set(tiles) | TILES.keys()):
        refs=tiles[tile]
        name,tip=TILES.get(tile,(tile,'该地块尚无人工机制注释。请查关卡说明与关联装置。'))
        listed=['- '+r for r in refs] or ['本次构建没有可用的地图引用。']
        add('tile',tile,name,[tip,'## 关联关卡',*listed])
        lib.add('tile',tile,name,dict(source='map + static notes',note=tip,
                stageIds=[r['id'] for r in records if r['kind']=='stage' and tile in planning['stages'][r['id']]['terrain']]),
                [('note',tip)])
    for f in sorted((HOME/'guides').glob('*.md')):
        title,body=f.read_text(encoding='utf8').split('\n',1)
        add('guide',f.stem,title.lstrip('# '),[body.replace('](../generated/','](../')],tags=[clean(body)],category='战术')
        lib.add('guide',f.stem,title.lstrip('# '),dict(source='guides/'+f.name,note=body),[('note',body)])
    for term,variants in sorted(mechanism_pages.items()):
        body=['按关卡说明中标记的名称归并。相同名称可能有不同效果，先核对当前关卡所属段落。']
        for i,(detail,refs) in enumerate(variants.items(),1):
            body.extend([f'## 说明 {i} · {len(refs)} 条关卡记录',detail or '请查原关卡说明。'])
            for key,ref in sorted(refs,key=lambda pair:pair[0] not in strategies):
                body.append('- '+ref+(' · 有战术笔记' if key in strategies else ''))
        add('guide',mechanism_id(term),term,body,tags=['环境','机制',*variants],category='机制')
        lib.add('guide',mechanism_id(term),term,dict(source='stage_enemy_usage.description',
                variants=[dict(effect=t,stageIds=[k for k,_ in refs]) for t,refs in variants.items()]),
                [('stage_enemy_usage.description',t) for t in variants])
    for tid,term in definitions.items():
        definition=clean(term['text'])
        lib.add('term',tid,term['name'],dict(definition=definition,source=term['source'],raw=term['text']),
                [('gamedata_const',term['text'])])
        add('guide',tid,term['name'],[definition],tags=['术语',definition],category='游戏内术语')
    report['mechanisms']=len(mechanism_pages)
    report['terms']=len(definitions)
    report['tactics']=report['guide']-report['mechanisms']-len(definitions)
    if not raw:
        for target in list(lib.notes):
            if target[0]=='term':
                lib.review.append(dict(kind='term',id=target[1],reason='no_raw'))
                del lib.notes[target]
    if lib.notes:
        raise ValueError('补充证据找不到对应实体 '+str(list(lib.notes)))
    paths={r['path'].casefold() for r in records}
    if len(paths)!=len(records):
        raise ValueError('生成文件名冲突')
    for row,md in zip(records,documents):
        for target in re.findall(r'\]\(\.\./([^()]+\.md)\)',md):
            if target.casefold() not in paths:
                raise ValueError((row['id'],target))
    index=dict(schema=SCHEMA,version=version,client=manifest['pc_game_version'],counts=report,sources=sources,records=records)
    print('写入',dict(report),'待核对',len(issues),flush=True)
    for r,md in zip(records,documents):
        write(out/r['path'],md)
    write(out/'index.json',encode(index))
    write(out/'coverage.json',json.dumps(dict(counts=report,issues=issues,version=version,sources=sources),ensure_ascii=False,indent=2))
    write(out/'planning.json',encode(planning))
    lib.save(out/'reference.sqlite',manifest,sources,
             dict(raw=str(raw.resolve()) if raw else None,maps=str(maps.resolve()) if maps else None,
                  emulatorKnowledge=str(shared.resolve()) if shared else None))


def refresh_inputs(raw,maps,out,shared=None):
    path=out/'reference.sqlite'
    if not path.exists():
        raise ValueError('首次构建请指定 --raw 与 --maps')
    with closing(connect(path)) as db:
        previous=metadata(db)['inputs']
    if previous['maps'] and not maps:
        maps=Path(previous['maps'])
    if previous.get('emulatorKnowledge') and not shared:
        shared=Path(previous['emulatorKnowledge'])
    if previous['raw'] and not raw:
        wanted=read(C.parent/'manifest.json')['resource_sources']
        folders=[Path(previous['raw']),*sorted((ROOT/'.cache').glob('game_resources_*'),reverse=True)]
        for folder in folders:
            hot=folder/'hot_update_list.json'
            base=folder/'base_source.json'
            if (hot.is_file() and base.is_file() and digest(hot)==wanted['hot']['sha256']
                    and read(base)['manifestSha256']==wanted['base']['sha256']):
                raw=folder
                break
        if not raw:
            raise ValueError('未找到同版解包，保留原索引。请用 --raw 显式指定')
    return raw,maps,shared


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw',type=Path,help='含 raw_base_current 和 raw_hot_local 的同版解包根目录')
    parser.add_argument('--maps',type=Path,help='ArkLoop 的 resource/map')
    parser.add_argument('--emulator-knowledge',type=Path,help='只读导入模拟器 evidence/knowledge/*.json')
    parser.add_argument('--refresh',action='store_true',help='沿用来源并按清单匹配本地新解包')
    args=parser.parse_args()
    if args.refresh:
        args.raw,args.maps,args.emulator_knowledge=refresh_inputs(args.raw,args.maps,OUT,args.emulator_knowledge)
    elif (OUT/'reference.sqlite').exists() and (not args.raw or not args.maps):
        parser.error('已有索引请使用 --refresh，防止误降为不完整数据')
    build(args.raw,args.maps,OUT,args.emulator_knowledge)
