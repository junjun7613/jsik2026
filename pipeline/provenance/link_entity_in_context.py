#!/usr/bin/env python3
"""皇帝の人物言及を、碑文の称号表記から EntityInContext（EiC）に結ぶ.

碑文が皇帝を称号つきで記すとき、護民官職権・執政官・インペラートル歓呼の
回数（trib. pot. III, cos. II, imp. V など）は、その碑文が言及しているのが
「どの時期の」皇帝かを示す。本スクリプトは碑文テキストからこの回数を読み取り、
該当する EiC への参照を persons[] の各人物に追記する。

    persons[].entity_in_context[]   参照する EiC
      .eic                          EiC の URI
      .label                        EiC の称号（"trib. pot. III" など）
      .evidence                     根拠となる原文（展開後）
      .restored                     数字が補い（[ ]）の中にあるか

EiC そのものは本番 Fuseki の entity_in_context データセットにあり、
refs/eic_catalog.json がその一覧と、時間的に重なりえない EiC の組を持つ。

【帰属の規則】一つの碑文に複数の皇帝が現れることが多く（セウェルス帝を
参照する 706 件のうち 559 件）、回数表記がどの皇帝のものかを決める必要がある。

  1. 皇帝名の出現を見出しとし、回数表記は直前の見出しの皇帝に帰属させる。
  2. divus を伴う名（divi Severi など）は見出しにしない。系譜の記述であり、
     その後に続く回数表記は系譜を記された皇帝ではなく本人のものである。
  3. 見出しと回数表記の間に親族の語（filius, nepos, frater, pater など）が
     あれば帰属させない。系譜の記述の中に別の皇帝の名が現れている場合である。

【整合性の確認】一人の人物に結ぶ EiC は同時に成り立たなければならない。
重なりえない組（eic_catalog.json の disjoint）を含む場合や、その皇帝に
存在しない回数（cos. IIII など）を含む場合は、読み取りか帰属の誤りとみなし、
その人物には何も結ばない。カタログにまだない回数（trib. pot. IV〜XVIII）は
結ばずに報告する。

    python3 link_entity_in_context.py            # dry-run
    python3 link_entity_in_context.py --apply
"""
import argparse
import collections
import itertools
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import change_log  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CORPUS = SCRIPT_DIR / "validated_career_graphs" / "claude"
CATALOG_PATH = SCRIPT_DIR / "refs" / "eic_catalog.json"
ENTITY_NS = "http://epigraphic-careers.org/entity/"

SCRIPT_NAME = "link_entity_in_context.py"
ACTIVITY_TYPE = "link_entity_in_context"
RULE_VERSION = "1.0"
GENERATED_FIELDS = ["persons[].entity_in_context"]

# 皇帝ごとの名の表記（見出しの検出用）。カタログに EiC がある皇帝だけを置く。
NAME_PATTERNS = {
    ENTITY_NS + "Septimius_Severus": re.compile(
        r"\bSeptimi[a-z]*\s+Sever[a-z]*"
        r"|\bSever(?:us|i|o|um)\s+(?:Pi[a-z]*\s+)?Pertinac", re.I),
}
# 他の皇帝・皇族の名（見出しの区切り）
OTHER_NAMES = re.compile(
    r"\b(?:Antonin[a-z]*|Aureli[a-z]*|Get(?:a|ae|am)\b|Commod[a-z]*|"
    r"Hadrian[a-z]*|Traian[a-z]*|Nerv(?:a|ae|am)\b|Macrin[a-z]*|Alexandr[a-z]*|"
    r"Iuli(?:a|ae)\s+Domn[a-z]*|Plautill[a-z]*|Diadumenian[a-z]*|Gordian[a-z]*|"
    r"Philipp[a-z]*|Valerian[a-z]*|Gallien[a-z]*|Constantin[a-z]*|"
    r"Diocletian[a-z]*|Maximian[a-z]*)", re.I)
DIVUS_BEFORE = re.compile(r"\bdiv(?:i|o|us|um)\s+(?:[A-Z][a-z]*\s+){0,3}$")
KINSHIP = re.compile(
    r"\b(?:fil(?:i|io|ius|ium|iis|iorum)?|nep(?:os|oti|otis|otem)|"
    r"pronep[a-z]*|abnep[a-z]*|adnep[a-z]*|fratr[a-z]*|frater|"
    r"patr(?:i|is|em|e)|coniug[a-z]*|matr[a-z]*|avi|avo|avus)\b", re.I)
PATER_PATRIAE = re.compile(r"\bpatr(?:i|is|em|e)?\s+patriae\b", re.I)

ROMAN = r"[IVX]+"
COUNTS = [
    ("trib. pot.", re.compile(r"\btribunici(?:a|ae)\s+potestat(?:e|is)\s+(?P<n>" + ROMAN + r")\b", re.I)),
    ("cos. design.", re.compile(r"\bconsul[a-z]*\s+designat[a-z]*\s+(?P<n>" + ROMAN + r")\b", re.I)),
    ("cos.", re.compile(r"\bconsul(?:i|e|is)?\s+(?P<n>" + ROMAN + r")\b", re.I)),
    ("imp.", re.compile(r"\bimperator(?:i|e|is)?\s+(?P<n>" + ROMAN + r")\b", re.I)),
]


def now_compact():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")


def roman_to_int(s: str) -> int | None:
    vals = {"I": 1, "V": 5, "X": 10}
    s = s.upper()
    if not s or any(c not in vals for c in s):
        return None
    total = 0
    for a, b in zip(s, s[1:] + " "):
        v = vals[a]
        total += -v if b != " " and vals.get(b, 0) > v else v
    return total


def int_to_roman(n: int) -> str:
    out = []
    for v, sym in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out.append(sym)
            n -= v
    return "".join(out)


def expand(leiden: str) -> tuple[str, list[bool]]:
    """Leiden 表記の碑文を、省略を展開した平文にする。

    丸括弧（省略の展開）は中身を残して括弧だけ除き、角括弧（補い）も除くが、
    各文字が補いの内側にあったかを別に返す。行区切り / は空白にするが、
    前後に空白のない / は語の途中の改行（Se/vero）なのでつなげる。
    """
    leiden = re.sub(r"(?<=\S)/(?=\S)", "", leiden)
    chars, restored = [], []
    depth = 0
    for ch in leiden:
        if ch == "[":
            depth += 1
            continue
        if ch == "]":
            depth = max(0, depth - 1)
            continue
        if ch in "()⟦⟧<>{}":
            continue
        if ch == "/" or ch.isspace():
            if chars and chars[-1] == " ":
                continue
            ch = " "
        chars.append(ch)
        restored.append(depth > 0)
    return "".join(chars), restored


class Catalog:
    def __init__(self, path: Path):
        with open(path, encoding="utf-8") as f:
            spec = json.load(f)
        self.entities = {e: v["eic"] for e, v in spec["entities"].items()}
        self.disjoint = {frozenset(p) for p in spec["disjoint"]}
        self.graphs = spec.get("source_graphs", [])
        # 系列ごとの最大回数（これを超える回数はその皇帝に存在しない）
        self.max_count = {}
        for e, labels in self.entities.items():
            for label in labels:
                for series, n in self._split(label):
                    key = (e, series)
                    self.max_count[key] = max(self.max_count.get(key, 0), n)

    @staticmethod
    def _split(label: str):
        """'imp. V-VII' → [('imp.', 5), ('imp.', 7)]、'cos. I suff.' → [('cos.', 1)]"""
        m = re.match(r"(trib\. pot\.|cos\. design\.|cos\.|imp\.)\s+(\S+)", label)
        if not m:
            return []
        series, nums = m.group(1), m.group(2)
        return [(series, roman_to_int(x)) for x in nums.split("-") if roman_to_int(x)]

    def lookup(self, entity: str, series: str, n: int) -> str | None:
        """回数 n を含む EiC の称号を返す（imp. V-VII のような範囲も考慮）。"""
        for label in self.entities.get(entity, {}):
            parts = self._split(label)
            if not parts or parts[0][0] != series:
                continue
            lo, hi = parts[0][1], parts[-1][1]
            if lo <= n <= hi:
                return label
        return None


def heads(text: str, entity: str) -> list[tuple[int, bool]]:
    """見出し（divus を伴わない皇帝名）の位置と、それが対象の皇帝かを返す。"""
    own = NAME_PATTERNS[entity]
    found = []
    spans = []
    for m in own.finditer(text):
        found.append((m.start(), True))
        spans.append((m.start(), m.end()))
    for m in OTHER_NAMES.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        found.append((m.start(), False))
    out = []
    for pos, is_own in sorted(found):
        if DIVUS_BEFORE.search(text[max(0, pos - 40):pos]):
            continue
        out.append((pos, is_own))
    return out


def read_counts(leiden: str, entity: str) -> list[dict]:
    """碑文のうち、対象の皇帝に帰属する回数表記を返す。"""
    text, restored = expand(leiden)
    hs = heads(text, entity)
    out = []
    for series, rx in COUNTS:
        for m in rx.finditer(text):
            if series == "cos." and re.search(r"designat", m.group(0), re.I):
                continue
            prev = [h for h in hs if h[0] < m.start()]
            if not prev or not prev[-1][1]:
                continue
            between = PATER_PATRIAE.sub(" ", text[prev[-1][0]:m.start()])
            if KINSHIP.search(between):
                continue
            n = roman_to_int(m.group("n"))
            if not n:
                continue
            out.append({
                "series": series, "n": n,
                "evidence": m.group(0),
                "restored": any(restored[m.start("n"):m.end("n")]),
                "pos": m.start(),
            })
    out.sort(key=lambda c: c["pos"])
    return out


def resolve(counts: list[dict], entity: str, cat: Catalog):
    """回数表記を EiC に解決する。(links, verdict, detail) を返す。"""
    links, missing, impossible = [], [], []
    for c in counts:
        label_n = f'{c["series"]} {int_to_roman(c["n"])}'
        if c["n"] > cat.max_count.get((entity, c["series"]), 0):
            impossible.append(label_n)
            continue
        label = cat.lookup(entity, c["series"], c["n"])
        if label is None:
            missing.append(label_n)
            continue
        if any(l["label"] == label for l in links):
            continue
        links.append({"eic": cat.entities[entity][label], "label": label,
                      "evidence": c["evidence"], "restored": c["restored"]})
    if impossible:
        return [], "impossible", impossible
    clash = [(a["label"], b["label"]) for a, b in itertools.combinations(links, 2)
             if frozenset((a["label"], b["label"])) in cat.disjoint]
    if clash:
        return [], "inconsistent", clash
    if not links:
        return [], ("missing_only" if missing else "no_counts"), missing
    return links, ("linked_partial" if missing else "linked"), missing


def register_activity(record, before, activity_id, cat):
    entry = {
        "activity_id": activity_id,
        "script": SCRIPT_NAME,
        "type": ACTIVITY_TYPE,
        "rule_version": RULE_VERSION,
        "timestamp": change_log.run_timestamp(activity_id),
        "generated_fields": list(GENERATED_FIELDS),
        "eic_source_graphs": list(cat.graphs),
    }
    return change_log.commit(record, before, entry)


def write_atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def person_entity(p: dict) -> str | None:
    """create_rdf_himiko が hmki:referencesEntity に出すのと同じ実体 URI。"""
    if not (p.get("person_name_link") or "").strip() or p.get("social_status") != "emperor":
        return None
    norm = (p.get("person_name_normalized") or "").strip().replace(" ", "_")
    return ENTITY_NS + norm if norm else None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default=str(DEFAULT_CORPUS))
    ap.add_argument("--catalog", default=str(CATALOG_PATH))
    ap.add_argument("--apply", action="store_true", help="実際に書き込む（既定は dry-run）")
    ap.add_argument("--report", help="人物ごとの結果を JSON で書き出す")
    args = ap.parse_args()

    cat = Catalog(Path(args.catalog))
    activity_id = f"{ACTIVITY_TYPE}-v{RULE_VERSION}-rulebased-{now_compact()}"
    files = sorted(Path(args.corpus).glob("*/*/*_career.json"))

    verdicts = collections.Counter()
    eic_count = collections.Counter()
    missing_count = collections.Counter()
    restored_links = 0
    rows = []
    changed_files = changed_records = 0

    for path in files:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        touched = False
        for record in data:
            targets = [(i, p, person_entity(p)) for i, p in enumerate(record.get("persons", []))]
            targets = [(i, p, e) for i, p, e in targets if e in cat.entities]
            if not targets:
                continue
            leiden = (record.get("original_data") or {}).get("inscription") or ""
            by_entity = collections.Counter(e for _, _, e in targets)
            before = change_log.snapshot(record)
            for i, p, entity in targets:
                if by_entity[entity] > 1:
                    # 同じ皇帝が一つの碑文に二人として抽出されている。どちらの
                    # 言及に回数表記が属するかを決められないので結ばない。
                    verdict, links, detail = "ambiguous_person", [], []
                else:
                    links, verdict, detail = resolve(read_counts(leiden, entity), entity, cat)
                verdicts[verdict] += 1
                for m in (detail if verdict in ("linked_partial", "missing_only") else []):
                    missing_count[m] += 1
                if links:
                    p["entity_in_context"] = links
                    for l in links:
                        eic_count[l["label"]] += 1
                        restored_links += l["restored"]
                rows.append({"edcs_id": record.get("edcs_id"), "person_id": p.get("person_id", i),
                             "entity": entity, "verdict": verdict,
                             "links": [l["label"] for l in links], "detail": detail})
            if register_activity(record, before, activity_id, cat):
                touched = True
                changed_records += 1
        if touched:
            changed_files += 1
            if args.apply:
                write_atomic(path, data)

    print(f"=== {'APPLIED' if args.apply else 'DRY-RUN (書き込みなし)'} ===")
    print(f"activity_id : {activity_id}")
    print(f"records     : {changed_records} 件（{changed_files} ファイル）に追記")
    print("\n--- 人物言及ごとの結果 ---")
    for k, v in verdicts.most_common():
        print(f"{v:6d}  {k}")
    print(f"\n--- 結んだ EiC（延べ {sum(eic_count.values())}、うち数字が補い {restored_links}）---")
    for k, v in sorted(eic_count.items(), key=lambda x: -x[1]):
        print(f"{v:6d}  {k}")
    print("\n--- カタログにない回数（結ばずに報告）---")
    for k, v in missing_count.most_common():
        print(f"{v:6d}  {k}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump({"activity_id": activity_id, "applied": args.apply,
                       "verdicts": dict(verdicts), "eic": dict(eic_count),
                       "missing": dict(missing_count), "persons": rows},
                      f, ensure_ascii=False, indent=1)
        print(f"\nreport -> {args.report}")
    if not args.apply:
        print("\n書き込むには --apply を付けて再実行してください。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
