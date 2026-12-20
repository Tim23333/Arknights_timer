"""Machine-facing, read-only queries against one local static-data snapshot."""
import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import sys
import zlib
from pathlib import Path

from cli import HOME, OUT, ROOT, norm, select

DB = OUT / 'reference.sqlite'
MANIFEST = ROOT / 'game_data' / 'manifest.json'
# Bump when extraction semantics change. Comparing records across formats
# would report parser edits as game balance updates.
FORMAT = 2
BASIS = ('解包','PRTS','自行模拟','实际测试','推断')
KINDS = ('operator', 'device', 'skill', 'module', 'enemy', 'stage', 'tile', 'term', 'guide')


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def signature(shared=None):
    files = [MANIFEST, *sorted(HOME.glob('guides/*.md')), *sorted(HOME.glob('strategies/*.md')),
             *sorted(HOME.glob('evidence/*.json'))]
    result = {p.relative_to(ROOT).as_posix(): sha(p) for p in files}
    if shared:
        for path in sorted(Path(shared).glob('*.json')):
            result['Ark_emulator/evidence/knowledge/'+path.name] = sha(path)
    return result


def connect(path=DB):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)


def metadata(db):
    return json.loads(db.execute('SELECT data FROM metadata').fetchone()[0])


def current(meta, expected=None):
    return (meta.get('format') == FORMAT and meta['signature'] == signature(meta['inputs'].get('emulatorKnowledge'))
            and (expected is None or meta['version'] == expected))


def changes(old, new):
    return [dict(kind=k, id=i, name=(new.get((k,i)) or old[k,i])[0],
                 change='added' if (k,i) not in old else 'removed' if (k,i) not in new else 'modified')
            for k,i in sorted(old.keys() | new.keys()) if old.get((k,i)) != new.get((k,i))]


def fingerprints(db):
    return {(k,i):(name,h) for k,i,name,h in db.execute('SELECT kind,id,name,hash FROM facts')}


def lookup(db, kind, query):
    matches = [json.loads(row[0]) for row in db.execute(
        'SELECT identity FROM facts WHERE kind=? AND (key=? OR instr(names,?)>0)',
        (kind,norm(query),'\n'+norm(query)+'\n'))]
    hits = select(matches,kind,query)
    if len(hits) != 1:
        raise ValueError('未找到或名称不唯一，请查 find 后指定 ID。候选 '+str([h['id'] for h in hits][:20]))
    rec = hits[0]
    data, digest = db.execute('SELECT payload,hash FROM facts WHERE kind=? AND id=?',
                              (kind,rec['id'])).fetchone()
    return dict(**rec, sha256=digest, facts=json.loads(zlib.decompress(data)))


def provenance(origin):
    if origin.startswith('supplement.'):
        return origin.split('.',1)[1]
    if origin in ('note','strategyNote'):
        return '推断'
    return '索引' if origin=='identity' else '解包'


def evidence(db, query, scope, basis, limit, offset):
    conditions, params = [], []
    for column, value in [('kind',scope),('basis',basis)]:
        if value:
            conditions.append(column+'=?')
            params.append(value)
    for word in norm(query).split():
        conditions.append('instr(needle,?)>0')
        params.append(word)
    where = ' WHERE '+' AND '.join(conditions) if conditions else ''
    counts = dict(db.execute('SELECT basis,count(*) FROM claims'+where+' GROUP BY basis',params))
    rows = db.execute('SELECT data FROM claims'+where+' ORDER BY topic,kind,id,rowid LIMIT ? OFFSET ?',
                      [*params,limit,offset])
    return dict(total=sum(counts.values()),byBasis=counts,offset=offset,results=[json.loads(r[0]) for r in rows])


def find(db, query, scope, limit, offset, tagged=False):
    words = norm(query).split()
    conditions = ['instr(needle,?)>0' for _ in words]
    params = list(words)
    if scope:
        conditions.append('kind=?')
        params.append(scope)
    if tagged:
        conditions.append('instr(tags,?)>0')
        params.append('\n'+norm(query)+'\n')
    sql = ('SELECT kind,id,name,origin,text,tags FROM evidence WHERE '+
           ' AND '.join(conditions)+' ORDER BY (name=? OR id=?) DESC, kind,id,rowid')
    rows = db.execute(sql,[*params,query,query])
    hits = {}
    for kind,key,name,origin,text,tags in rows:
        hit = hits.setdefault((kind,key),dict(kind=kind,id=key,name=name,evidence=[]))
        if len(hit['evidence']) < 3:
            hit['evidence'].append(dict(source=origin,basis=provenance(origin),text=text,termIds=tags.strip().split()))
    return dict(total=len(hits),offset=offset,results=list(hits.values())[offset:offset+limit])


def run(db, args):
    meta = metadata(db)
    ok = current(meta,args.version)
    head = dict(schema='ark-reference/v1',version=meta['version'],client=meta['client'],
                current=ok,kind=args.kind)
    if args.kind == 'status':
        return dict(head,format=meta.get('format'),counts=meta['counts'],sources=meta['sources'],inputs=meta['inputs'],
                    baseline=meta.get('baseline'),evidenceCounts=meta.get('evidenceCounts',{}),
                    previousVersion=meta['previousVersion'],changeCount=len(meta['changes']),
                    missingTerms=meta['missingTerms'],review=meta.get('review',[]))
    if not ok:
        raise ValueError('本地清单、笔记或指定资源版本与索引不一致，请核实版本并执行 build.py --refresh')
    if args.kind == 'evidence':
        return dict(head,**evidence(db,args.query,args.scope,args.basis,args.limit,args.offset))
    if args.kind == 'changes':
        items = [c for c in meta['changes'] if not args.scope or c['kind']==args.scope]
        return dict(head,previousVersion=meta['previousVersion'],baseline=meta.get('baseline'),total=len(items),
                    results=items[args.offset:args.offset+args.limit])
    if not args.query or not args.query.strip():
        raise ValueError('缺少关键字或 ID')
    if args.kind == 'find':
        return dict(head,**find(db,args.query,args.scope,args.limit,args.offset,args.tagged))
    result = lookup(db,args.kind,args.query)
    facts = result['facts']
    if args.rank is not None:
        if args.kind not in ('skill','enemy'):
            raise ValueError('--rank 仅支持 skill 和 enemy')
        levels = [x for x in facts['levels'] if x['level']==args.rank]
        if not levels:
            raise ValueError('无此等级')
        facts['levels'] = levels
        if 'supplements' in facts:
            facts['supplements'] = [x for x in facts['supplements']
                                    if 'ranks' not in x or args.rank in x['ranks']]
    refs = facts.get('termIds',[])
    if args.fields:
        keys = args.fields.split(',')
        missing = set(keys)-facts.keys()
        if missing:
            raise ValueError('字段不存在，可选 '+','.join(facts))
        result['facts'] = {k:facts[k] for k in keys}
    if args.kind == 'term':
        result['mentions'] = find(db,result['id'],args.scope,args.limit,args.offset,True)
    elif refs and not args.fields:
        result['definitions'] = {key:lookup(db,'term',key)['facts']['definition']
                                 for key in refs if key not in meta['missingTerms']}
    return {**head,**result}


def main():
    sys.stdout.reconfigure(encoding='utf8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind',choices=(*KINDS,'status','changes','find','evidence'))
    parser.add_argument('query',nargs='?')
    parser.add_argument('--scope',choices=KINDS)
    parser.add_argument('--basis',choices=BASIS,help='evidence 来源类别')
    parser.add_argument('--limit',type=int,default=8,choices=range(1,101),metavar='1..100')
    parser.add_argument('--offset',type=int,default=0)
    parser.add_argument('--rank',type=int)
    parser.add_argument('--fields',help='只返回指定字段，以英文逗号分隔')
    parser.add_argument('--version',help='要求资源版本完全一致')
    parser.add_argument('--tagged',action='store_true',help='find 只查明确标记的术语 ID')
    args = parser.parse_args()
    if args.basis and args.kind!='evidence':
        parser.error('--basis 仅适用于 evidence')
    if args.offset<0 or (args.tagged and args.kind!='find'):
        parser.error('检查 --offset 或 --tagged')
    try:
        if not DB.is_file():
            raise ValueError('尚未生成本地库，请执行 build.py')
        with closing(connect()) as db:
            result = run(db,args)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(',',':')))
        return 0 if result['current'] else 2
    except (ValueError, OSError, sqlite3.Error) as e:
        print(json.dumps(dict(error=str(e)),ensure_ascii=False))
        return 2


if __name__ == '__main__':
    sys.exit(main())
