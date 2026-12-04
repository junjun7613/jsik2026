"""
Shared utilities for _provenance metadata generation.

Each pipeline script in provenance/ calls these functions to attach
_provenance.activities to JSON records before writing output.

PROV-O mapping:
  activity_id  → <activity/{activity_id}>  (prov:Activity URI)
  script       → prov:wasAssociatedWith / epig:script
  model_id     → prov:wasAssociatedWith <agent/{model_id}>
  date         → prov:generatedAtTime
  generated_fields → the field types the activity may write
  changes          → paths it changed and their previous values (change_log.py)
"""

from datetime import datetime, timezone
from pathlib import Path

import change_log


# ── Model ID constants ────────────────────────────────────────────────────────

MODEL_IDS = {
    'claude':   'claude-sonnet-4-6',
    'gemini':   'gemini-3-pro-preview',
    'gpt':      'gpt-5.2-2025-12-11',
    'gpt-oss':  'gpt-oss:120b',
    'qwen3.5':  'qwen3.5:35b',
    'gemma4':   'gemma4:31b',
}


# ── Field ownership tables ────────────────────────────────────────────────────

EXTRACT_PERSON_FIELDS = [
    'person_id', 'person_name', 'person_name_readable',
    'praenomen', 'nomen', 'cognomen',
    'person_name_normalized', 'person_name_link',
    'social_status', 'social_status_evidence',
    'gender', 'gender_evidence',
    'ethnicity', 'ethnicity_evidence',
    'age_at_death', 'age_at_death_evidence',
    'has_career',
]

EXTRACT_CAREER_FIELDS = [
    'position', 'position_normalized', 'position_abstract',
    'position_type', 'position_description', 'order',
    'location', 'location_normalized', 'location_evidence',
]

EXTRACT_BENEFACTION_FIELDS = [
    'benefaction_type', 'object', 'object_type', 'object_description',
    'objects', 'benefaction_text', 'cost', 'notes',
]

EXTRACT_RECORD_FIELDS = [
    'communities', 'person_relationships', 'notes',
]

# Each tuple: (group_key, detector_fn, field_labels)
ENRICH_GROUPS = [
    (
        'divinity',
        lambda r: any('divinity' in p for p in r.get('persons', [])),
        ['persons[].divinity', 'persons[].divinity_type',
         'persons[].divinity_classification_reasoning'],
    ),
    (
        'vital_events',
        lambda r: any('life_events' in p for p in r.get('persons', [])),
        ['persons[].life_events', 'persons[].vital_events_reasoning'],
    ),
    (
        'cost',
        lambda r: any(
            'cost_numeric' in b
            for p in r.get('persons', [])
            for b in p.get('benefactions', [])
        ),
        ['benefactions[].cost_numeric', 'benefactions[].cost_unit',
         'benefactions[].cost_original', 'benefactions[].cost_conversion_reasoning'],
    ),
    (
        'career_location',
        lambda r: any(
            'location' in cp
            for p in r.get('persons', [])
            for cp in p.get('career_path', [])
        ),
        ['career_path[].location', 'career_path[].location_normalized',
         'career_path[].location_evidence'],
    ),
    (
        'benef_objects',
        lambda r: any(
            'objects' in b
            for p in r.get('persons', [])
            for b in p.get('benefactions', [])
        ),
        ['benefactions[].objects'],
    ),
    (
        'benef_recipients',
        lambda r: any(
            'recipient_communities' in b
            for p in r.get('persons', [])
            for b in p.get('benefactions', [])
        ),
        ['benefactions[].recipient_communities'],
    ),
    (
        'comm_benefactions',
        lambda r: any('benefactions' in c for c in r.get('communities', [])),
        ['communities[].benefactions'],
    ),
]

SCHEMA_FIX_PERSON_FIELDS = [
    'ethnicity', 'ethnicity_evidence',
    'person_name_normalized', 'person_name_link',
    'age_at_death', 'age_at_death_evidence',
]

SCHEMA_FIX_RELATIONSHIP_FIELDS = [
    'target_community_id', 'notes',
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def now_iso() -> str:
    """Return current UTC datetime as ISO 8601 string."""
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def make_activity_id(script: str, group: str, model_id: str, timestamp: str) -> str:
    """
    Build a URL-safe activity_id usable as prov:Activity URI.
    e.g. "extract_career_graph-extract-claude-sonnet-4-5-20250929-20260419T120000Z"
    """
    ts_compact = timestamp.replace(':', '').replace('-', '')
    model_safe = model_id.replace(' ', '-')
    script_stem = Path(script).stem
    parts = [script_stem]
    if group:
        parts.append(group)
    parts += [model_safe, ts_compact]
    return '-'.join(parts)


def extract_fields_list() -> list:
    return sorted(
        ['persons[].' + f for f in EXTRACT_PERSON_FIELDS]
        + ['career_path[].' + f for f in EXTRACT_CAREER_FIELDS]
        + ['benefactions[].' + f for f in EXTRACT_BENEFACTION_FIELDS]
        + EXTRACT_RECORD_FIELDS
    )


def schema_fix_fields_list() -> list:
    return sorted(
        ['persons[].' + f for f in SCHEMA_FIX_PERSON_FIELDS]
        + ['person_relationships[].' + f for f in SCHEMA_FIX_RELATIONSHIP_FIELDS]
    )


# ── Activity builders ─────────────────────────────────────────────────────────

def make_extract_activity(model_type: str, timestamp: str) -> dict:
    """Build the extract prov:Activity entry."""
    model_id = MODEL_IDS.get(model_type, model_type)
    return {
        'activity_id': make_activity_id(
            'extract_career_graph.py', 'extract', model_id, timestamp),
        'script': 'extract_career_graph.py',
        'type': 'extract',
        'model_type': model_type,
        'model_id': model_id,
        'timestamp': timestamp,
        'generated_fields': extract_fields_list(),
    }


def make_enrich_activity(group_key: str, field_labels: list,
                         model_id: str, timestamp: str) -> dict:
    """Build one enrich prov:Activity entry."""
    return {
        'activity_id': make_activity_id(
            'enrich_career_graphs.py', group_key, model_id, timestamp),
        'script': 'enrich_career_graphs.py',
        'type': f'enrich_{group_key}',
        'model_id': model_id,
        'timestamp': timestamp,
        'generated_fields': field_labels,
    }


def make_schema_fix_activity(timestamp: str) -> dict:
    """Build the schema_fix prov:Activity entry (no LLM model)."""
    return {
        'activity_id': make_activity_id(
            'fix_and_export.py', 'schema_fix', 'none', timestamp),
        'script': 'validation/fix_and_export.py',
        'type': 'schema_fix',
        'model_id': None,
        'timestamp': timestamp,
        'generated_fields': schema_fix_fields_list(),
    }


# ── Record-level provenance attachment ───────────────────────────────────────
#
# activity は追記のみで、消したり置き換えたりしない。各 activity には、その処理が
# 変えた箇所と変える前の値（changes）を付ける。記録と復元は change_log.py、
# 仕様は docs/CHANGE_LOG_SPEC.md。

def attach_extract_provenance(record: dict, model_type: str, timestamp: str) -> dict:
    """
    抽出（作成）の activity を付ける。

    activity をまだ持たないレコードだけが対象: 既存の career_graphs からの写しなど、
    すでに記録のあるレコードには付けない（作成の記録は一つ）。
    """
    if (record.get('_provenance') or {}).get('activities'):
        return record
    change_log.commit(record, None, make_extract_activity(model_type, timestamp))
    return record


def enrich_activities(applied_groups: dict, model_id: str) -> list:
    """{group_key: timestamp} から enrich の activity を作る（commit_grouped に渡す）。"""
    out = []
    for group_key, labels in ((g, fl) for g, _, fl in ENRICH_GROUPS):
        if group_key in applied_groups:
            out.append(make_enrich_activity(group_key, labels, model_id,
                                            applied_groups[group_key]))
    return out


def schema_fix_activity(timestamp: str) -> dict:
    return make_schema_fix_activity(timestamp)


# ── Value fingerprints (assessment status) ────────────────────────────────────
#
# An assessment (LLM judge, human review, manual edit) is tied to the value it
# looked at, not to an RDF URI: statement URIs are positional and can point to
# different content after a rebuild. The writers record these fingerprints and
# compute_assessment_status.py compares them with the current values.
# See docs/ASSESSMENT_STATUS_SPEC.md.

def field_fingerprint(value) -> str:
    """12-hex fingerprint of one JSON value (canonical JSON, keys sorted)."""
    import hashlib
    import json
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]


def leaf_fingerprints(value, path: str) -> dict:
    """{leaf path: fingerprint} for every scalar under `value` at `path`.

    Paths use the judge/edit notation: persons[0].career_path[2].position_tier.
    An empty list or object is recorded as a leaf of its own.
    """
    out = {}

    def walk(v, p):
        if isinstance(v, dict) and v:
            for k, sub in v.items():
                walk(sub, f'{p}.{k}')
        elif isinstance(v, list) and v:
            for i, sub in enumerate(v):
                walk(sub, f'{p}[{i}]')
        else:
            out[p] = field_fingerprint(v)

    walk(value, path)
    return out
