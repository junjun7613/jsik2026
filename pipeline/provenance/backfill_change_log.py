#!/usr/bin/env python3
"""既存の validated_career_graphs に変更記録（changes）を後から付ける.

仕様: docs/CHANGE_LOG_SPEC.md §6

change_log.py を入れる前の activity は「どの項目を作ったか」（generated_fields）しか
持たない。今ある記録から分かる範囲で、各 activity の changes を組み立てる。

組み立て方（現在の状態から新しい activity の順に巻き戻しながら決める）:

  extract                     作成。changes は空、creation: true
  value_history がある        上書きされた値 → その値を置き換えた activity の replace。
                              値を置き換えた・作った activity が activities に残って
                              いなければ restored: true で復元する
  reextract_relationships     snapshots の関係リスト → person_relationships の replace
  restore_community_relationships
                              末尾に戻した関係（generated_by_activity 付き）を除いた
                              リスト → person_relationships の replace
  classify_social_status      career_path へ移した項目（position_description が
                              "Migrated from social_status" で始まる）を除いたリスト
                              → career_path の replace
  enrich_* / classify_*       generated_fields の型に合う、その時点で存在するキー
                              → add。同じ type が複数あるときは最も古い activity に付ける
                              （どの実行が先に付けたかの記録はないため）
  上記で決まらないもの         schema_fix など。changes を付けず changes_complete: false
                              （RDF では版を作らない）

推定で組み立てた changes には changes_inferred: true を付ける。
既に changes を持つ activity があるレコードは触らない（2 回実行しても同じ）。
value_history と snapshots は消さずに残す（RDF 生成はもう読まない）。

別の修正（--run-times）:
  規則ベースの分類は、activity_id を実行開始の時刻から作る一方、timestamp には
  レコードを処理した時刻を入れていた（2026-12-05 まで）。同じ activity が碑文ごとに
  別の日時を持ち、RDF で一つの解釈行為に日時がいくつも付くので、activity_id に
  時刻を含む activity の timestamp をその時刻にそろえる（change_log.run_timestamp）。

usage:
    python3 backfill_change_log.py                 # dry-run（集計のみ）
    python3 backfill_change_log.py --apply
    python3 backfill_change_log.py --run-times [--apply]
    python3 backfill_change_log.py --edcs EDCS-17701284   # 1 碑文の結果を表示
"""
import argparse
import collections
import copy
import json
import os
import re
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import change_log as cl  # noqa: E402

DEFAULT_CORPUS = SCRIPT_DIR / 'validated_career_graphs' / 'claude'

# 型から add を推定する activity。enrich_* はすべて含む。
ADD_TYPES_PREFIX = ('enrich_',)
ADD_TYPES = {'classify_position', 'classify_social_status', 'classify_object_category',
             'classify_object_category_llm'}
MIGRATED_PREFIX = 'Migrated from social_status'

# 'person/2.career_path[0].position_tier' → 'persons[2].career_path[0].position_tier'
_HIST = re.compile(r'^(person|community)/(\d+)\.(.+)$')


def history_to_path(p: str) -> str | None:
    m = _HIST.match(p or '')
    if not m:
        return None
    kind = 'persons' if m.group(1) == 'person' else 'communities'
    return f'{kind}[{m.group(2)}].{m.group(3)}'


def key_paths(obj, tokens=()):
    """dict のキーと list の要素を指すすべてのパス（記録の対象外のキーは除く）。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not tokens and k in cl.EXCLUDED_TOP_KEYS:
                continue
            if not isinstance(k, str):
                continue
            t = tokens + (k,)
            yield cl.format_path(list(t))
            yield from key_paths(v, t)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from key_paths(v, tokens + (i,))


def exact_template(path: str, template: str) -> bool:
    """パスの型の末尾が template と一致する（祖先ではなく、そのキー自体）。"""
    segs = cl.template_of(path).split('.')
    tsegs = template.split('.')
    return len(segs) >= len(tsegs) and segs[-len(tsegs):] == tsegs


def is_add_type(t: str) -> bool:
    return t in ADD_TYPES or t.startswith(ADD_TYPES_PREFIX)


def guess_type(activity_id: str) -> str:
    for t in sorted(ADD_TYPES | {'reextract_relationships', 'schema_fix'}, key=len, reverse=True):
        if activity_id.startswith(t):
            return t
    return activity_id.split('-')[0]


def restore_missing_acts(record, stats):
    """value_history が参照するが activities にない activity を復元する。"""
    prov = record['_provenance']
    acts = prov['activities']
    have = {a.get('activity_id') for a in acts}
    restored = {}
    for e in prov.get('value_history') or []:
        for key, ts_key in (('generated_by', 'generated_at'), ('superseded_by', 'superseded_at')):
            aid = e.get(key)
            if not aid or aid in have:
                continue
            a = restored.setdefault(aid, {
                'activity_id': aid,
                'script': guess_type(aid) + '.py',
                'type': guess_type(aid),
                'timestamp': e.get(ts_key) or '',
                'generated_fields': [],
                'restored': True,
                'restored_from': 'value_history',
            })
            if e.get('field') and e['field'] not in a['generated_fields']:
                a['generated_fields'].append(e['field'])
            if e.get(ts_key) and e[ts_key] < a['timestamp']:
                a['timestamp'] = e[ts_key]
    for a in restored.values():
        # 復元した activity が作った項目は、同じ type の残っている activity と同じとみなす
        for b in acts:
            if b.get('type') == a['type']:
                for f in b.get('generated_fields') or []:
                    if f not in a['generated_fields']:
                        a['generated_fields'].append(f)
        acts.append(a)
        stats['activity_restored'] += 1
    return len(restored)


def explicit_replaces(record, act, working):
    """記録から分かる置き換え（add の推定より優先する）。"""
    prov = record['_provenance']
    aid, t = act.get('activity_id'), act.get('type')
    rep = {}
    for e in prov.get('value_history') or []:
        if e.get('superseded_by') == aid:
            p = history_to_path(e.get('path'))
            if p and cl.has_path(working, p):
                rep[p] = copy.deepcopy(e.get('value'))
    if t == 'reextract_relationships':
        snap = next((s for s in reversed(prov.get('snapshots') or [])
                     if s.get('field') == 'person_relationships'), None)
        if snap is None:
            return None
        for key in ('person_relationships', 'relationships'):
            if key in working:
                rep[key] = copy.deepcopy(snap.get('value') or [])
    elif t == 'restore_community_relationships':
        for key in ('person_relationships', 'relationships'):
            if key in working:
                rep[key] = [r for r in working[key] if not r.get('generated_by_activity')]
    elif t == 'classify_social_status' and act.get('migrated_entries'):
        for pi, p in enumerate(working.get('persons') or []):
            cp = p.get('career_path')
            if not isinstance(cp, list):
                continue
            kept = [c for c in cp if not (isinstance(c, dict) and str(
                c.get('position_description') or '').startswith(MIGRATED_PREFIX))]
            if len(kept) != len(cp):
                rep[f'persons[{pi}].career_path'] = kept
                if not kept and p.get('has_career'):
                    rep[f'persons[{pi}].has_career'] = False
    return rep


def build_changes(record, stats):
    """新しい activity から順に changes を決めて付ける。"""
    acts = cl.ordered_activities(record)
    working = cl.snapshot(record)
    # add を推定するのは各 type の最も古い activity だけ
    first_of_type = {}
    for a in acts:
        first_of_type.setdefault(a.get('type'), a.get('activity_id'))

    for act in reversed(acts):
        t = act.get('type') or ''
        if t == 'extract' or act.get('creation'):
            act['creation'] = True
            act['changes'] = {'add': [], 'replace': {}, 'remove': {}}
            act['after_fp'] = cl.after_fingerprint(working, act['changes'])
            stats['creation'] += 1
            continue

        rep = explicit_replaces(record, act, working)
        if rep is None:
            act['changes_complete'] = False
            stats[f'incomplete:{t}'] += 1
            continue

        adds = []
        if is_add_type(t) and first_of_type.get(t) == act.get('activity_id'):
            templates = act.get('generated_fields') or []
            for p in key_paths(working):
                if any(exact_template(p, tm) for tm in templates) and \
                        not any(cl.touches(p, r) for r in rep):
                    adds.append(p)
            # 祖先がすでに add されている子孫は含めない（祖先ごと消える）
            adds = [p for p in adds if not any(
                q != p and cl.touches(p, q) and len(q) < len(p) for q in adds)]

        if not rep and not adds:
            if is_add_type(t) or act.get('restored'):
                # 記録の上では何も変えていない（同じ type の古い実行に帰属させた）
                act['changes'] = {'add': [], 'replace': {}, 'remove': {}}
                act['after_fp'] = cl.after_fingerprint(working, act['changes'])
                act['changes_inferred'] = True
                stats[f'empty:{t}'] += 1
            else:
                act['changes_complete'] = False
                stats[f'incomplete:{t}'] += 1
            continue

        ch = {'add': sorted(adds), 'replace': rep, 'remove': {}}
        act['changes'] = ch
        act['after_fp'] = cl.after_fingerprint(working, ch)
        act['changes_inferred'] = True
        try:
            cl.undo(working, ch)
        except (KeyError, IndexError) as e:
            raise RuntimeError(f'{record.get("edcs_id")} {act.get("activity_id")}: {e}')
        stats[f'inferred:{t}'] += 1
        stats['changes_add'] += len(adds)
        stats['changes_replace'] += len(rep)


def backfill_record(record, stats) -> bool:
    prov = record.get('_provenance')
    if not prov or not prov.get('activities'):
        stats['no_activities'] += 1
        return False
    if any('changes' in a or a.get('changes_complete') is False for a in prov['activities']):
        stats['already'] += 1
        return False
    restore_missing_acts(record, stats)
    build_changes(record, stats)
    # 組み立てた記録で巻き戻しが整合することを確かめる
    t = cl.reconstruct(record)
    if t.broken_at is not None:
        raise RuntimeError(f'{record.get("edcs_id")}: 整合しない（{t.broken_at}）')
    stats['records'] += 1
    return True


def fix_run_times(record, stats) -> bool:
    """同じ実行の activity の timestamp を activity_id の時刻にそろえる。"""
    changed = False
    for a in (record.get('_provenance') or {}).get('activities') or []:
        rt = cl.run_timestamp(a.get('activity_id'))
        if rt and a.get('timestamp') and a['timestamp'] != rt:
            stats[f'run_time:{a.get("type")}'] += 1
            a['timestamp'] = rt
            changed = True
    if changed:
        t = cl.reconstruct(record)
        if t.broken_at is not None:
            raise RuntimeError(f'{record.get("edcs_id")}: 時刻をそろえた後に整合しない（{t.broken_at}）')
        stats['records'] += 1
    return changed


def write_atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.tmp_', suffix='.json')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--corpus', default=str(DEFAULT_CORPUS))
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--edcs', help='この碑文の結果だけ表示する（書き込まない）')
    ap.add_argument('--report', help='集計を JSON で書き出す')
    ap.add_argument('--run-times', action='store_true',
                    help='同じ実行の activity の timestamp を activity_id の時刻にそろえる')
    args = ap.parse_args()

    stats = collections.Counter()
    size_before = size_after = 0
    files = sorted(Path(args.corpus).glob('**/*_career.json'))
    for path in files:
        data = json.loads(path.read_text(encoding='utf-8'))
        if args.edcs:
            for r in data:
                if r.get('edcs_id') == args.edcs:
                    backfill_record(r, stats)
                    for a in cl.ordered_activities(r):
                        keep = {k: a[k] for k in ('activity_id', 'timestamp', 'creation', 'restored',
                                                  'changes_complete', 'changes') if k in a}
                        print(json.dumps(keep, ensure_ascii=False)[:600])
                    return 0
            continue
        changed = False
        for r in data:
            size_before += len(json.dumps(r.get('_provenance'), ensure_ascii=False))
            if (fix_run_times(r, stats) if args.run_times else backfill_record(r, stats)):
                changed = True
            size_after += len(json.dumps(r.get('_provenance'), ensure_ascii=False))
        if changed and args.apply:
            write_atomic(path, data)

    if args.edcs:
        print(f'{args.edcs} が見つかりません')
        return 1
    print('=== APPLIED ===' if args.apply else '=== DRY-RUN（書き込みなし）===')
    print(f'files: {len(files)}  _provenance: {size_before/1e6:.1f}MB → {size_after/1e6:.1f}MB')
    for k, v in sorted(stats.items()):
        print(f'{v:9d}  {k}')
    if args.report:
        Path(args.report).write_text(json.dumps(dict(stats), ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
