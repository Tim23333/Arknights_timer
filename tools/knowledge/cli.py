"""Read-only, offline lookup with optional request-scoped roster analysis."""
import argparse
from contextlib import closing
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / 'docs' / 'knowledge'
OUT = HOME / 'generated'
SCHEMA = 'ark-kb/v1'
KINDS = ('stage', 'operator', 'enemy', 'device', 'tile', 'guide')


def norm(s):
    return unicodedata.normalize('NFKC', str(s or '')).strip().casefold()


def select(rows, kind, query):
    q = norm(query)
    pool = [r for r in rows if r['kind'] == kind]
    exact = [r for r in pool if norm(r['id']) == q]
    if exact:
        return exact
    hits = [r for r in pool if q in map(norm, (r['name'], r.get('code'), *r['aliases']))]
    if kind == 'stage' and len(hits) > 1:
        ordinary = [r for r in hits if r.get('difficulty') == 1]
        if len(ordinary) == 1 and all(r['levelId'].lower() == ordinary[0]['levelId'].lower() for r in hits):
            return ordinary
    return hits


def search(rows, query, limit):
    words = norm(query).split()
    def score(r):
        names = list(map(norm, (r['name'], r['id'], r.get('code'), *r['aliases'])))
        content = ' '.join(names + [norm(r['keywords'])])
        if not all(s in content for s in words):
            return 9
        return (0 if norm(query) in names else 1 if norm(query) in ' '.join(names) else 2)
    found = [(score(r), i, r) for i, r in enumerate(rows)]
    return [r for rank, _, r in sorted(found) if rank < 9][:limit]


def analyze(stage, version, path, allow_support):
    # Only the explicit input travels to the local child process via stdin.
    data = sys.stdin.buffer.read() if path == '-' else Path(path).read_bytes()
    request = dict(stage=stage, version=version, roster=data.decode('utf-8-sig'),
                   allowSupport=allow_support)
    child = subprocess.run(
        ['node', str(Path(__file__).with_name('plan.cjs'))],
        input=json.dumps(request, ensure_ascii=False), capture_output=True,
        encoding='utf-8', timeout=20,
    )
    if child.returncode:
        raise ValueError(child.stderr.strip())
    return json.loads(child.stdout)


def main():
    parser = argparse.ArgumentParser(description='明日方舟战术资料检索，不连接客户端')
    parser.add_argument('kind', choices=(*KINDS, 'search'))
    parser.add_argument('query')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--roster', metavar='FILE', help='仅 stage 使用。本次练度文件，- 表示标准输入')
    parser.add_argument('--allow-support', action='store_true', help='允许名单内明确标记的助战')
    parser.add_argument('--limit', type=int, default=20, choices=range(1, 101), metavar='1..100')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    if args.roster is not None and args.kind != 'stage':
        parser.error('--roster 仅适用于关卡分析')
    if args.allow_support and args.roster is None:
        parser.error('允许助战时必须提供本次名单')
    if not args.query.strip() or not (OUT / 'index.json').exists():
        print('需要非空查询和本地索引。请先运行 tools/knowledge/build.py。', file=sys.stderr)
        return 2
    from reference import DB, connect, current, find, metadata
    if not DB.is_file():
        print('缺少结构化资料，请先运行 tools/knowledge/build.py。',file=sys.stderr)
        return 2
    index = json.loads((OUT / 'index.json').read_text(encoding='utf8'))
    with closing(connect()) as db:
        meta = metadata(db)
        if not current(meta,index['version']) or index['sources'] != meta['sources']:
            print('资料与清单不一致，请执行 tools/knowledge/build.py --refresh。',file=sys.stderr)
            return 2
        evidence = find(db,args.query,None,args.limit*4,0)['results'] if args.kind=='search' else []
    rows = index['records']
    multiple = args.kind == 'search'
    found = search(rows, args.query, args.limit) if multiple else select(rows, args.kind, args.query)
    if multiple:
        choices = {(r['kind'],r['id']):r for r in rows}
        matches = {(r['kind'],r['id']):r for r in found}
        for hit in evidence:
            key = (hit['kind'],hit['id'])
            if key in choices:
                matches[key] = dict(choices[key],evidence=hit['evidence'])
        found = list(matches.values())[:args.limit]
    if not found or (not multiple and len(found) != 1):
        print('未找到，试用 search 查关键词。' if not found else '同名条目，请改用 ID。', file=sys.stderr)
        for r in found[:20]:
            print(r['id'], r['name'], r.get('code', ''), file=sys.stderr)
        return 3
    base = dict(schema=SCHEMA, version=index['version'])
    if multiple:
        result = dict(base, kind='search', results=found)
        output = '\n'.join(f"{r['kind']}\t{r['id']}\t{r.get('code', '')} {r['name']}" for r in found)
    else:
        record = found[0]
        path = (OUT / record['path']).resolve()
        if not path.is_relative_to(OUT.resolve()) or path.suffix != '.md':
            raise ValueError('无效的资料路径')
        output = path.read_text(encoding='utf8')
        links = [str((path.parent / rel).resolve().relative_to(HOME.resolve()).as_posix())
                 for rel in dict.fromkeys(re.findall(r'\]\(([^()]+\.md)\)', output))]
        result = dict(base, **record, markdown=output, links=links)
        if args.roster is not None:
            try:
                analysis = analyze(record, index['version'], args.roster, args.allow_support)
            except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                print(f'练度分析失败：{error}', file=sys.stderr)
                return 4
            result['analysis'] = analysis
            output = analysis['markdown'] + '\n\n' + output
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
