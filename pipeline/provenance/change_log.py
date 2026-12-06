"""
変更記録（change log）: 各処理が変えた箇所と変える前の値を activity に記録し、
そこから任意の処理の直後の状態を復元する。

仕様: docs/CHANGE_LOG_SPEC.md

記録する側:
    before = snapshot(record)                 # 処理の前に呼ぶ
    ...                                       # 処理本体が record を書き換える
    commit(record, before, activity)          # 前後を比べて changes を作り、追記する

    with recorded_act(record, activity):      # 上の 3 行をまとめた形
        ...

一度に複数の activity の分を書き換える処理（enrich は 1 碑文に 7 種類の
補完をまとめて行う）は commit_grouped() で、変更をパスの型で振り分ける。

読む側:
    timeline = reconstruct(record)
    timeline.acts            時刻順の activity
    timeline.state_after(i)  i 番目の activity の直後の状態（復元できなければ None）

パス記法は docs/EDIT_DIFF_SPEC.md §3 と同じ: persons[2].career_path[0].position_tier
"""

import copy
import hashlib
import json
import re
from contextlib import contextmanager

# 記録の対象外。_provenance は記録そのもの、original_data は EDCS の史料情報で
# 解釈ではない（RDF でも版を持たない史料物理層に出る）。
EXCLUDED_TOP_KEYS = frozenset({'_provenance', 'original_data'})

_IDENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_TOKEN = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]|\.')
_ABSENT = '__absent__'


# ── パス ──────────────────────────────────────────────────────────────────────

def parse_path(path: str) -> list:
    """'persons[2].career_path[0].x' → ['persons', 2, 'career_path', 0, 'x']"""
    tokens, pos = [], 0
    while pos < len(path):
        m = _TOKEN.match(path, pos)
        if not m:
            raise ValueError(f'パスを解釈できません: {path!r}')
        if m.group(1):
            tokens.append(m.group(1))
        elif m.group(2):
            tokens.append(int(m.group(2)))
        pos = m.end()
    if not tokens or not isinstance(tokens[0], str):
        raise ValueError(f'パスはキーで始まる必要があります: {path!r}')
    return tokens


def format_path(tokens: list) -> str:
    out = ''
    for t in tokens:
        out += f'[{t}]' if isinstance(t, int) else (f'.{t}' if out else t)
    return out


def template_of(path: str) -> str:
    """添字を外した型: 'persons[2].career_path[0].x' → 'persons[].career_path[].x'"""
    return re.sub(r'\[\d+\]', '[]', path)


_MISSING = object()


def get_at(obj, path, default=_MISSING):
    tokens = parse_path(path) if isinstance(path, str) else path
    cur = obj
    for t in tokens:
        if isinstance(t, int):
            if not isinstance(cur, list) or t >= len(cur):
                if default is _MISSING:
                    raise KeyError(path)
                return default
        elif not isinstance(cur, dict) or t not in cur:
            if default is _MISSING:
                raise KeyError(path)
            return default
        cur = cur[t]
    return cur


_NOT_FOUND = object()


def has_path(obj, path) -> bool:
    return get_at(obj, path, _NOT_FOUND) is not _NOT_FOUND


def set_at(obj, path, value) -> None:
    """値を置く。最後の段が dict のキーなら追加も可、list の添字なら既存要素の置換のみ。"""
    tokens = parse_path(path) if isinstance(path, str) else path
    parent = get_at(obj, tokens[:-1]) if len(tokens) > 1 else obj
    last = tokens[-1]
    if isinstance(last, int):
        if not isinstance(parent, list) or last >= len(parent):
            raise KeyError(f'置換先の要素がありません: {path}')
    elif not isinstance(parent, dict):
        raise KeyError(f'置換先が dict ではありません: {path}')
    parent[last] = value


def delete_at(obj, path) -> None:
    tokens = parse_path(path) if isinstance(path, str) else path
    parent = get_at(obj, tokens[:-1]) if len(tokens) > 1 else obj
    last = tokens[-1]
    if isinstance(last, int):
        raise KeyError(f'配列の要素は削除しない（配列ごと置換する）: {path}')
    del parent[last]


def touches(change_path: str, scope_path: str) -> bool:
    """変更のパスが範囲と重なるか（同じ・祖先・子孫のいずれか）。"""
    def under(a, b):   # a が b と同じか b の下
        return a == b or a.startswith(b + '.') or a.startswith(b + '[')
    return under(change_path, scope_path) or under(scope_path, change_path)


def matches_template(path: str, template: str) -> bool:
    """generated_fields の型（'career_path[].location' のように先頭の persons[] を
    省いた形もある）が、パスまたはその祖先の末尾に一致するか。"""
    segs = template_of(path).split('.')
    tsegs = template.split('.')
    for k in range(len(segs), 0, -1):
        head = segs[:k]
        if len(head) < len(tsegs):
            continue
        tail = head[-len(tsegs):]
        # 型の末尾が配列そのもの（'objects'）なら、その要素（'objects[]'）も含む
        if tail[:-1] == tsegs[:-1] and tail[-1] in (tsegs[-1], tsegs[-1] + '[]'):
            return True
    return False


# ── 差分 ──────────────────────────────────────────────────────────────────────

def snapshot(record: dict) -> dict:
    """記録の対象（_provenance と original_data を除く）の深いコピー。"""
    return {k: copy.deepcopy(v) for k, v in record.items() if k not in EXCLUDED_TOP_KEYS}


def diff(before: dict, after: dict) -> dict:
    """{'add': [...], 'replace': {path: 旧値}, 'remove': {path: 旧値}} を返す。

    dict はキーごとに再帰、長さの同じ list は要素ごとに再帰、長さの違う list は
    丸ごと replace、それ以外は値の比較。識別子でないキーを持つ dict は丸ごと扱う。
    """
    out = {'add': [], 'replace': {}, 'remove': {}}

    def walk(b, a, tokens):
        if isinstance(b, dict) and isinstance(a, dict):
            keys = set(b) | set(a)
            if tokens == []:
                keys -= EXCLUDED_TOP_KEYS
            if not all(isinstance(k, str) and _IDENT.match(k) for k in keys):
                if b != a:
                    out['replace'][format_path(tokens)] = copy.deepcopy(b)
                return
            for k in sorted(keys):
                if k not in a:
                    out['remove'][format_path(tokens + [k])] = copy.deepcopy(b[k])
                elif k not in b:
                    out['add'].append(format_path(tokens + [k]))
                else:
                    walk(b[k], a[k], tokens + [k])
        elif isinstance(b, list) and isinstance(a, list) and len(b) == len(a):
            for i, (x, y) in enumerate(zip(b, a)):
                walk(x, y, tokens + [i])
        elif b != a or type(b) is not type(a):
            if not tokens:
                raise ValueError('レコード全体の型が変わった')
            out['replace'][format_path(tokens)] = copy.deepcopy(b)

    walk(before, after, [])
    return out


def is_empty(changes: dict) -> bool:
    return not (changes.get('add') or changes.get('replace') or changes.get('remove'))


def changed_paths(changes: dict) -> list:
    return (list(changes.get('add') or []) + list(changes.get('replace') or {})
            + list(changes.get('remove') or {}))


def after_fingerprint(state: dict, changes: dict) -> str:
    """変更した全パスの、その時点の値をまとめた 12 桁の fingerprint。"""
    items = sorted([p, get_at(state, p, _ABSENT)] for p in changed_paths(changes))
    text = json.dumps(items, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]


def undo(state: dict, changes: dict) -> None:
    """changes を巻き戻す（state を処理の直前の状態にする）。パスは互いに重ならない。"""
    for p in changes.get('add') or []:
        delete_at(state, p)
    for p, old in (changes.get('replace') or {}).items():
        set_at(state, p, copy.deepcopy(old))
    for p, old in (changes.get('remove') or {}).items():
        set_at(state, p, copy.deepcopy(old))


# ── 記録する側 ────────────────────────────────────────────────────────────────

def _activities(record: dict) -> list:
    return record.setdefault('_provenance', {}).setdefault('activities', [])


def commit(record: dict, before: dict | None, activity: dict) -> bool:
    """before からの変更を activity に付けて追記する。変更がなければ追記しない。

    before=None は作成（抽出）: それより前の状態はないので changes は空で、
    activity に creation: true を付けて必ず追記する。
    """
    act = dict(activity)
    if before is None:
        act['creation'] = True
        act['changes'] = {'add': [], 'replace': {}, 'remove': {}}
        act['after_fp'] = after_fingerprint(record, act['changes'])
        _activities(record).append(act)
        return True
    changes = diff(before, snapshot(record))
    if is_empty(changes):
        return False
    act['changes'] = changes
    act['after_fp'] = after_fingerprint(record, changes)
    _activities(record).append(act)
    return True


@contextmanager
def recorded_act(record: dict, activity: dict, creation: bool = False):
    """with 文の中で record に加えた変更を activity として記録する。"""
    before = None if creation else snapshot(record)
    yield
    commit(record, before, activity)


def commit_grouped(record: dict, before: dict, activities: list,
                   fallback: dict | None = None) -> list:
    """一度の処理で複数の activity の分を書き換えたとき、変更を振り分けて記録する。

    各 activity の generated_fields（型）に一致するパスをその activity に割り当てる。
    どれにも一致しない変更は fallback（なければ ValueError）に入れる。
    追記した activity のリストを返す。
    """
    changes = diff(before, snapshot(record))
    buckets = [{'add': [], 'replace': {}, 'remove': {}} for _ in activities]
    rest = {'add': [], 'replace': {}, 'remove': {}}

    def bucket_for(path):
        for n, act in enumerate(activities):
            if any(matches_template(path, t) for t in act.get('generated_fields') or []):
                return buckets[n]
        return rest

    for p in changes['add']:
        bucket_for(p)['add'].append(p)
    for kind in ('replace', 'remove'):
        for p, old in changes[kind].items():
            bucket_for(p)[kind][p] = old

    added = []
    for act, ch in zip(activities, buckets):
        if not is_empty(ch):
            added.append(_append(record, act, ch))
    if not is_empty(rest):
        if fallback is None:
            raise ValueError(f'どの activity にも属さない変更: {changed_paths(rest)}')
        added.append(_append(record, fallback, rest))
    return added


def _append(record, activity, changes):
    act = dict(activity)
    act['changes'] = changes
    act['after_fp'] = after_fingerprint(record, changes)
    _activities(record).append(act)
    return act


# ── 実行の時刻 ────────────────────────────────────────────────────────────────

_ID_TIME = re.compile(r'(\d{4}-\d{2}-\d{2})T(\d{2})(\d{2})(\d{2})Z$')


def run_timestamp(activity_id: str) -> str | None:
    """activity_id 末尾の実行時刻（…-2026-11-22T063618Z）を ISO 形式で返す。

    1 回の実行で付けるすべての activity の timestamp をこれにそろえる。レコードを
    処理した時刻を個別に入れると、同じ activity が碑文ごとに別の日時を持ち、
    RDF では一つの解釈行為に日時がいくつも付く。
    """
    m = _ID_TIME.search(activity_id or '')
    return f'{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}Z' if m else None


# ── 読む側 ────────────────────────────────────────────────────────────────────

def act_time(act: dict) -> str:
    return act.get('timestamp') or act.get('date') or ''


def ordered_activities(record: dict) -> list:
    """時刻順（同時刻はリストの順）。"""
    acts = (record.get('_provenance') or {}).get('activities') or []
    return [a for _, a in sorted(enumerate(acts), key=lambda x: (act_time(x[1]), x[0]))]


class Timeline:
    """1 レコードの activity と、各 activity の直後の状態。

    acts[i] の changes が None（移行で埋められなかった）なら、その activity は
    状態を変えなかったものとして扱う（版を作らない）。
    broken_at は after_fp が合わなかった activity の位置。それ以前の状態は復元しない。
    """

    def __init__(self, acts, states, broken_at=None):
        self.acts = acts
        self._states = states
        self.broken_at = broken_at

    def state_after(self, i):
        return self._states[i]

    def known(self, i) -> bool:
        return self._states[i] is not None

    def changes(self, i) -> dict | None:
        return self.acts[i].get('changes')

    def last_toucher(self, path: str, before_index: int) -> int | None:
        """before_index より前で path に触れた最後の activity の位置（作成を含む）。"""
        for j in range(before_index - 1, -1, -1):
            a = self.acts[j]
            if a.get('creation'):
                return j
            ch = a.get('changes')
            if ch and any(touches(p, path) for p in changed_paths(ch)):
                return j
        return None


def reconstruct(record: dict) -> Timeline:
    acts = ordered_activities(record)
    states = [None] * len(acts)
    state = snapshot(record)
    broken_at = None
    shared = None          # 変更のない activity どうしは同じ複製を共有する（読み取り専用）
    for i in range(len(acts) - 1, -1, -1):
        ch = acts[i].get('changes')
        if ch is not None and acts[i].get('after_fp') and \
                after_fingerprint(state, ch) != acts[i]['after_fp']:
            broken_at = i
            break
        if shared is None:
            shared = copy.deepcopy(state)
        states[i] = shared
        if ch and not is_empty(ch):
            undo(state, ch)
            shared = None
    return Timeline(acts, states, broken_at)
