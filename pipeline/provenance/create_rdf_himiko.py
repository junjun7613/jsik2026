#!/usr/bin/env python3
"""
HIMIKO-aligned RDF generation from provenance-annotated career graph JSON.

Generates TriG output with HIMIKO upper ontology alignment:
  - graph/{id}/edcs/...   : hmkp:Source (史料物理層)
  - graph/{id}/claude/... : hmki:EntityReference + epig:*Statement (史料内在知識層)
  - graph/provenance      : hmkia:InterpretationAct + prov:Agent (解釈行為層)

InterpretationAct は CreationAct / UpdateAct で型付けされる。
UpdateAct は hmkia:revises で先行 Act を参照する。
Statement はバージョン付き URI (_v0, _v1, ...) を持ち、各版は prov:wasGeneratedBy で
それを生成した行為を、prov:wasRevisionOf で前バージョンを参照する。
EntityReference は URI を固定し、prov:wasGeneratedBy で作成した行為を、
prov:wasInfluencedBy で後から値を変えた行為を参照する（置き換えた値は history グラフ）。
解釈行為の記述は既存の語彙に寄せる（hmk_ontology の himiko_interpretation.ttl 0.3.0）:
主体 prov:wasAssociatedWith、時刻 prov:startedAtTime、主体の型 prov:SoftwareAgent /
prov:Person と rdfs:label。行為の種別は epig:activityType の文字列だけで表す
（hmkia:hasType は同じ値の重複だったので出さない）。評価行為の基準（judge のプロンプト）は
hico:hasInterpretationCriterion で hico:InterpretationCriterion のリソースを指す。

All resource URIs are written as full IRIs <http://...> — no prefixed names for
resources containing slashes or hyphens (TriG parser restriction).

Usage:
    python provenance/create_rdf_himiko.py --model claude
    python provenance/create_rdf_himiko.py --model claude --places "Dougga_Thugga"
    python provenance/create_rdf_himiko.py --model claude --merge
"""

import json
import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import change_log  # noqa: E402

# ── Paths ─────────────────────────────────────────────────────────────────────

SCRIPT_DIR = Path(__file__).parent
PIPELINE_DIR = SCRIPT_DIR.parent
INPUT_DIR = SCRIPT_DIR / 'validated_career_graphs'
OUTPUT_DIR = SCRIPT_DIR / 'rdf_output_himiko'

# ── Pleiades mapping ──────────────────────────────────────────────────────────

def _load_pleiades_mapping() -> dict:
    path = PIPELINE_DIR / 'place_pleiades_mapping.json'
    if path.exists():
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    return {}

PLEIADES_MAP: dict = {}  # populated in main()
SIRAR_MAP: dict = {}     # populated in main()
# EDCS ID → そのテキストの現在の版の URI (atag の export_text_versions.py が書き出す)。
# 言及 (hmkp:mentions) は版から結ぶ (史料テキスト層 2.4.0)。
TEXT_VERSIONS: dict = {}  # populated in main()
TEXT_VERSIONS_PATH = Path('/Users/junogawa/Dropbox/PC/Projects/atag/EDCS/text_versions.json')
_NO_VERSION: list = []   # 版がなく言及を結べなかったテキスト

def _load_sirar_mapping() -> dict:
    import csv
    path = PIPELINE_DIR / 'external' / 'sirar_edcs_mapping.csv'
    result = {}
    if path.exists():
        with open(path, encoding='utf-8') as f:
            for row in csv.DictReader(f):
                edcs_id = row.get('edcs_id', '').strip()
                if edcs_id:
                    result[edcs_id] = {
                        'sirar_id': row['sirar_id'].strip(),
                        'sirar_url': row['sirar_url'].strip(),
                    }
    return result

# ── Namespace bases ───────────────────────────────────────────────────────────

BASE         = 'https://epigratlas.com/'
EPIG_NS      = BASE + 'ontology#'
EPIGF_NS     = BASE + 'ontology/funding/'
EPIGO_NS     = BASE + 'ontology/object/'
EPIGS_NS     = BASE + 'ontology/status/'
EPIGP_NS     = BASE + 'ontology/position/'
ACTIVITY_NS  = BASE + 'activity/'
AGENT_NS     = BASE + 'agent/'
GRAPH_NS     = BASE + 'graph/'
INSC_NS      = BASE + 'inscription/'
ENTITYREF_NS = BASE + 'entityref/'
MK_NS        = BASE + 'mk/'
PROVINCE_NS  = BASE + 'province/'
PLACE_NS     = BASE + 'place/'

HMKP_NS    = 'urn:himiko:ontology:physical:'
HMKI_NS    = 'urn:himiko:ontology:intrinsic:'
HMKE_NS    = 'urn:himiko:ontology:extrinsic:'
HMKIA_NS   = 'urn:himiko:ontology:interpretation:'
ENTITY_NS  = BASE + 'entity/'
PROV_NS    = 'http://www.w3.org/ns/prov#'
XSD_NS     = 'http://www.w3.org/2001/XMLSchema#'
RDFS_NS    = 'http://www.w3.org/2000/01/rdf-schema#'
PLEIADES_NS = 'https://pleiades.stoa.org/places/'
EXTDB_NS   = BASE + 'external-link/'
SCHEMA_NS  = 'https://schema.org/'

# ── TriG prefix block ─────────────────────────────────────────────────────────
# Only simple prefixes whose local parts never contain slashes or hyphens.

PREFIXES = f"""\
@prefix epig:   <{EPIG_NS}> .
@prefix epigo:  <{EPIGO_NS}> .
@prefix epigs:  <{EPIGS_NS}> .
@prefix epigp:  <{EPIGP_NS}> .
@prefix hmkp:   <{HMKP_NS}> .
@prefix hmki:   <{HMKI_NS}> .
@prefix hmke:   <{HMKE_NS}> .
@prefix hmkia:  <{HMKIA_NS}> .
@prefix hico:   <http://purl.org/emmedi/hico/> .
@prefix prov:   <{PROV_NS}> .
@prefix xsd:    <{XSD_NS}> .
@prefix rdfs:   <{RDFS_NS}> .
@prefix owl:    <http://www.w3.org/2002/07/owl#> .
@prefix pleiad: <{PLEIADES_NS}> .
@prefix schema: <{SCHEMA_NS}> .
"""


# epig:positionType は 2026-10-17 に xsd:string から epig:PositionType へ
# range を変更した。JSON 側は文字列のままなので、ここで URI に写像する。
# ハイフンは URI のローカル名に使えるがアンダースコアに揃える
# （epigp:imperial_administration）。
def _position_type_uri(value: str) -> str:
    return f'<{EPIGP_NS}{value.strip().replace("-", "_")}>'


# ── Serialisation helpers ─────────────────────────────────────────────────────

def _esc(s: str) -> str:
    return s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r')


def _lit(value, datatype: str = None) -> str:
    if datatype:
        return f'"{_esc(str(value))}"^^<{datatype}>'
    return f'"{_esc(str(value))}"'


def _int_lit(v) -> str:
    return f'"{int(v)}"^^<{XSD_NS}integer>'


def _dt_lit(ts: str) -> str:
    return f'"{ts}"^^<{XSD_NS}dateTime>'


def _start_lit(ts: str) -> str:
    """prov:startedAtTime の値。範囲は xsd:dateTime なので、日付だけの値は 0 時にする。"""
    return _dt_lit(ts if 'T' in ts else f'{ts}T00:00:00Z')


def _safe_id(s: str) -> str:
    return re.sub(r'[^\w.\-]', '_', str(s))


def _insc(edcs_id: str) -> str:
    return f'<{INSC_NS}{_safe_id(edcs_id)}>'


def _eref_person(edcs_id: str, person_id) -> str:
    return f'<{ENTITYREF_NS}{_safe_id(edcs_id)}/person/{person_id}>'


def _eref_community(edcs_id: str, community_id) -> str:
    return f'<{ENTITYREF_NS}{_safe_id(edcs_id)}/community/{community_id}>'


def _mk_career(edcs_id: str, i: int, version: int = 0) -> str:
    return f'<{MK_NS}{_safe_id(edcs_id)}/career/{i}_v{version}>'


def _mk_benefaction(edcs_id: str, i: int, version: int = 0) -> str:
    return f'<{MK_NS}{_safe_id(edcs_id)}/benefaction/{i}_v{version}>'


def _mk_relationship(edcs_id: str, i: int, version: int = 0) -> str:
    return f'<{MK_NS}{_safe_id(edcs_id)}/relationship/{i}_v{version}>'


def _activity_uri(act_id: str) -> str:
    return f'<{ACTIVITY_NS}{_safe_id(act_id)}>'


def _agent_uri(model_id: str) -> str:
    return f'<{AGENT_NS}{_safe_id(model_id)}>'


# Latest-version statement URI -> JSON paths it was built from, filled by the
# _build_*_statements functions and read by build_assessment_status_lines.
# Statement URIs are positional, so the assessment status (which is tied to
# JSON paths) can only be attached while both are known.
_STMT_PATHS: dict = {}


def _index_of(items: list, obj) -> int:
    """Index of `obj` in `items` by identity (dicts may compare equal)."""
    return next((k for k, x in enumerate(items) if x is obj), -1)


def _close(lines: list) -> None:
    """Replace trailing ' ;' with ' .' on the last substantive line."""
    if lines and lines[-1].endswith(' ;'):
        lines[-1] = lines[-1][:-2] + ' .'


# ── Activity helpers ──────────────────────────────────────────────────────────

def _collect_activities(data: list) -> dict:
    """Return {activity_id: activity_dict} deduplicated across all records."""
    result = {}
    for record in data:
        for act in record.get('_provenance', {}).get('activities', []):
            aid = act.get('activity_id', '')
            if aid and aid not in result:
                result[aid] = act
    return result


def _is_creation_act(act: dict) -> bool:
    """作成（抽出）の行為。再抽出などは前の値を置き換える更新行為として扱う。"""
    return bool(act.get('creation')) or act.get('type') == 'extract'


def _extract_act(activities: dict) -> tuple[str, str]:
    """Return (activity_id, date_str) of the first extract activity."""
    for act_id, act in activities.items():
        if act.get('type') == 'extract':
            ts = act.get('timestamp') or act.get('date') or ''
            date = ts[:10] if ts else ''
            return act_id, date
    return '', ''


# ── Change log → versions (docs/CHANGE_LOG_SPEC.md §5) ────────────────────────
#
# 各 activity の changes（変えた箇所と変える前の値）から、各 activity の直後の
# 状態を復元し（change_log.reconstruct）、言明の版・値の作り手・旧値をそこから作る。
# 処理の種類ごとの固定規則（v0=抽出, v1=所在地補完 …）は使わない。

_WARN: Counter = Counter()


class RecordHistory:
    """1 レコードの activity の並びと、各 activity の直後の状態。"""

    def __init__(self, record: dict):
        self.record = record
        self.t = change_log.reconstruct(record)
        self.acts = self.t.acts
        self.broken = self.t.broken_at is not None
        if self.broken:
            _WARN['記録の外で値が変わった碑文（旧版を出さない）'] += 1
        self.creation = next((i for i, a in enumerate(self.acts) if _is_creation_act(a)),
                             0 if self.acts else None)

    def act_uri(self, i):
        if i is None or not self.acts:
            return None
        return _activity_uri(self.acts[i]['activity_id'])

    def versions(self, locate, scope: list) -> list:
        """[(activity の位置, その時点の要素)]: 版の候補を古い順に返す。

        locate(state) はその時点の要素（なければ None）を返す。最初に要素が現れた
        activity と、その後 scope に触れた activity が候補になる。中身が前の版と
        同じ候補は、出力時に捨てる。
        """
        current = locate(self.record)
        if not self.acts or self.broken:
            return [(self.creation, current)]
        out = []
        for i, act in enumerate(self.acts):
            if not self.t.known(i):
                continue
            el = locate(self.t.state_after(i))
            if el is None:
                continue
            if not out:
                out.append((i, el))
                continue
            ch = act.get('changes')
            if ch and any(change_log.touches(c, sp)
                          for c in change_log.changed_paths(ch) for sp in scope):
                out.append((i, el))
        return out or [(self.creation, current)]


def _emit_versions(lines: list, hist: RecordHistory, cands: list, uri_of, body_of) -> str:
    """版を出力し、最新版の URI を返す。

    body_of(element, uri) -> (述語の行, 別ノードの行)。中身が前の版と同じ候補は版にしない。
    """
    prev_cmp, prev_uri, v = None, None, 0
    extra_all: list = []
    for i, el in cands:
        cmp_body, _ = body_of(el, '<cmp>')
        if prev_cmp is not None and cmp_body == prev_cmp:
            continue
        uri = uri_of(v)
        body, extra = body_of(el, uri)
        lines.append(f'  {uri}')
        lines.extend(body)
        act = hist.act_uri(i)
        if act:
            lines.append(f'    prov:wasGeneratedBy {act} ;')
        if prev_uri:
            lines.append(f'    prov:wasRevisionOf {prev_uri} ;')
        _close(lines)
        lines.append('')
        extra_all += extra
        prev_cmp, prev_uri, v = cmp_body, uri, v + 1
    lines.extend(extra_all)
    return prev_uri


def compute_revises(data: list) -> dict:
    """{activity_id: {置き換えた値を作った activity_id}}（hmkia:revises）。

    値を置き換えた・消した行為は、その値を作った行為を指す。値を足しただけの
    行為は作成行為を指す。changes の分からない行為（移行で埋められなかったもの）は
    何も指さない。
    """
    out: dict = defaultdict(set)
    for record in data:
        acts = change_log.ordered_activities(record)
        t = change_log.Timeline(acts, [None] * len(acts))
        creation = next((a['activity_id'] for a in acts if _is_creation_act(a)), None)
        for i, act in enumerate(acts):
            ch = act.get('changes')
            if _is_creation_act(act) or not ch or change_log.is_empty(ch):
                continue
            targets = set()
            for c in list(ch.get('replace') or {}) + list(ch.get('remove') or {}):
                j = t.last_toucher(c, i)
                if j is not None:
                    targets.add(acts[j]['activity_id'])
            if not targets and ch.get('add') and creation:
                targets.add(creation)
            out[act['activity_id']] |= targets
    return out


# ── Provenance graph ──────────────────────────────────────────────────────────

def build_provenance_graph(all_activities: dict,
                           researchers: 'list[dict]' = None,
                           revises: 'dict | None' = None) -> list[str]:
    """Build the shared <graph/provenance> TriG block as a list of lines.

    researchers: list of dicts with keys:
        uri   – project-internal URI string (e.g. 'http://.../agent/person/researcher-0')
        name  – display name string
        orcid – optional ORCID URI string (e.g. 'https://orcid.org/0000-...')
    研究者は LLM を用いた行為にだけ学術責任者として付ける。規則に基づく処理には主体を記録しない。
    """
    researchers = researchers or []
    lines = [f'<{GRAPH_NS}provenance> {{', '']

    revises = revises or {}

    for act_id, act in sorted(all_activities.items()):
        act_uri = _activity_uri(act_id)
        lines.append(f'  {act_uri}')

        if _is_creation_act(act):
            lines.append(f'    a hmkia:InterpretationCreationAct ;')
        else:
            lines.append(f'    a hmkia:InterpretationUpdateAct ;')

        script = act.get('script', '')
        if script:
            lines.append(f'    epig:script {_lit(script)} ;')

        act_type = act.get('type', '')
        if act_type:
            lines.append(f'    epig:activityType {_lit(act_type)} ;')

        model_id = act.get('model_id') or act.get('model') or ''

        uses_llm = bool(model_id) and model_id != 'none'
        act_researchers = researchers if uses_llm else []

        # prov:wasAssociatedWith shortcut triples (software + all researchers)
        if uses_llm:
            lines.append(f'    prov:wasAssociatedWith {_agent_uri(model_id)} ;')
        for r in act_researchers:
            lines.append(f'    prov:wasAssociatedWith <{r["uri"]}> ;')

        # prov:qualifiedAssociation — software as executor
        if uses_llm:
            lines.append(f'    prov:qualifiedAssociation [')
            lines.append(f'        a prov:Association ;')
            lines.append(f'        prov:agent {_agent_uri(model_id)} ;')
            lines.append(f'        prov:hadRole hmkia:ExecutorRole')
            lines.append(f'    ] ;')

        # prov:qualifiedAssociation — each researcher as responsible party
        for r in act_researchers:
            lines.append(f'    prov:qualifiedAssociation [')
            lines.append(f'        a prov:Association ;')
            lines.append(f'        prov:agent <{r["uri"]}> ;')
            lines.append(f'        prov:hadRole hmkia:ResponsiblePartyRole')
            lines.append(f'    ] ;')

        ts = act.get('timestamp') or act.get('date') or ''
        if ts:
            lines.append(f'    prov:startedAtTime {_start_lit(ts)} ;')

        # UpdateAct: 値を置き換えた相手の行為（compute_revises）
        if not _is_creation_act(act):
            for prev_id in sorted(revises.get(act_id, ())):
                lines.append(f'    hmkia:revises {_activity_uri(prev_id)} ;')
        if act.get('restored'):
            lines.append('    rdfs:comment "activity record restored from value_history '
                         'during the change-log migration" ;')

        _close(lines)
        lines.append('')

    # Software agent nodes
    seen_agents: set = set()
    for act in all_activities.values():
        model_id = act.get('model_id') or act.get('model') or ''
        if model_id and model_id != 'none' and model_id not in seen_agents:
            seen_agents.add(model_id)
            lines.append(f'  {_agent_uri(model_id)}')
            lines.append(f'    a prov:SoftwareAgent ;')
            lines.append(f'    rdfs:label {_lit(model_id)} .')
            lines.append('')

    # Human agent nodes
    for r in researchers:
        lines.append(f'  <{r["uri"]}>')
        lines.append(f'    a prov:Person ;')
        lines.append(f'    rdfs:label {_lit(r["name"])} ;')
        if r.get('orcid'):
            lines.append(f'    owl:sameAs <{r["orcid"]}> ;')
        _close(lines)
        lines.append('')

    lines.append('}')
    return lines


def build_entity_links(record: dict, llm_date: str, scrape_date: str,
                       extract_act_id: str) -> list[str]:
    """Return prov:Entity triples linking LLM graph to EDCS graph.

    prov:wasGeneratedBy  → the extract (creation) activity
    prov:wasInfluencedBy → every subsequent enrich / reextract activity,
                           so SPARQL can find all activities that touched
                           this graph without traversing statement-level triples.
    """
    edcs_id = record.get('edcs_id', 'Unknown')
    llm_graph  = f'<{GRAPH_NS}{edcs_id}/claude/{llm_date}>'
    edcs_graph = f'<{GRAPH_NS}{edcs_id}/edcs/{scrape_date}>'
    insc_uri   = _insc(edcs_id)

    # The EDCS graph is described regardless of whether an LLM extraction ran:
    # it is the scrape of the source database, independent of interpretation.
    # Inscription metadata (dating, findspot …) lives there and needs a
    # generation time to be orderable against later corrections.
    scrape_act_uri = f'<{ACTIVITY_NS}scrape_edcs-{_safe_id(scrape_date)}>'
    edcs_lines = [
        f'  {edcs_graph}',
        f'    a prov:Entity ;',
        f'    prov:wasGeneratedBy {scrape_act_uri} ;',
        f'    epig:interpretsInscription {insc_uri} .',
        '',
        f'  {scrape_act_uri}',
        f'    a <{HMKIA_NS}InterpretationCreationAct> ;',
        f'    epig:activityType "scrape_edcs" ;',
        f'    epig:script "batch_scrape_new_edcs.py" ;',
        f'    prov:startedAtTime "{scrape_date}T00:00:00Z"^^xsd:dateTime .',
        '',
    ]

    if not extract_act_id:
        return edcs_lines

    act_uri = _activity_uri(extract_act_id)
    lines = [
        f'  {llm_graph}',
        f'    a prov:Entity ;',
        f'    prov:wasGeneratedBy {act_uri} ;',
    ]

    # Add prov:wasInfluencedBy for every non-extract activity in this record
    activities = record.get('_provenance', {}).get('activities', [])
    for act in activities:
        aid = act.get('activity_id', '')
        if aid and aid != extract_act_id:
            lines.append(f'    prov:wasInfluencedBy {_activity_uri(aid)} ;')

    lines += [
        f'    prov:wasDerivedFrom {edcs_graph} ;',
        f'    epig:interpretsInscription {insc_uri} .',
        '',
    ]

    return lines + edcs_lines


# ── Source graph (史料テキスト層: 媒体とテキスト) ────────────────────────────────

# 史料テキスト層の Text の URI。atag (atag_epigraphy) の Text と同じ URI にして、
# 碑文 (hmkp:Source) と、その本文の版・アノテーションを持つ atag 側をつなぐ。
TEXT_NS = 'urn:himiko:resource:text:'


def build_source_graph(record: dict, scrape_date: str,
                       career_latest: list[str],
                       benefaction_latest: list[str],
                       relationship_latest: list[str],
                       community_uris: list[str]) -> list[str]:
    """Build the EDCS/source TriG block: the inscription (hmkp:Source), the Text it
    bears (hmkp:bears), and the hmkp:mentions links from the Text's current version.

    What a text mentions is a judgement about a reading of it, so the mentions
    start from the version (HIMIKO textual layer 2.4.0: the domain of
    hmkp:mentions is hmkp:TextVersion).  The version is the one atag holds as
    current (TEXT_VERSIONS).  A text without a version gets no mentions.

    career_latest / benefaction_latest / relationship_latest are lists of the
    most-recent-version URIs for each statement slot, as returned by the
    _build_*_statements functions.  hmkp:mentions always points to the latest
    version so clients need no prov:wasRevisionOf path traversal.
    community_uris are entityref URIs for all communities in the record.
    """
    edcs_id = record.get('edcs_id', 'Unknown')
    orig = record.get('original_data', {})
    graph_uri = f'<{GRAPH_NS}{edcs_id}/edcs/{scrape_date}>'
    insc_uri  = _insc(edcs_id)

    lines = [f'{graph_uri} {{', '']
    lines.append(f'  {insc_uri}')
    lines.append(f'    a epig:Inscription ;')
    lines.append(f'    epig:edcsId {_lit(edcs_id)} ;')

    # 本文は碑文ではなくテキストの版 (hmkp:textContent、atag) が持つ。
    # epig:inscriptionText は出力しない（2026-12-29 廃止。RDF_DESIGN.txt 9 節）

    if orig.get('province'):
        prov_uri = f'<{PROVINCE_NS}{_safe_id(orig["province"])}>'
        lines.append(f'    epig:province {prov_uri} ;')

    if orig.get('place'):
        place_uri = f'<{PLACE_NS}{_safe_id(orig["place"])}>'
        lines.append(f'    epig:findspot {place_uri} ;')

    if orig.get('dating_from'):
        try:
            lines.append(f'    epig:datingFrom {_int_lit(orig["dating_from"])} ;')
        except (ValueError, TypeError):
            pass

    if orig.get('dating_to'):
        try:
            lines.append(f'    epig:datingTo {_int_lit(orig["dating_to"])} ;')
        except (ValueError, TypeError):
            pass

    if orig.get('publication'):
        lines.append(f'    epig:publication {_lit(orig["publication"])} ;')

    # ExternalDatabaseLink references
    edcs_extdb_uri = f'<{EXTDB_NS}{_safe_id(edcs_id)}>'
    lines.append(f'    epig:externalLink {edcs_extdb_uri} ;')
    sirar_info = SIRAR_MAP.get(edcs_id)
    if sirar_info:
        sirar_extdb_uri = f'<{EXTDB_NS}SIRAR-{sirar_info["sirar_id"]}>'
        lines.append(f'    epig:externalLink {sirar_extdb_uri} ;')

    # schema:url (partner_link)
    partner_url = orig.get('partner_link', '')
    if partner_url:
        lines.append(f'    schema:url <{partner_url}> ;')

    text_uri = f'<{TEXT_NS}{edcs_id}>'
    lines.append(f'    hmkp:bears {text_uri} ;')

    _close(lines)
    lines.append('')

    lines.append(f'  {text_uri} a hmkp:Text .')
    lines.append('')

    # hmkp:mentions: current TextVersion → latest version of each Statement + all CommunityRefs
    mentioned = career_latest + benefaction_latest + relationship_latest + community_uris
    version = TEXT_VERSIONS.get(edcs_id)
    if version:
        lines.append(f'  <{version}>')
        lines.append(f'    hmkp:isReadingOf {text_uri} ;')
        for uri in mentioned:
            lines.append(f'    hmkp:mentions {uri} ;')
        _close(lines)
        lines.append('')
    elif mentioned:
        _NO_VERSION.append(edcs_id)

    # ExternalDatabaseLink resource nodes
    edcs_num = edcs_id.replace('EDCS-', '')
    edcs_clean_url = f'https://edcs.hist.uzh.ch/inscription/{edcs_num}'
    lines.append(f'  {edcs_extdb_uri}')
    lines.append(f'    a epig:ExternalDatabaseLink ;')
    lines.append(f'    epig:database "EDCS" ;')
    lines.append(f'    epig:externalId {_lit(edcs_id)} ;')
    lines.append(f'    schema:url <{edcs_clean_url}> .')
    if sirar_info:
        sirar_extdb_uri = f'<{EXTDB_NS}SIRAR-{sirar_info["sirar_id"]}>'
        lines.append(f'  {sirar_extdb_uri}')
        lines.append(f'    a epig:ExternalDatabaseLink ;')
        lines.append(f'    epig:database "SIRAR" ;')
        lines.append(f'    epig:externalId {_lit(sirar_info["sirar_id"])} ;')
        lines.append(f'    schema:url <{sirar_info["sirar_url"]}> .')

    if orig.get('province'):
        prov_name = orig['province']
        prov_uri  = f'<{PROVINCE_NS}{_safe_id(prov_name)}>'
        lines.append(f'  {prov_uri} a epig:Province ; rdfs:label {_lit(prov_name)} .')

    if orig.get('place'):
        place_name = orig['place']
        place_uri  = f'<{PLACE_NS}{_safe_id(place_name)}>'
        pleiades = PLEIADES_MAP.get(place_name, {})
        pleiades_id = pleiades.get('pleiades_id', '')
        if pleiades_id:
            lines.append(f'  {place_uri} a epig:Place ;')
            lines.append(f'    rdfs:label {_lit(place_name)} ;')
            lines.append(f'    epig:pleiadesId {_lit(pleiades_id)} ;')
            lines.append(f'    owl:sameAs pleiad:{pleiades_id} .')
        else:
            lines.append(f'  {place_uri} a epig:Place ; rdfs:label {_lit(place_name)} .')

    lines += ['', '}', '']
    return lines


# ── EntityReference + Statement graph (史料内在知識層) ────────────────────────

def _ref_provenance(hist: 'RecordHistory | None', scope: str, skip: tuple = ()) -> list[str]:
    """URI を固定した EntityReference の生成の行と更新の行。

    prov:wasGeneratedBy はその参照が最初に現れた行為（ふつうは抽出）。PROV の生成の
    一意性に従い一つだけにする。その後に参照の値を変えた行為は prov:wasInfluencedBy で
    指す。skip の下（Statement として別に版を持つ経歴・恵与）だけを変えた行為は数えない。
    変更の記録がない行為は、触れたかどうか分からないので指さない。
    """
    if hist is None or not hist.acts:
        return []
    acts = hist.acts
    gen = hist.creation
    if not hist.broken:
        for i in range(len(acts)):
            if hist.t.known(i) and change_log.get_at(hist.t.state_after(i), scope, None) is not None:
                gen = i
                break
    out = []
    if gen is not None:
        out.append(f'    prov:wasGeneratedBy {hist.act_uri(gen)} ;')
    excluded = tuple(f'{scope}.{k}' for k in skip)
    seen = set()
    for i, act in enumerate(acts):
        if gen is None or i <= gen:
            continue
        ch = act.get('changes')
        if not ch or change_log.is_empty(ch):
            continue
        if any(change_log.touches(c, scope) and not any(
                c == e or c.startswith(e + '.') or c.startswith(e + '[') for e in excluded)
               for c in change_log.changed_paths(ch)):
            uri = hist.act_uri(i)
            if uri not in seen:
                seen.add(uri)
                out.append(f'    prov:wasInfluencedBy {uri} ;')
    return out


def _build_entity_refs(record: dict, hist: 'RecordHistory | None' = None) -> list[str]:
    """Emit hmki:EntityReference nodes for all persons and communities."""
    edcs_id = record.get('edcs_id', 'Unknown')
    lines: list[str] = []
    entity_nodes: list[str] = []   # hmke:Entity blocks, deduplicated
    emitted_entities: set[str] = set()
    # epig:SocialStatusStatement blocks, emitted after the person references
    # so each person's own block stays contiguous.
    status_nodes: list[str] = []

    for p_idx, person in enumerate(record.get('persons', [])):
        p_name = person.get('person_name', '')
        if p_name in ('Parse Error', 'Error', 'No Text'):
            continue
        p_id   = person.get('person_id', 0)
        p_uri  = _eref_person(edcs_id, p_id)

        # hmki:surfaceForm = 碑文上の表記（HIMIKO の定義）。空のときだけ読みやすい形で代える。
        # epig:personName は出力しない（2026-12-29 廃止。RDF_DESIGN.txt 9 節）
        readable = person.get('person_name_readable') or ''
        surface = p_name or readable
        lines.append(f'  {p_uri}')
        lines.append(f'    a epig:PersonReference ;')
        if surface:
            lines.append(f'    hmki:surfaceForm {_lit(surface)} ;')
        # 読みやすい形は表示用のラベル
        if readable and readable != surface:
            lines.append(f'    rdfs:label {_lit(readable)} ;')

        if person.get('praenomen'):
            lines.append(f'    epig:praenomen {_lit(person["praenomen"])} ;')
        if person.get('nomen'):
            lines.append(f'    epig:nomen {_lit(person["nomen"])} ;')
        if person.get('cognomen'):
            lines.append(f'    epig:cognomen {_lit(person["cognomen"])} ;')
        if person.get('person_name_normalized'):
            lines.append(f'    hmki:normalizedForm {_lit(person["person_name_normalized"])} ;')
        gender = person.get('gender', '')
        if gender and gender != 'unknown':
            lines.append(f'    epig:gender {_lit(gender)} ;')
        if person.get('gender_evidence'):
            lines.append(f'    epig:genderEvidence {_lit(person["gender_evidence"])} ;')
        if person.get('ethnicity'):
            lines.append(f'    epig:ethnicity {_lit(person["ethnicity"])} ;')
        if person.get('ethnicity_evidence'):
            lines.append(f'    epig:ethnicityEvidence {_lit(person["ethnicity_evidence"])} ;')
        if person.get('social_status'):
            lines.append(f'    epig:socialStatus {_lit(person["social_status"])} ;')
        if person.get('social_status_evidence'):
            lines.append(f'    epig:socialStatusEvidence {_lit(person["social_status_evidence"])} ;')
        # Social status statements (classify_social_status.py).  A person can
        # hold several statuses at once — legal standing, ordo, occupation and
        # religious standing are independent axes — so each is a separate node
        # carrying its own evidence and certainty.  epig:socialStatus above is
        # the uncontrolled extraction value and is kept for provenance.
        for n, st in enumerate(person.get('social_statuses') or []):
            st_uri = f'<{ENTITYREF_NS}{_safe_id(edcs_id)}/person/{p_id}/status/{n}>'
            lines.append(f'    epig:hasSocialStatusStatement {st_uri} ;')
            status_nodes.append(f'  {st_uri}')
            status_nodes.append(f'    a epig:SocialStatusStatement ;')
            if hist is not None and hist.acts:
                producer = hist.t.last_toucher(f'persons[{p_idx}].social_statuses', len(hist.acts))
                if producer is not None:
                    status_nodes.append(f'    prov:wasGeneratedBy {hist.act_uri(producer)} ;')
            status_nodes.append(
                f'    epig:socialStatusCategory <{EPIGS_NS}{st["category"]}> ;')
            if st.get('subtype'):
                status_nodes.append(
                    f'    epig:socialStatusSubtype <{EPIGS_NS}{st["subtype"]}> ;')
            if st.get('rank'):
                status_nodes.append(f'    epig:statusRank {_lit(st["rank"])} ;')
            if st.get('evidence'):
                status_nodes.append(f'    epig:statusEvidence {_lit(st["evidence"])} ;')
            if st.get('certainty'):
                status_nodes.append(f'    epig:statusCertainty {_lit(st["certainty"])} ;')
            if st.get('reasoning'):
                status_nodes.append(f'    epig:statusReasoning {_lit(st["reasoning"])} ;')
            if st.get('source'):
                status_nodes.append(
                    f'    epig:socialStatusSource {_lit(st["source"])} ;')
            status_nodes[-1] = status_nodes[-1][:-1].rstrip() + ' .'
            status_nodes.append('')
        wikidata_qid = person.get('person_name_link', '').strip()
        if wikidata_qid and person.get('social_status') == 'emperor':
            norm = person.get('person_name_normalized', '').strip().replace(' ', '_')
            if norm:
                entity_uri = f'<{ENTITY_NS}{norm}>'
                lines.append(f'    hmki:referencesEntity {entity_uri} ;')
                if entity_uri not in emitted_entities:
                    emitted_entities.add(entity_uri)
                    entity_nodes.append(f'  {entity_uri}')
                    entity_nodes.append(f'    a hmke:Entity ;')
                    entity_nodes.append(f'    owl:sameAs <https://www.wikidata.org/entity/{wikidata_qid}> .')
                    entity_nodes.append('')
        # 碑文の称号表記から結んだ文脈付き実体（link_entity_in_context.py）。
        # EntityInContext 自体は entity_in_context データセットにある。
        for link in person.get('entity_in_context') or []:
            if link.get('eic'):
                lines.append(f'    hmki:referencesEntityInContext <{link["eic"].replace("http://epigraphic-careers.org/", BASE)}> ;')
        age = person.get('age_at_death')
        if age is not None and age != '':
            try:
                lines.append(f'    epig:ageAtDeath {_int_lit(int(age))} ;')
            except (ValueError, TypeError):
                pass
        if person.get('age_at_death_evidence'):
            lines.append(f'    epig:ageAtDeathEvidence {_lit(person["age_at_death_evidence"])} ;')
        divinity = person.get('divinity')
        if divinity is not None:
            lines.append(f'    epig:isDivinity "{str(divinity).lower()}"^^xsd:boolean ;')
        if person.get('divinity_type'):
            lines.append(f'    epig:divinityType {_lit(person["divinity_type"])} ;')
        if person.get('divinity_classification_reasoning'):
            lines.append(f'    epig:divinityClassificationReasoning {_lit(person["divinity_classification_reasoning"])} ;')
        for ev in person.get('life_events', []):
            ev_type = ev.get('event_type', '')
            place = ev.get('place', '')
            place_norm = ev.get('place_normalized') or ''
            place_ev = ev.get('place_evidence', '')
            if ev_type == 'birth':
                if place:
                    lines.append(f'    epig:birthPlace {_lit(place)} ;')
                if place_norm:
                    lines.append(f'    epig:birthPlaceNormalized {_lit(place_norm)} ;')
                if place_ev:
                    lines.append(f'    epig:birthPlaceEvidence {_lit(place_ev)} ;')
            elif ev_type == 'death':
                if place:
                    lines.append(f'    epig:deathPlace {_lit(place)} ;')
                if place_norm:
                    lines.append(f'    epig:deathPlaceNormalized {_lit(place_norm)} ;')
                ps = ev.get('place_source', '')
                if ps:
                    lines.append(f'    epig:deathPlaceSource {_lit(ps)} ;')
                if place_ev:
                    lines.append(f'    epig:deathPlaceEvidence {_lit(place_ev)} ;')
        lines += _ref_provenance(hist, f'persons[{p_idx}]', _REF_STATEMENT_KEYS['persons'])

        _close(lines)
        lines.append('')

    lines.extend(entity_nodes)
    lines.extend(status_nodes)

    for c_idx, community in enumerate(record.get('communities', [])):
        c_name = community.get('community_name', '')
        if not c_name:
            continue
        c_id  = community.get('community_id', 0)
        c_uri = _eref_community(edcs_id, c_id)

        lines.append(f'  {c_uri}')
        lines.append(f'    a epig:CommunityReference ;')
        lines.append(f'    hmki:surfaceForm {_lit(c_name)} ;')
        if community.get('community_name_normalized'):
            lines.append(f'    hmki:normalizedForm {_lit(community["community_name_normalized"])} ;')
        if community.get('community_type'):
            lines.append(f'    epig:communityType {_lit(community["community_type"])} ;')
        if community.get('evidence'):
            lines.append(f'    epig:evidence {_lit(community["evidence"])} ;')
        lines += _ref_provenance(hist, f'communities[{c_idx}]', _REF_STATEMENT_KEYS['communities'])

        _close(lines)
        lines.append('')

    return lines


def _career_body(cp: dict, p_uri: str) -> list[str]:
    """CareerStatement の述語の行（主語の行と generatedBy / wasRevisionOf を除く）。"""
    out = ['    a epig:CareerStatement ;',
           f'    hmki:references {p_uri} ;',
           f'    epig:subject {p_uri} ;']
    if cp.get('position'):
        out.append(f'    epig:positionText {_lit(cp["position"])} ;')
    if cp.get('position_normalized'):
        out.append(f'    epig:positionNormalized {_lit(cp["position_normalized"])} ;')
    if cp.get('position_abstract'):
        out.append(f'    epig:positionAbstract {_lit(cp["position_abstract"])} ;')
    if cp.get('position_type'):
        out.append(f'    epig:positionType {_position_type_uri(cp["position_type"])} ;')
    # 官職の統制語彙（classify_position.py）。全659種のうち主要な
    # 52種のみを定義しているため、対応がない役職には付与しない。
    if cp.get('position_canonical'):
        out.append(f'    epig:positionCanonical <{EPIGP_NS}{cp["position_canonical"]}> ;')
    if cp.get('position_tier'):
        out.append(f'    epig:positionTier <{EPIGP_NS}tier_{cp["position_tier"]}> ;')
    if cp.get('position_canonical_source'):
        out.append(f'    epig:positionCanonicalSource {_lit(cp["position_canonical_source"])} ;')
    if cp.get('victory_title'):
        out.append(f'    epig:victoryTitle {_lit(cp["victory_title"])} ;')
    if cp.get('position_description'):
        out.append(f'    epig:positionDescription {_lit(cp["position_description"])} ;')
    if cp.get('order') is not None:
        out.append(f'    epig:order {_int_lit(cp["order"])} ;')
    if cp.get('location') is not None:
        out.append(f'    epig:location {_lit(cp["location"])} ;')
        if cp.get('location_normalized'):
            out.append(f'    epig:locationNormalized {_lit(cp["location_normalized"])} ;')
        if cp.get('location_evidence'):
            out.append(f'    epig:locationEvidence {_lit(cp["location_evidence"])} ;')
    return out


def _build_career_statements(record: dict, hist: RecordHistory) -> tuple[list[str], list[str]]:
    """
    Emit versioned epig:CareerStatement nodes.

    版は変更記録から作る: 経歴が最初に現れた行為の直後の状態が _v0、その後その経歴
    （persons[p].career_path[c]）の値を変えた行為ごとに _v1, _v2 …。各版はその行為の
    直後の値を持ち、prov:wasRevisionOf で前の版を、prov:wasGeneratedBy でその行為を指す。
    Adjacent positions in each person's career are linked latest-to-latest with
    epig:careerMentionedBefore, in epig:order order.
    Returns (lines, latest_uris) where latest_uris[i] is the most recent version URI
    for statement slot i — used by build_source_graph for hmkp:mentions.
    """
    edcs_id = record.get('edcs_id', 'Unknown')
    lines: list[str] = []
    latest_uris: list[str] = []
    i = 0

    for pi, person in enumerate(record.get('persons', [])):
        if person.get('person_name', '') in ('Parse Error', 'Error', 'No Text'):
            continue
        if not person.get('has_career'):
            continue

        p_id  = person.get('person_id', 0)
        p_uri = _eref_person(edcs_id, p_id)

        career_path = person.get('career_path', [])
        if career_path and isinstance(career_path[0], dict):
            career_sorted = sorted(career_path, key=lambda x: x.get('order', 0))
        else:
            career_sorted = [{'position': p, 'order': idx}
                             for idx, p in enumerate(career_path)]

        person_latest: list[str] = []
        for cp in career_sorted:
            j = _index_of(career_path, cp)
            j = j if j >= 0 else cp.get('order', 0)
            path = f'persons[{pi}].career_path[{j}]'

            def locate(state, path=path, j=j):
                el = change_log.get_at(state, path, None)
                if el is None or isinstance(el, dict):
                    return el
                return {'position': el, 'order': j}

            latest = _emit_versions(
                lines, hist, hist.versions(locate, [path]),
                lambda v, i=i: _mk_career(edcs_id, i, v),
                lambda el, uri, p_uri=p_uri: (_career_body(el, p_uri), []))

            latest_uris.append(latest)
            person_latest.append(latest)
            _STMT_PATHS[latest] = [path]
            i += 1

        # 言及順: 同一人物の経歴で隣り合う役職を最新版どうしで結ぶ。
        # hmkp:mentions と同じく最新版のみを対象とし、旧版の順序は epig:order で辿る。
        for prev_uri, next_uri in zip(person_latest, person_latest[1:]):
            lines.append(f'  {prev_uri} epig:careerMentionedBefore {next_uri} .')
        if len(person_latest) > 1:
            lines.append('')

    return lines, latest_uris


# ── FundingType helpers ───────────────────────────────────────────────────────

# Ordered by specificity: more specific patterns first.
_FUNDING_PATTERNS: list[tuple[str, str]] = [
    # Latin expressions
    (r'\bex\s+usuris?\b|\bex\s+reditu\b|\bex\s+reditibus\b', 'interest'),
    (r'\btestamento\b|\bex\s+testamento\b', 'bequest'),
    (r'\bex\s+summa\s+honoraria\b|\bob\s+honorem\b|\bob\s+honor(is|em)\b', 'honorarium'),
    (r'\bpecunia\s+publica\b|\bde\s+publico\b', 'public'),
    (r'\bsua\s+pecunia\b|\bex\s+sua\b|\bde\s+sua\s+pecunia\b|\bimpensa\s+sua\b'
     r'|\bsua\s+impensa\b|\bex\s+sua\s+liberalitate\b|\bsuis\s+sumptibus\b', 'private'),
    (r'\bex\s+mult[ia]\b', 'fine'),
    # English paraphrase in notes field (LLM output) — match only when
    # the phrase indicates the SOURCE of funding, not an intended outcome.
    (r'\bfunded\s+(annually\s+)?from\s+(the\s+)?interest\b'
     r'|\bfrom\s+(the\s+)?interest\b|\bex\s+usuris\b', 'interest'),
    (r'\bbequest\b|\bby\s+will\b|\bby\s+testament\b', 'bequest'),
    (r'\bhonorarium\b|\bsumma\s+honoraria\b', 'honorarium'),
    (r'\bpublic\s+fund', 'public'),
    (r'\bown\s+(money|funds|expense)\b|\bprivate\s+fund', 'private'),
]


def _benef_evidence_text(benef: dict) -> str:
    return ' '.join(filter(None, [
        benef.get('cost', '') or '',
        benef.get('notes', '') or '',
        benef.get('benefaction_text', '') or '',
    ])).lower()


def _infer_funding_types(benef: dict) -> list[str]:
    """
    Return a deduplicated list of epigf: local names inferred from cost/notes fields.

    Returns an empty list when nothing matches: absence of evidence is recorded as
    absence, not as an explicit epigf:unknown assertion.
    """
    import re as _re
    text = _benef_evidence_text(benef)
    seen: set[str] = set()
    found = []
    for pattern, key in _FUNDING_PATTERNS:
        if key not in seen and _re.search(pattern, text, _re.IGNORECASE):
            seen.add(key)
            found.append(key)
    return found


def _infer_recurrence(benef: dict) -> str | None:
    """
    Infer 'annual' / 'perpetual' from attested formulae, else None.

    Inscriptions are elliptic: a benefaction with no recurrence formula is not
    thereby a one-off, so an unattested case yields None and the property is
    omitted rather than asserted as 'once'.
    """
    text = _benef_evidence_text(benef)
    if any(k in text for k in ('quoque anno', 'quotannis', 'singulis annis')):
        return 'annual'
    if 'in perpetuum' in text or 'perpetuo' in text or 'perpetual' in text:
        return 'perpetual'
    return None


def _benef_body(edcs_id: str, benef: dict, mk_uri: str, agent_uris: list,
                recip_p_ids: list, recip_c_ids: list) -> tuple[list[str], list[str]]:
    """BenefactionStatement の述語の行と、対象物ごとのノードの行。"""
    out: list[str] = ['    a epig:BenefactionStatement ;']
    obj_lines: list[str] = []
    for a_uri in agent_uris:
        out.append(f'    hmki:references {a_uri} ;')
        out.append(f'    epig:agent {a_uri} ;')
    for rp_id in recip_p_ids:
        r_uri = _eref_person(edcs_id, rp_id)
        out.append(f'    hmki:references {r_uri} ;')
        out.append(f'    epig:recipient {r_uri} ;')
    for rc_id in recip_c_ids:
        r_uri = _eref_community(edcs_id, rc_id)
        out.append(f'    hmki:references {r_uri} ;')
        out.append(f'    epig:recipient {r_uri} ;')
    if benef.get('benefaction_type'):
        out.append(f'    epig:benefactionType {_lit(benef["benefaction_type"])} ;')
    if benef.get('benefaction_text'):
        out.append(f'    epig:benefactionText {_lit(benef["benefaction_text"])} ;')
    if benef.get('object'):
        out.append(f'    epig:objectText {_lit(benef["object"])} ;')
    if benef.get('object_type'):
        out.append(f'    epig:objectType {_lit(benef["object_type"])} ;')
    # Object categories (classify_object_category.py).  The controlled
    # vocabulary lives on benefactions[].objects[], not on the scalar
    # object_type above: objects[] is the post-enrichment split and is what
    # the classifier actually ran over.
    #
    # Only emit the category onto the statement itself when the benefaction
    # names a single object.  501 benefactions list several objects and 135
    # of those span more than one category; flattening them here would pair
    # every category with every subtype and silently corrupt the data.  Such
    # benefactions get their categories on per-object nodes instead, so that
    # each category keeps its own subtype and source.
    objs = benef.get('objects') or []
    classified = [o for o in objs if o.get('object_category')]
    if len(classified) == 1:
        obj = classified[0]
        out.append(f'    epig:objectCategory <{EPIGO_NS}{obj["object_category"]}> ;')
        if obj.get('object_subtype'):
            out.append(f'    epig:objectSubtype <{EPIGO_NS}{obj["object_subtype"]}> ;')
        if obj.get('object_category_source'):
            out.append(f'    epig:objectCategorySource {_lit(obj["object_category_source"])} ;')
    elif len(classified) > 1:
        for n, obj in enumerate(classified):
            o_uri = f'{mk_uri[:-1]}/object/{n}>'
            out.append(f'    epig:hasObjectStatement {o_uri} ;')
            obj_lines.append(f'  {o_uri}')
            obj_lines.append(f'    a epig:BenefactionObjectStatement ;')
            if obj.get('object'):
                obj_lines.append(f'    epig:objectText {_lit(obj["object"])} ;')
            if obj.get('object_type'):
                obj_lines.append(f'    epig:objectType {_lit(obj["object_type"])} ;')
            obj_lines.append(
                f'    epig:objectCategory <{EPIGO_NS}{obj["object_category"]}> ;')
            if obj.get('object_subtype'):
                obj_lines.append(
                    f'    epig:objectSubtype <{EPIGO_NS}{obj["object_subtype"]}> ;')
            if obj.get('object_category_source'):
                obj_lines.append(
                    f'    epig:objectCategorySource '
                    f'{_lit(obj["object_category_source"])} ;')
            obj_lines[-1] = obj_lines[-1][:-1].rstrip() + ' .'
            obj_lines.append('')
    if benef.get('cost'):
        out.append(f'    epig:costOriginalText {_lit(benef["cost"])} ;')
    if benef.get('cost_numeric') is not None:
        try:
            out.append(f'    epig:costNumeric {_int_lit(benef["cost_numeric"])} ;')
        except (ValueError, TypeError):
            out.append(f'    epig:costNumeric {_lit(str(benef["cost_numeric"]))} ;')
        if benef.get('cost_unit'):
            out.append(f'    epig:costUnit {_lit(benef["cost_unit"])} ;')
    if benef.get('cost_conversion_reasoning'):
        out.append(f'    epig:costConversionReasoning {_lit(benef["cost_conversion_reasoning"])} ;')

    # Funding provenance (ex sua pecunia / ex testamento / pecunia publica …).
    # Only emitted when the inscription text actually supports it: an
    # unmatched benefaction gets no fundingType rather than epigf:unknown,
    # and recurrence is omitted unless a formula attests it.
    funding_keys = _infer_funding_types(benef)
    for key in funding_keys:
        out.append(f'    epig:fundingType <{EPIGF_NS}{key}> ;')
    # Evidence is only evidence of something: without a matched fundingType the
    # cost/notes text is a description of the gift, not of where the money came
    # from, so it would misrepresent the ontology's intent to record it here.
    if funding_keys:
        funding_evidence = ' | '.join(
            p for p in (benef.get('cost', ''), benef.get('notes', '')) if p
        )
        if funding_evidence:
            out.append(f'    epig:fundingEvidence {_lit(funding_evidence)} ;')
    recurrence = _infer_recurrence(benef)
    if recurrence:
        out.append(f'    epig:recurrence {_lit(recurrence)} ;')
    return out, obj_lines


def _build_benefaction_statements(record: dict, hist: RecordHistory) -> tuple[list[str], list[str]]:
    """
    Emit versioned epig:BenefactionStatement nodes.

    版は変更記録から作る（_build_career_statements と同じ）。費用の数値化・対象物の
    分割・受益者の特定・対象物の分類など、恵与の値を変えた行為ごとに版ができる。
    Returns (lines, latest_uris) where latest_uris[i] is the most recent version URI
    for statement slot i — used by build_source_graph for hmkp:mentions.
    """
    edcs_id = record.get('edcs_id', 'Unknown')
    lines: list[str] = []
    latest_uris: list[str] = []
    i = 0

    def recip_communities(benef):
        # recipient_communities は enrich が付与した受益者。community_id が null の
        # もの（碑文中の共同体一覧に対応先がないもの）は URI を作れないため除く。
        return [rc.get('community_id') for rc in (benef.get('recipient_communities') or [])
                if rc.get('community_id') is not None]

    # Always use persons[].benefactions as primary source — it contains enriched
    # fields (cost_numeric, objects, recipient_communities) that top-level lacks.
    # When no person-level benefactions exist, fall back to top-level benefactions.
    #
    # Deduplication: when the same physical act (same object + benefaction_type)
    # appears under multiple persons, merge into one BenefactionStatement with
    # all agents listed.  The first occurrence is the canonical benef dict.
    raw_person_benefactions = []
    benef_paths: dict = {}     # id(benef) -> JSON path
    for pi, person in enumerate(record.get('persons', [])):
        if person.get('person_name', '') in ('Parse Error', 'Error', 'No Text'):
            continue
        p_uri = _eref_person(edcs_id, person.get('person_id', 0))
        for bj, benef in enumerate(person.get('benefactions', [])):
            raw_person_benefactions.append((benef, p_uri))
            benef_paths[id(benef)] = f'persons[{pi}].benefactions[{bj}]'

    from collections import OrderedDict
    merged: 'OrderedDict[tuple, tuple]' = OrderedDict()
    merged_paths: dict = {}    # id(canonical benef) -> JSON paths of the merged acts
    for benef, p_uri in raw_person_benefactions:
        key = (benef.get('benefaction_type', ''), benef.get('object', ''))
        if key not in merged:
            merged[key] = (benef, [])
            merged_paths[id(benef)] = []
        if p_uri not in merged[key][1]:
            merged[key][1].append(p_uri)
        merged_paths[id(merged[key][0])].append(benef_paths[id(benef)])

    for benef, agent_uris in merged.values():
        paths = merged_paths[id(benef)]
        latest = _emit_versions(
            lines, hist,
            hist.versions(lambda st, p=paths[0]: change_log.get_at(st, p, None), paths),
            lambda v, i=i: _mk_benefaction(edcs_id, i, v),
            lambda el, uri, agents=agent_uris: _benef_body(
                edcs_id, el, uri, agents, [], recip_communities(el)))
        latest_uris.append(latest)
        _STMT_PATHS[latest] = paths
        i += 1

    top_benefactions = record.get('benefactions', [])
    if not merged and top_benefactions:
        for k, _ in enumerate(top_benefactions):
            path = f'benefactions[{k}]'

            def body(el, uri):
                agent_p_id = el.get('agent_person_id')
                agent_c_id = el.get('agent_community_id')
                agents = ([_eref_person(edcs_id, agent_p_id)] if agent_p_id is not None
                          else [_eref_community(edcs_id, agent_c_id)] if agent_c_id is not None
                          else [])
                return _benef_body(edcs_id, el, uri, agents, el.get('recipient_person_ids', []),
                                   el.get('recipient_community_ids', []))

            latest = _emit_versions(
                lines, hist,
                hist.versions(lambda st, p=path: change_log.get_at(st, p, None), [path]),
                lambda v, i=i: _mk_benefaction(edcs_id, i, v), body)
            latest_uris.append(latest)
            _STMT_PATHS[latest] = [path]
            i += 1

    return lines, latest_uris


def _rel_ident(rel: dict) -> tuple:
    return (rel.get('source_person_id'), rel.get('target_person_id'),
            rel.get('target_community_id'))


def _is_community_dedication(rel: dict) -> bool:
    """主体の人物がなく、共同体が奉献者である関係か。"""
    return (rel.get('source_person_id') is None and rel.get('target_community_id') is not None
            and rel.get('type') == 'dedication'
            and rel.get('property') in ('dedicator', 'person-who-erected'))


def _build_relationship_statements(record: dict, hist: RecordHistory) -> tuple[list[str], list[str]]:
    """
    Emit versioned epig:RelationshipStatement nodes from person_relationships.

    関係は再抽出でリストごと作り直されることがあり、位置では前の版と対応しない。
    そのため前の時点の関係は「誰から誰（どの共同体）への関係か」で探す。同じ組が
    複数あれば property が同じものを優先する。中身が変わった行為ごとに版ができ、
    再抽出で一度消えて戻された関係（restore_community_relationships）は、
    抽出時と同じ中身なので抽出の版のまま残る。

    source_person_id が空の奉献は、共同体（target_community_id）が奉献者である。
    epig:source を共同体、epig:target を奉献の相手の人物とする（相手の人物がなければ
    target は出さない）。番号は人物が主体の関係の後に振り、既存の URI を変えない。

    Returns (lines, latest_uris) where latest_uris[i] is the most recent version URI
    for statement slot i — used by build_source_graph for hmkp:mentions.
    """
    edcs_id = record.get('edcs_id', 'Unknown')
    lines: list[str] = []
    latest_uris: list[str] = []
    rel_key = 'person_relationships' if 'person_relationships' in record else 'relationships'
    rels = record.get(rel_key, [])
    i = 0

    def body(rel_dict, uri):
        src_p_id = rel_dict.get('source_person_id')
        tgt_p_id = rel_dict.get('target_person_id')
        tgt_c_id = rel_dict.get('target_community_id')
        if src_p_id is None:
            src_uri = _eref_community(edcs_id, tgt_c_id)
            tgt_uri = _eref_person(edcs_id, tgt_p_id) if tgt_p_id is not None else None
        else:
            src_uri = _eref_person(edcs_id, src_p_id)
            tgt_uri = (_eref_person(edcs_id, tgt_p_id) if tgt_p_id is not None
                       else _eref_community(edcs_id, tgt_c_id))
        out = ['    a epig:RelationshipStatement ;']
        out += [f'    hmki:references {u} ;' for u in (src_uri, tgt_uri) if u]
        out.append(f'    epig:source {src_uri} ;')
        if tgt_uri:
            out.append(f'    epig:target {tgt_uri} ;')
        if rel_dict.get('type'):
            out.append(f'    epig:relationshipType {_lit(rel_dict["type"])} ;')
        if rel_dict.get('property'):
            out.append(f'    epig:relationshipProperty {_lit(rel_dict["property"])} ;')
        if rel_dict.get('property_text'):
            out.append(f'    epig:evidence {_lit(rel_dict["property_text"])} ;')
        return out, []

    for k, rel in sorted(enumerate(rels), key=lambda kr: kr[1].get('source_person_id') is None):
        if rel.get('source_person_id') is None and not _is_community_dedication(rel):
            _WARN['主体を決められない関係（出さない）'] += 1
            continue
        if rel.get('target_person_id') is None and rel.get('target_community_id') is None:
            continue
        ident, prop = _rel_ident(rel), rel.get('property')

        def locate(state, k=k, ident=ident, prop=prop):
            lst = state.get(rel_key) or []
            if k < len(lst) and isinstance(lst[k], dict) and _rel_ident(lst[k]) == ident \
                    and lst[k].get('property') == prop:
                return lst[k]
            same = [r for r in lst if isinstance(r, dict) and _rel_ident(r) == ident]
            return next((r for r in same if r.get('property') == prop), same[0] if same else None)

        path = f'{rel_key}[{k}]'
        latest = _emit_versions(lines, hist, hist.versions(locate, [path]),
                                lambda v, i=i: _mk_relationship(edcs_id, i, v), body)
        latest_uris.append(latest)
        _STMT_PATHS[latest] = [path]
        i += 1

    return lines, latest_uris


# ── History graph (superseded values) ─────────────────────────────────────────

# JSON field -> RDF predicate for superseded EntityReference attributes in the
# history graph.  Statements (career, benefaction) carry their own _vN chain.
# An attribute without an entry here is still emitted, as prov:value (JSON).
HISTORY_FIELD_PREDICATE = {
    'persons[].person_name':                       'hmki:surfaceForm',
    'persons[].person_name_readable':              'rdfs:label',
    'persons[].praenomen':                         'epig:praenomen',
    'persons[].nomen':                             'epig:nomen',
    'persons[].cognomen':                          'epig:cognomen',
    'persons[].person_name_normalized':            'hmki:normalizedForm',
    'persons[].gender':                            'epig:gender',
    'persons[].gender_evidence':                   'epig:genderEvidence',
    'persons[].ethnicity':                         'epig:ethnicity',
    'persons[].ethnicity_evidence':                'epig:ethnicityEvidence',
    'persons[].social_status':                     'epig:socialStatus',
    'persons[].social_status_evidence':            'epig:socialStatusEvidence',
    'persons[].social_statuses':                   'epig:hasSocialStatusStatement',
    'career_path[].position_canonical':            'epig:positionCanonical',
    'career_path[].position_tier':                 'epig:positionTier',
    'career_path[].position_canonical_source':     'epig:positionCanonicalSource',
    'career_path[].victory_title':                 'epig:victoryTitle',
    'persons[].social_status_source':              'epig:socialStatusSource',
    'benefactions[].objects[].object_category':    'epig:objectCategory',
    'benefactions[].objects[].object_subtype':     'epig:objectSubtype',
    'benefactions[].objects[].object_category_source': 'epig:objectCategorySource',
    'persons[].age_at_death':                      'epig:ageAtDeath',
    'persons[].age_at_death_evidence':             'epig:ageAtDeathEvidence',
    'persons[].divinity':                          'epig:isDivinity',
    'persons[].divinity_type':                     'epig:divinityType',
    'persons[].divinity_classification_reasoning': 'epig:divinityClassificationReasoning',
    'communities[].community_name':                'hmki:surfaceForm',
    'communities[].community_name_normalized':     'hmki:normalizedForm',
    'communities[].community_type':                'epig:communityType',
    'communities[].evidence':                      'epig:evidence',
}

def _history_value_literal(field_label: str, value) -> str | None:
    """Render a superseded scalar value using the same datatype as the live triple."""
    if value is None or value == '' or value == []:
        return None
    if field_label == 'persons[].divinity':
        return f'"{str(value).lower()}"^^xsd:boolean'
    if field_label == 'persons[].age_at_death':
        try:
            return _int_lit(int(value))
        except (TypeError, ValueError):
            return None
    return _lit(value)


# EntityReference の下にあるが、参照の属性ではなく別の言明として版を持つもの
_REF_STATEMENT_KEYS = {'persons': ('career_path', 'benefactions'), 'communities': ()}


def _time_lit(ts: str) -> str:
    return _dt_lit(ts) if 'T' in ts else f'"{ts}"^^<{XSD_NS}date>'


def build_history_graph(record: dict, hist: RecordHistory) -> list[str]:
    """
    Emit superseded EntityReference values into an append-only history graph.

    EntityReference URIs are stable (hundreds of statements cite them), so they
    cannot mint _vN successors the way statements do; the current value is on the
    reference and every replaced value becomes its own prov:Entity here, tied to
    the reference by prov:specializationOf.

    旧値は変更記録から作る: 人物・共同体の属性を変えた行為ごとに、変わる前の値を
    一つの状態として出す。prov:wasGeneratedBy はその値を最後に作った行為、
    prov:wasInvalidatedBy は値を変えた行為。述語の対応がない属性や、リスト・dict の
    値は prov:value に JSON で入れ、rdfs:label に属性の型を書く（捨てない）。
    """
    acts = hist.acts
    if hist.broken or len(acts) < 2:
        return []
    edcs_id = record.get('edcs_id', 'Unknown')
    out: list[str] = []

    def act_time(i):
        return change_log.act_time(acts[i])

    for coll, kind, eref in (('persons', 'person', _eref_person),
                             ('communities', 'community', _eref_community)):
        skip = _REF_STATEMENT_KEYS[coll]
        for idx, cur in enumerate(record.get(coll) or []):
            ref_id = cur.get('person_id' if kind == 'person' else 'community_id', idx)
            ref_uri = eref(edcs_id, ref_id)
            scope = f'{coll}[{idx}]'
            seen: dict = defaultdict(int)
            prev = None
            for i, act in enumerate(acts):
                if not hist.t.known(i):
                    continue
                ch = act.get('changes')
                if prev is not None and ch and any(
                        change_log.touches(c, scope) for c in change_log.changed_paths(ch)):
                    before = change_log.get_at(hist.t.state_after(prev), scope, None)
                    after = change_log.get_at(hist.t.state_after(i), scope, None)
                    if isinstance(before, dict):
                        after = after if isinstance(after, dict) else {}
                        for attr in sorted(before):
                            if attr in skip:
                                continue
                            old = before[attr]
                            if attr in after and after[attr] == old:
                                continue
                            if old is None or old == '' or old == []:
                                continue
                            label = f'{coll}[].{attr}'
                            n = seen[attr]
                            seen[attr] = n + 1
                            st_uri = f'<{ENTITYREF_NS}{_safe_id(edcs_id)}/{kind}/{ref_id}/{attr}/{n}>'
                            out.append(f'  {st_uri}')
                            out.append('    a prov:Entity ;')
                            out.append(f'    prov:specializationOf {ref_uri} ;')
                            pred = HISTORY_FIELD_PREDICATE.get(label)
                            lit = (_history_value_literal(label, old)
                                   if pred and not isinstance(old, (list, dict)) else None)
                            if lit is not None:
                                out.append(f'    {pred} {lit} ;')
                            else:
                                out.append(f'    prov:value {_lit(json.dumps(old, ensure_ascii=False, sort_keys=True))} ;')
                                out.append(f'    rdfs:label {_lit(label)} ;')
                            producer = hist.t.last_toucher(f'{scope}.{attr}', i)
                            if producer is not None:
                                out.append(f'    prov:wasGeneratedBy {hist.act_uri(producer)} ;')
                                if act_time(producer):
                                    out.append(f'    prov:generatedAtTime {_start_lit(act_time(producer))} ;')
                            out.append(f'    prov:wasInvalidatedBy {hist.act_uri(i)} ;')
                            if n > 0:
                                out.append(f'    prov:wasRevisionOf <{ENTITYREF_NS}{_safe_id(edcs_id)}/'
                                           f'{kind}/{ref_id}/{attr}/{n - 1}> ;')
                            if act_time(i):
                                out.append(f'    prov:invalidatedAtTime {_start_lit(act_time(i))} ;')
                            _close(out)
                            out.append('')
                prev = i

    if not out:
        return []
    return [f'<{GRAPH_NS}{_safe_id(edcs_id)}/history> {{', ''] + out + ['}', '']


# ── Assessment status (docs/ASSESSMENT_STATUS_SPEC.md) ────────────────────────
#
# The status is computed outside the corpus by
# pipeline/evaluation/assessment/compute_assessment_status.py and attached here,
# where the JSON paths and the positional statement URIs are both known. It is
# written to its own graph and file (assessment_status.trig), not to all.trig,
# so it can be refreshed with DROP GRAPH + POST without a full reload.

ASSESSMENT_STATUS_PATH = (Path(__file__).resolve().parent.parent
                          / 'evaluation' / 'assessment' / 'assessment_status.json')
ASSESSMENT_GRAPH = f'<{GRAPH_NS}assessment-status>'
_ASSESSMENT: 'dict | None' = None          # edcs_id -> record status, or None if not loaded
_ASSESSMENT_LINES: list = []
_ASSESS_STATES = ['unassessed', 'llm_judged', 'human_reviewed', 'human_corrected']
# Sub-lists of a person/community that are separate statements, not attributes
# of the EntityReference itself.
_STATEMENT_KEYS = ('career_path', 'benefactions')


def _status_uri(state: str) -> str:
    return f'hmkia:status_{state}'


def _group_status(fields: dict, prefixes: list, exclude: tuple = ()) -> 'tuple | None':
    """(lowest state, highest stale_from or None) over the fields under `prefixes`."""
    lo, stale = None, None
    for path, f in fields.items():
        if not any(path == p or path.startswith(p + '.') or path.startswith(p + '[')
                   for p in prefixes):
            continue
        if exclude and any(path.startswith(p + '.' + k) for p in prefixes for k in exclude):
            continue
        r = _ASSESS_STATES.index(f['state'])
        lo = r if lo is None else min(lo, r)
        if 'stale_from' in f:
            s = _ASSESS_STATES.index(f['stale_from'])
            stale = s if stale is None else max(stale, s)
    if lo is None:
        return None
    return _ASSESS_STATES[lo], (_ASSESS_STATES[stale] if stale is not None and stale > lo else None)


# Worst first; mirrors judge_common.FIELD_OUTCOMES.
_JUDGE_OUTCOMES = ['major_incorrect', 'major_mixed', 'major_omission', 'major_uncertain',
                   'major_single', 'minor', 'no_finding']


def _group_outcome(items: dict, prefixes: list, exclude: tuple = ()) -> 'str | None':
    """Worst judge outcome over the fields / list paths under `prefixes`.

    `exclude` keys are statement sub-lists: their elements belong to the
    statements, but a finding on the list itself (an omission) stays here.
    """
    worst = None
    for path, f in items.items():
        if 'outcome' not in f:
            continue
        if not any(path == p or path.startswith(p + '.') or path.startswith(p + '[') for p in prefixes):
            continue
        if exclude and any(path.startswith(f'{p}.{k}[') for p in prefixes for k in exclude):
            continue
        r = _JUDGE_OUTCOMES.index(f['outcome'])
        worst = r if worst is None else min(worst, r)
    return None if worst is None else _JUDGE_OUTCOMES[worst]


def _outcome_triple(uri: str, outcome: 'str | None') -> list:
    return [f'  {uri} hmkia:judgeOutcome hmkia:outcome_{outcome} .'] if outcome else []


def _status_triples(uri: str, state: str, stale: 'str | None') -> list:
    out = [f'  {uri} hmkia:assessmentStatus {_status_uri(state)} .']
    if stale:
        out.append(f'  {uri} hmkia:staleAssessmentStatus {_status_uri(stale)} .')
    return out


def build_assessment_status_lines(record: dict) -> list:
    """Status triples for one record; statement URIs come from _STMT_PATHS."""
    edcs_id = record.get('edcs_id', 'Unknown')
    insc = _insc(edcs_id)
    st = _ASSESSMENT.get(edcs_id)
    if st is None:
        return [f'  {insc} hmkia:assessmentStatus {_status_uri("unassessed")} .']

    fields = st.get('fields', {})
    judged = {**fields, **st.get('containers', {})}    # leaf fields + list/object findings
    lines = _status_triples(insc, st['status'], st.get('stale_from'))
    lines += _outcome_triple(insc, st.get('worst_outcome'))
    for pi, person in enumerate(record.get('persons', [])):
        uri = _eref_person(edcs_id, person.get('person_id', pi))
        g = _group_status(fields, [f'persons[{pi}]'], _STATEMENT_KEYS)
        if g:
            lines += _status_triples(uri, *g)
        lines += _outcome_triple(uri, _group_outcome(judged, [f'persons[{pi}]'], _STATEMENT_KEYS))
    for ci, comm in enumerate(record.get('communities', [])):
        uri = _eref_community(edcs_id, comm.get('community_id', ci))
        g = _group_status(fields, [f'communities[{ci}]'], _STATEMENT_KEYS)
        if g:
            lines += _status_triples(uri, *g)
        lines += _outcome_triple(uri, _group_outcome(judged, [f'communities[{ci}]'], _STATEMENT_KEYS))
    for uri, paths in _STMT_PATHS.items():
        g = _group_status(fields, paths) if paths else None
        if g:
            lines += _status_triples(uri, *g)
        if paths:
            lines += _outcome_triple(uri, _group_outcome(judged, paths))

    # One AssessmentAct per judge run / human review that counted.
    for ev in st.get('evidence', []):
        if ev['kind'] == 'llm_judge' and ev.get('counted'):
            act = f'<{ACTIVITY_NS}assessment/llm_judge-{_safe_id(ev["run_id"])}-{_safe_id(edcs_id)}>'
            lines += [f'  {act}', '    a hmkia:AssessmentAct ;',
                      '    epig:activityType "llm_judge" ;',
                      f'    hmkia:assesses {insc} ;']
            for model in sorted(m for m in (ev.get('models') or {}).values() if m):
                lines.append(f'    prov:wasAssociatedWith {_agent_uri(model)} ;')
            if ev.get('tier'):
                lines.append(f'    hmkia:assessmentOutcome {_lit(ev["tier"])} ;')
            if ev.get('worst_outcome'):
                lines.append(f'    hmkia:judgeOutcome hmkia:outcome_{ev["worst_outcome"]} ;')
            crit = None
            if ev.get('prompt_hash'):
                crit = f'<{ACTIVITY_NS}criterion/judge-prompt-{_safe_id(ev["prompt_hash"])}>'
                lines.append(f'    hico:hasInterpretationCriterion {crit} ;')
            fresh = ev.get('fresh', ev.get('fresh_fields', 0) > 0)
            lines.append(f'    hmkia:assessmentCurrent "{"true" if fresh else "false"}"^^xsd:boolean ;')
            lines.append(f'    prov:startedAtTime {_start_lit(ev["timestamp"])} .')
            if crit:
                lines += [f'  {crit} a hico:InterpretationCriterion ;',
                          f'    rdfs:label {_lit("judge prompt " + ev["prompt_hash"])} .']
        elif ev['kind'] == 'human_review':
            act = (f'<{ACTIVITY_NS}assessment/human_review-{_safe_id(ev.get("run_id") or "")}'
                   f'-{_safe_id(edcs_id)}-{_safe_id(ev.get("editor") or "")}>')
            agent = f'<{AGENT_NS}person/{_safe_id(ev.get("editor") or "unknown")}>'
            lines += [f'  {act}', '    a hmkia:AssessmentAct ;',
                      '    epig:activityType "human_review" ;',
                      f'    hmkia:assesses {insc} ;',
                      f'    prov:wasAssociatedWith {agent} ;']
            if 'fresh' in ev:
                lines.append(f'    hmkia:assessmentCurrent "{"true" if ev["fresh"] else "false"}"^^xsd:boolean ;')
            lines.append(f'    prov:startedAtTime {_start_lit(ev["timestamp"])} .')
            lines += [f'  {agent} a prov:Person ;',
                      f'    rdfs:label {_lit(ev.get("editor") or "unknown")} .']
    return lines


def build_intrinsic_graph(record: dict, llm_date: str, hist: RecordHistory
                          ) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    """Build the Claude/LLM TriG block (EntityReferences + *Statements).

    Returns (lines, career_latest, benefaction_latest, relationship_latest, community_uris)
    so that the caller can pass all URI lists to build_source_graph.
    community_uris contains one entityref URI per community (no versioning).
    """
    edcs_id   = record.get('edcs_id', 'Unknown')
    graph_uri = f'<{GRAPH_NS}{edcs_id}/claude/{llm_date}>'

    lines = [f'{graph_uri} {{', '']

    eref_lines = _build_entity_refs(record, hist)
    if eref_lines:
        lines += ['  # EntityReferences', ''] + eref_lines

    career_lines, career_latest = _build_career_statements(record, hist)
    if career_lines:
        lines += ['  # CareerStatements', ''] + career_lines

    benef_lines, benef_latest = _build_benefaction_statements(record, hist)
    if benef_lines:
        lines += ['  # BenefactionStatements', ''] + benef_lines

    rel_lines, rel_latest = _build_relationship_statements(record, hist)
    if rel_lines:
        lines += ['  # RelationshipStatements', ''] + rel_lines

    community_uris = [
        _eref_community(edcs_id, c.get('community_id', idx))
        for idx, c in enumerate(record.get('communities', []))
        if c.get('community_name', '')
    ]

    lines += ['}', '']
    return lines, career_latest, benef_latest, rel_latest, community_uris


# ── File-level processing ─────────────────────────────────────────────────────

def process_json_file(json_path: Path, output_path: Path, scrape_date: str,
                      researchers: 'list[dict]' = None) -> int:
    """Convert one career graph JSON file to a HIMIKO-aligned TriG file."""
    with open(json_path, encoding='utf-8') as f:
        data = json.load(f)
    if not isinstance(data, list):
        data = [data]

    all_activities = _collect_activities(data)
    extract_act_id, llm_date = _extract_act(all_activities)
    if not llm_date:
        llm_date = scrape_date

    parts: list[str] = [PREFIXES, '']

    # ── Provenance graph ──────────────────────────────────────────────────────
    prov_lines = build_provenance_graph(all_activities, researchers=researchers or [],
                                        revises=compute_revises(data))

    entity_link_lines: list[str] = []
    for record in data:
        entity_link_lines += build_entity_links(
            record, llm_date, scrape_date, extract_act_id)

    # Inject entity links before closing brace
    closing = prov_lines[-1]  # should be '}'
    prov_lines = prov_lines[:-1] + entity_link_lines + [closing, '']
    parts.append('\n'.join(prov_lines))

    # ── Per-record graphs ─────────────────────────────────────────────────────
    # Build intrinsic (statements) first so we know the latest-version URIs,
    # then build source so hmkp:mentions points to the latest version.
    for record in data:
        edcs_id = record.get('edcs_id', 'Unknown')
        if edcs_id == 'Unknown':
            continue

        _STMT_PATHS.clear()
        hist = RecordHistory(record)
        intrinsic_lines, career_latest, benef_latest, rel_latest, community_uris = \
            build_intrinsic_graph(record, llm_date, hist)
        if _ASSESSMENT is not None:
            _ASSESSMENT_LINES.extend(build_assessment_status_lines(record))

        source_lines = build_source_graph(
            record, scrape_date, career_latest, benef_latest, rel_latest, community_uris)

        parts.append('\n'.join(source_lines))
        parts.append('\n'.join(intrinsic_lines))

        history_lines = build_history_graph(record, hist)
        if history_lines:
            parts.append('\n'.join(history_lines))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(parts))

    return len(data)


# ── Directory iteration ───────────────────────────────────────────────────────

def iter_place_dirs(model_dir: Path):
    """Iterate place dirs, handling flat and province-layered structures."""
    for entry in sorted(model_dir.iterdir()):
        if not entry.is_dir():
            continue
        if any(entry.glob('*.json')):
            yield entry
        else:
            for sub in sorted(entry.iterdir()):
                if sub.is_dir():
                    yield sub


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(
        description='Generate HIMIKO-aligned TriG RDF from career graph JSON'
    )
    parser.add_argument('--model', '-m', default='claude',
                        help='Model subdirectory (default: claude)')
    parser.add_argument('--places', '-p', default=None,
                        help='Comma-separated place folder names to process (default: all)')
    parser.add_argument('--scrape-date', default='2026-01-15',
                        help='Date of EDCS scrape for graph URI (default: 2026-01-15)')
    parser.add_argument('--merge', action='store_true',
                        help='Also write a merged all.trig file')
    parser.add_argument('--input-dir', default=None,
                        help=f'Override input base dir (default: {INPUT_DIR})')
    parser.add_argument('--output-dir', default=None,
                        help=f'Override output base dir (default: {OUTPUT_DIR})')
    parser.add_argument(
        '--researcher', action='append', dest='researchers', default=[],
        metavar='NAME|URI[|ORCID]',
        help=(
            'Human researcher to record as responsible party. '
            'Format: "Display Name|http://...agent/person/id[|https://orcid.org/...]". '
            'Repeat for multiple researchers.'
        ),
    )
    parser.add_argument('--text-versions', default=str(TEXT_VERSIONS_PATH),
                        help='JSON of EDCS ID → current TextVersion URI (atag export_text_versions.py); '
                             'hmkp:mentions starts from these versions')
    parser.add_argument('--assessment-status', default=str(ASSESSMENT_STATUS_PATH),
                        help='assessment_status.json from compute_assessment_status.py; '
                             'written to <output>/<model>/assessment_status.trig '
                             '(skipped if the file does not exist)')
    args = parser.parse_args()

    global _ASSESSMENT
    status_path = Path(args.assessment_status)
    if status_path.exists():
        _ASSESSMENT = json.loads(status_path.read_text(encoding='utf-8'))['records']
    else:
        print(f'Assessment status not found ({status_path}); assessment_status.trig is not written.')

    # Parse --researcher arguments into dicts
    parsed_researchers: list[dict] = []
    for spec in args.researchers:
        parts_r = spec.split('|', 2)
        name  = parts_r[0].strip()
        uri   = parts_r[1].strip() if len(parts_r) > 1 else ''
        orcid = parts_r[2].strip() if len(parts_r) > 2 else ''
        if name and uri:
            parsed_researchers.append({'name': name, 'uri': uri, 'orcid': orcid})

    global PLEIADES_MAP, SIRAR_MAP, TEXT_VERSIONS
    PLEIADES_MAP = _load_pleiades_mapping()
    SIRAR_MAP = _load_sirar_mapping()
    TEXT_VERSIONS = json.loads(Path(args.text_versions).read_text(encoding='utf-8'))

    input_base = Path(args.input_dir) if args.input_dir else INPUT_DIR
    output_base = Path(args.output_dir) if args.output_dir else OUTPUT_DIR

    model_dir = input_base / args.model
    if not model_dir.exists():
        print(f'Error: input directory not found: {model_dir}')
        return 1

    place_dirs = list(iter_place_dirs(model_dir))
    if args.places:
        names = {p.strip() for p in args.places.split(',')}
        place_dirs = [d for d in place_dirs if d.name in names]
        if not place_dirs:
            print(f'No matching place dirs found: {args.places}')
            return 1

    print('=' * 70)
    print('HIMIKO-aligned RDF Generation')
    print('=' * 70)
    print(f'Model        : {args.model}')
    print(f'Input        : {model_dir}')
    print(f'Output       : {output_base / args.model}')
    print(f'Scrape date  : {args.scrape_date}')
    print(f'Places       : {len(place_dirs)}')
    print()

    total_files   = 0
    total_records = 0
    merge_parts   = [PREFIXES, ''] if args.merge else None

    for place_dir in place_dirs:
        province   = place_dir.parent.name
        place_name = place_dir.name

        for json_path in sorted(place_dir.glob('*.json')):
            if province == args.model:
                out_path = output_base / args.model / place_name / (place_name + '.trig')
            else:
                out_path = (output_base / args.model / province
                            / place_name / (place_name + '.trig'))

            try:
                n = process_json_file(json_path, out_path, args.scrape_date,
                                      researchers=parsed_researchers)
                print(f'  OK {place_name}  ({n} records) -> {out_path.relative_to(output_base)}')
                total_files   += 1
                total_records += n

                if merge_parts is not None:
                    with open(out_path, encoding='utf-8') as f:
                        content = f.read()
                    body = re.sub(r'^@prefix[^\n]*\n', '', content, flags=re.MULTILINE)
                    merge_parts.append(body)

            except Exception as e:
                print(f'  FAIL {place_name}: {e}')
                import traceback
                traceback.print_exc()

    if _ASSESSMENT is not None and _ASSESSMENT_LINES:
        status_out = output_base / args.model / 'assessment_status.trig'
        status_out.parent.mkdir(parents=True, exist_ok=True)
        with open(status_out, 'w', encoding='utf-8') as f:
            f.write('\n'.join([PREFIXES, '', f'{ASSESSMENT_GRAPH} {{', '']
                               + _ASSESSMENT_LINES + ['}', '']))
        print(f'Assessment status: {status_out}  ({len(_ASSESSMENT)} assessed records)')

    if args.merge and merge_parts:
        merge_path = output_base / args.model / 'all.trig'
        merge_path.parent.mkdir(parents=True, exist_ok=True)
        with open(merge_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(merge_parts))
        size_mb = merge_path.stat().st_size / (1024 * 1024)
        print(f'\nMerged file: {merge_path}  ({size_mb:.1f} MB)')

    if _WARN:
        print()
        for k, v in _WARN.most_common():
            print(f'  WARNING {v:7d}  {k}')
    print()
    print('=' * 70)
    print(f'Files written  : {total_files}')
    print(f'Records output : {total_records}')
    if _NO_VERSION:
        print(f'No text version (mentions omitted): {len(_NO_VERSION)} '
              f'e.g. {", ".join(sorted(_NO_VERSION)[:5])}')
    print('=' * 70)
    return 0


if __name__ == '__main__':
    sys.exit(main())
