#!/usr/bin/env python3
"""
Provenance-aware wrapper for enrich_career_graphs.py.

Runs the same enrichment logic as the original script, but:
- Captures a real-time timestamp at the moment each enrich group's fields are written.
- Attaches _provenance activities (one per group detected) to each record.

Output goes to provenance/modified_career_graphs/ (never modifies the originals).

Usage:
    python provenance/enrich_career_graphs.py --model claude
    python provenance/enrich_career_graphs.py --model claude --province Africa_proconsularis
    python provenance/enrich_career_graphs.py --model claude --places "Place1,Place2"
    python provenance/enrich_career_graphs.py --model claude --skip-cost
"""

import importlib.util as _ilu
import json
import os
import sys
import argparse
from pathlib import Path
from anthropic import Anthropic
from dotenv import load_dotenv
from tqdm import tqdm
import ollama

# Resolve pipeline root and add to path for imports
SCRIPT_DIR = Path(__file__).parent          # pipeline/provenance/
PIPELINE_DIR = SCRIPT_DIR.parent            # pipeline/
sys.path.insert(0, str(PIPELINE_DIR))

def _load_pipeline_module(name):
    """Load a module from PIPELINE_DIR by name, bypassing sys.path shadowing."""
    spec = _ilu.spec_from_file_location(name, PIPELINE_DIR / f"{name}.py")
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

_enrich_mod = _load_pipeline_module('enrich_career_graphs')
_extract_mod = _load_pipeline_module('extract_career_graph')

call_llm          = _extract_mod.call_llm
OLLAMA_MODEL_NAMES = _extract_mod.OLLAMA_MODEL_NAMES
OLLAMA_TIMEOUT    = _extract_mod.OLLAMA_TIMEOUT

iter_place_dirs               = _enrich_mod.iter_place_dirs
classify_divinity             = _enrich_mod.classify_divinity
extract_vital_events          = _enrich_mod.extract_vital_events
extract_numeric_cost          = _enrich_mod.extract_numeric_cost
extract_career_location       = _enrich_mod.extract_career_location
split_benefaction_objects     = _enrich_mod.split_benefaction_objects
extract_benefaction_recipient = _enrich_mod.extract_benefaction_recipient
extract_community_benefactions = _enrich_mod.extract_community_benefactions
normalize_place               = _enrich_mod.normalize_place
PLACE_NORMALIZED              = _enrich_mod.PLACE_NORMALIZED
PLACE_PLEIADES                = _enrich_mod.PLACE_PLEIADES
from _provenance_utils import (
    now_iso,
    attach_extract_provenance,
    enrich_activities,
    make_enrich_activity,
    MODEL_IDS,
)
import change_log

load_dotenv()

CAREER_GRAPHS_DIR = SCRIPT_DIR / 'career_graphs'
OUTPUT_DIR = SCRIPT_DIR / 'modified_career_graphs'


# ── File-level enrichment ─────────────────────────────────────────────────────

def enrich_career_graph_file(
        input_path, output_path, client, model_id,
        skip_cost=False, skip_divinity=False, skip_vital_events=False,
        skip_community_benefactions=False, skip_benefaction_recipients=False,
        skip_career_locations=False, skip_benefaction_objects=False,
        save_interval=10, force_reprocess=False):
    """
    Enrich all inscriptions in one JSON file and attach _provenance per group.

    For each inscription a fresh timestamp is captured immediately after each
    enrich group writes its fields.  This means the timestamp reflects the
    actual processing moment, not a batch-level start time.
    """
    print(f"  Processing: {input_path.name}")

    with open(input_path, encoding='utf-8') as f:
        data = json.load(f)

    # Resume: load existing output
    existing_data = {}
    processed_edcs_ids = set()
    if output_path.exists() and not force_reprocess:
        print("    Found existing output file, loading processed inscriptions...")
        try:
            with open(output_path, encoding='utf-8') as f:
                existing_output = json.load(f)
            for item in existing_output:
                eid = item.get('edcs_id', 'Unknown')
                existing_data[eid] = item
                processed_edcs_ids.add(eid)
            print(f"    Loaded {len(processed_edcs_ids)} already processed inscriptions")
        except Exception as e:
            print(f"    Warning: Could not load existing output file: {e}")

    stats = {
        'total_inscriptions': len(data),
        'skipped_inscriptions': 0,
        'processed_inscriptions': 0,
        'total_persons': 0,
        'total_benefactions': 0,
        'costs_converted': 0,
        'divinities_found': 0,
        'humans_found': 0,
        'errors': 0,
    }

    output_data = []
    short_desc = (input_path.stem[:40] + "..."
                  if len(input_path.stem) > 40 else input_path.stem)

    for inscription in tqdm(data, desc=f"  {short_desc}", leave=False):
        edcs_id = inscription.get('edcs_id', 'Unknown')

        # ── Skip if fully processed ───────────────────────────────────────────
        is_fully_processed = False
        if edcs_id in processed_edcs_ids and not force_reprocess:
            existing_item = existing_data.get(edcs_id)
            if existing_item:
                fully_enriched = True
                if not skip_divinity:
                    for p in existing_item.get('persons', []):
                        if 'divinity' not in p:
                            fully_enriched = False; break
                if fully_enriched and not skip_cost:
                    for p in existing_item.get('persons', []):
                        for b in p.get('benefactions', []):
                            if b.get('cost', '') and 'cost_numeric' not in b:
                                fully_enriched = False; break
                        if not fully_enriched: break
                if fully_enriched and not skip_vital_events:
                    for p in existing_item.get('persons', []):
                        if 'life_events' not in p:
                            fully_enriched = False; break
                if fully_enriched and not skip_community_benefactions:
                    for c in existing_item.get('communities', []):
                        if 'benefactions' not in c:
                            fully_enriched = False; break
                if fully_enriched and not skip_benefaction_recipients:
                    for p in existing_item.get('persons', []):
                        for b in p.get('benefactions', []):
                            if 'recipient_communities' not in b:
                                fully_enriched = False; break
                        if not fully_enriched: break
                if fully_enriched and not skip_career_locations:
                    for p in existing_item.get('persons', []):
                        for cp in p.get('career_path', []):
                            if 'location' not in cp:
                                fully_enriched = False; break
                        if not fully_enriched: break
                if fully_enriched and not skip_benefaction_objects:
                    for p in existing_item.get('persons', []):
                        for b in p.get('benefactions', []):
                            if 'objects' not in b:
                                fully_enriched = False; break
                        if not fully_enriched: break
                is_fully_processed = fully_enriched

        if is_fully_processed:
            stats['skipped_inscriptions'] += 1
            output_data.append(existing_data[edcs_id])
            continue

        stats['processed_inscriptions'] += 1
        inscription_text = inscription.get('original_data', {}).get('inscription', '')
        findspot = inscription.get('original_data', {}).get('place', '')

        # Track which groups were actually applied this pass
        applied_groups = {}   # group_key → timestamp
        # 変更記録: 補完の前の状態。補完が終わったら差分を group ごとに振り分ける
        before = change_log.snapshot(inscription)

        persons = inscription.get('persons', [])
        for person in persons:
            stats['total_persons'] += 1

            # ── DIVINITY ─────────────────────────────────────────────────────
            if not skip_divinity and 'divinity' not in person:
                person_name = person.get('person_name', 'Unknown')
                try:
                    result = classify_divinity(person_name, inscription_text, client)
                    person['divinity'] = result['divinity']
                    person['divinity_type'] = result['divinity_type']
                    person['divinity_classification_reasoning'] = result['reasoning']
                    if result['divinity']:
                        stats['divinities_found'] += 1
                    else:
                        stats['humans_found'] += 1
                    applied_groups.setdefault('divinity', now_iso())
                except Exception as e:
                    stats['errors'] += 1
                    person['divinity'] = False
                    person['divinity_type'] = None
                    person['divinity_classification_reasoning'] = f'Error: {e}'
            elif 'divinity' in person:
                if person.get('divinity'):
                    stats['divinities_found'] += 1
                else:
                    stats['humans_found'] += 1

            # ── VITAL EVENTS ──────────────────────────────────────────────────
            if not skip_vital_events and 'life_events' not in person:
                person_name = person.get('person_name', 'Unknown')
                try:
                    result = extract_vital_events(
                        person_name, inscription_text, findspot, client)
                    life_events = []
                    if result.get('birth_place') or result.get('birth_place_evidence'):
                        bp = result['birth_place']
                        life_events.append({
                            'event_type': 'birth',
                            'place': bp,
                            'place_normalized': normalize_place(bp) or None,
                            'place_evidence': result['birth_place_evidence'],
                        })
                    if (result.get('death_place') or result.get('death_place_source')
                            or result.get('death_place_evidence')):
                        death_source = result['death_place_source']
                        dp = (findspot if death_source == 'findspot_inferred'
                              else result['death_place'])
                        life_events.append({
                            'event_type': 'death',
                            'place': dp,
                            'place_normalized': normalize_place(dp) or None,
                            'place_source': death_source,
                            'place_evidence': result['death_place_evidence'],
                        })
                    person['life_events'] = life_events
                    person['vital_events_reasoning'] = result['reasoning']
                    applied_groups.setdefault('vital_events', now_iso())
                except Exception as e:
                    stats['errors'] += 1
                    person['life_events'] = []
                    person['vital_events_reasoning'] = f'Error: {e}'

            # ── COST CONVERSION ───────────────────────────────────────────────
            if not skip_cost:
                for benef in person.get('benefactions', []):
                    cost = benef.get('cost', '')
                    if cost:
                        stats['total_benefactions'] += 1
                        if 'cost_numeric' in benef:
                            if benef['cost_numeric'] is not None:
                                stats['costs_converted'] += 1
                            continue
                        try:
                            result = extract_numeric_cost(
                                cost, benef.get('benefaction_text', ''),
                                inscription_text, client)
                            benef['cost_numeric'] = result['cost_numeric']
                            benef['cost_unit'] = result['cost_unit']
                            benef['cost_original'] = result['cost_original']
                            benef['cost_conversion_reasoning'] = result['reasoning']
                            if result['cost_numeric'] is not None:
                                stats['costs_converted'] += 1
                            applied_groups.setdefault('cost', now_iso())
                        except Exception as e:
                            stats['errors'] += 1
                            benef['cost_numeric'] = None
                            benef['cost_unit'] = None
                            benef['cost_original'] = cost
                            benef['cost_conversion_reasoning'] = f'Error: {e}'
            else:
                for benef in person.get('benefactions', []):
                    if benef.get('cost', ''):
                        stats['total_benefactions'] += 1
                        if benef.get('cost_numeric') is not None:
                            stats['costs_converted'] += 1

            # ── CAREER LOCATIONS ──────────────────────────────────────────────
            if not skip_career_locations:
                for pos in person.get('career_path', []):
                    if 'location' not in pos:
                        try:
                            result = extract_career_location(
                                pos.get('position', ''),
                                pos.get('position_description', ''),
                                inscription_text, client)
                            pos['location'] = result['location']
                            pos['location_normalized'] = result['location_normalized']
                            pos['location_evidence'] = result['location_evidence']
                            applied_groups.setdefault('career_location', now_iso())
                        except Exception as e:
                            stats['errors'] += 1
                            pos['location'] = None
                            pos['location_normalized'] = None
                            pos['location_evidence'] = None

            # ── BENEFACTION OBJECTS ───────────────────────────────────────────
            if not skip_benefaction_objects:
                for benef in person.get('benefactions', []):
                    if 'objects' not in benef:
                        obj = benef.get('object', '')
                        obj_type = benef.get('object_type', '')
                        benef_type = benef.get('benefaction_type', '')
                        if obj:
                            try:
                                result = split_benefaction_objects(
                                    obj, obj_type, benef_type, client)
                                benef['objects'] = result
                                applied_groups.setdefault('benef_objects', now_iso())
                            except Exception as e:
                                stats['errors'] += 1
                                benef['objects'] = [{'object': obj,
                                                     'object_type': obj_type}]
                        else:
                            benef['objects'] = []

            # ── BENEFACTION RECIPIENTS ────────────────────────────────────────
            if not skip_benefaction_recipients:
                communities = inscription.get('communities', [])
                for benef in person.get('benefactions', []):
                    if 'recipient_communities' not in benef:
                        try:
                            result = extract_benefaction_recipient(
                                benef.get('benefaction_text', ''),
                                inscription_text, communities, client)
                            benef['recipient_communities'] = result['recipient_communities']
                            applied_groups.setdefault('benef_recipients', now_iso())
                        except Exception as e:
                            stats['errors'] += 1
                            benef['recipient_communities'] = []

        # ── COMMUNITY BENEFACTIONS ────────────────────────────────────────────
        if not skip_community_benefactions:
            for community in inscription.get('communities', []):
                if 'benefactions' not in community:
                    community_name = community.get('community_name', 'Unknown')
                    community_type = community.get('community_type', '')
                    try:
                        result = extract_community_benefactions(
                            community_name, community_type, inscription_text, client)
                        community['benefactions'] = result
                        stats['community_benefactions_extracted'] = \
                            stats.get('community_benefactions_extracted', 0) + len(result)
                        applied_groups.setdefault('comm_benefactions', now_iso())
                    except Exception as e:
                        stats['errors'] += 1
                        community['benefactions'] = []

        # ── Record changes per enrich group ──────────────────────────────────
        # 変更はパスの型で group に振り分ける。エラー時の既定値（divinity=False など）も
        # その group の変更として記録する。時刻は group が最初に値を書いた時刻、
        # エラーだけだった group は記録の時刻。
        stamp = now_iso()
        groups_with_changes = {g: applied_groups.get(g, stamp)
                               for g in ('divinity', 'vital_events', 'cost',
                                         'career_location', 'benef_objects',
                                         'benef_recipients', 'comm_benefactions')}
        # どの group の型にも合わない変更は enrich_other として残す（LLM の出力を
        # 捨てずに、記録漏れとして後で見つけられるようにする）
        change_log.commit_grouped(
            inscription, before, enrich_activities(groups_with_changes, model_id),
            fallback=make_enrich_activity('other', [], model_id, stamp))

        output_data.append(inscription)

        # Intermediate save
        if stats['processed_inscriptions'] % save_interval == 0:
            processed_ids_so_far = {item.get('edcs_id') for item in output_data}
            remaining = [item for item in data
                         if item.get('edcs_id') not in processed_ids_so_far]
            save_data = output_data + remaining
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, 'w', encoding='utf-8') as f:
                json.dump(save_data, f, ensure_ascii=False, indent=2)

    # Final save
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)

    print(f"  ✓ Saved to: {output_path}")
    if stats['skipped_inscriptions'] > 0:
        print(f"    Skipped {stats['skipped_inscriptions']} already processed inscriptions")

    return stats


# ── Place-level processing ────────────────────────────────────────────────────

def process_place(place_name, place_dir, output_base_dir, client, model_type,
                  model_id, skip_cost=False, skip_divinity=False,
                  skip_vital_events=False, skip_community_benefactions=False,
                  skip_benefaction_recipients=False, skip_career_locations=False,
                  skip_benefaction_objects=False, limit=None, force_reprocess=False):
    """Process all JSON files for one place."""
    stats = {
        'place': place_name,
        'files_processed': 0,
        'total_inscriptions': 0,
        'skipped_inscriptions': 0,
        'processed_inscriptions': 0,
        'total_persons': 0,
        'total_benefactions': 0,
        'costs_converted': 0,
        'divinities_found': 0,
        'humans_found': 0,
        'errors': 0,
    }

    json_files = list(place_dir.glob('*.json'))
    if not json_files:
        print(f"  No JSON files found in {place_dir}")
        return stats

    if limit:
        json_files = json_files[:limit]

    province_name = place_dir.parent.name
    if province_name == model_type:
        output_dir = output_base_dir / model_type / place_name
    else:
        output_dir = output_base_dir / model_type / province_name / place_name
    output_dir.mkdir(parents=True, exist_ok=True)

    for json_file in json_files:
        output_file = output_dir / json_file.name
        try:
            file_stats = enrich_career_graph_file(
                json_file, output_file, client, model_id,
                skip_cost=skip_cost,
                skip_divinity=skip_divinity,
                skip_vital_events=skip_vital_events,
                skip_community_benefactions=skip_community_benefactions,
                skip_benefaction_recipients=skip_benefaction_recipients,
                skip_career_locations=skip_career_locations,
                skip_benefaction_objects=skip_benefaction_objects,
                force_reprocess=force_reprocess,
            )
            stats['files_processed'] += 1
            for k in ('total_inscriptions', 'skipped_inscriptions',
                      'processed_inscriptions', 'total_persons',
                      'total_benefactions', 'costs_converted',
                      'divinities_found', 'humans_found', 'errors'):
                stats[k] += file_stats.get(k, 0)
        except Exception as e:
            print(f"  Error processing {json_file.name}: {e}")
            stats['errors'] += 1

    return stats


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Enrich career graphs with _provenance metadata"
    )
    parser.add_argument('--model', '-m', type=str, default='claude',
                        choices=['claude', 'gemini', 'gpt', 'gpt-oss', 'qwen3.5', 'gemma4'],
                        help='LLM model to use (default: claude)')
    parser.add_argument('--api-key', '-k', type=str, default=None)
    parser.add_argument('--ollama-host', type=str, default=None,
                        help='Ollama host URL (Ollama models only; default: OLLAMA_HOST env var)')
    parser.add_argument('--places', '-p', type=str, default=None,
                        help='Comma-separated place names to process (default: all)')
    parser.add_argument('--province', type=str, default=None,
                        help='Comma-separated province names to process')
    parser.add_argument('--limit', '-l', type=int, default=None,
                        help='Max files per place (for testing)')
    parser.add_argument('--skip-cost', action='store_true')
    parser.add_argument('--skip-divinity', action='store_true')
    parser.add_argument('--skip-vital-events', action='store_true')
    parser.add_argument('--skip-community-benefactions', action='store_true')
    parser.add_argument('--skip-benefaction-recipients', action='store_true')
    parser.add_argument('--skip-career-locations', action='store_true')
    parser.add_argument('--skip-benefaction-objects', action='store_true')
    parser.add_argument('--force-reprocess', action='store_true',
                        help='Reprocess already processed inscriptions')
    args = parser.parse_args()

    model_id = MODEL_IDS.get(args.model, args.model)

    if args.model in OLLAMA_MODEL_NAMES:
        ollama_host = (args.ollama_host
                       or os.environ.get('OLLAMA_HOST', 'http://100.67.70.19:11434'))
        client = ollama.Client(host=ollama_host, timeout=OLLAMA_TIMEOUT)
        print(f"Using Ollama: {model_id} @ {ollama_host}")
        # Patch call_claude in the enrich module so all enrich functions use Ollama
        _model_type = args.model
        _enrich_mod.call_claude = lambda prompt, c: call_llm(prompt, _model_type, c)
    else:
        api_key = args.api_key or os.environ.get('ANTHROPIC_API_KEY')
        if not api_key:
            print("Error: ANTHROPIC_API_KEY not set")
            sys.exit(1)
        client = Anthropic(api_key=api_key)

    career_model_dir = CAREER_GRAPHS_DIR / args.model
    if not career_model_dir.exists():
        print(f"Error: career_graphs model directory not found: {career_model_dir}")
        sys.exit(1)

    # Build place map (prefer provenance/modified_career_graphs if present)
    career_place_map = {d.name: d for d in iter_place_dirs(career_model_dir)}

    if args.province:
        requested_provinces = {p.strip() for p in args.province.split(',')}
        career_place_map = {k: v for k, v in career_place_map.items() if v.parent.name in requested_provinces}
        if not career_place_map:
            print(f"No matching places found for province(s): {args.province}")
            sys.exit(1)

    if args.places:
        requested = {p.strip() for p in args.places.split(',')}
        career_place_map = {k: v for k, v in career_place_map.items() if k in requested}
        if not career_place_map:
            print(f"No matching places found: {args.places}")
            sys.exit(1)

    modified_model_dir = OUTPUT_DIR / args.model
    modified_place_map = {}
    if modified_model_dir.exists():
        modified_place_map = {d.name: d for d in iter_place_dirs(modified_model_dir)}

    place_dirs = []
    for place_name in sorted(career_place_map):
        if place_name in modified_place_map:
            place_dirs.append(modified_place_map[place_name])
        else:
            place_dirs.append(career_place_map[place_name])

    print("=" * 80)
    print("Career Graph Enrichment (provenance-aware)")
    print("=" * 80)
    print(f"Model          : {args.model} ({model_id})")
    print(f"Input          : provenance/modified_career_graphs or career_graphs (per place)")
    print(f"Output         : {OUTPUT_DIR / args.model}")
    print(f"Places         : {len(place_dirs)}")
    if args.limit:
        print(f"Limit/place    : {args.limit} files")
    if args.force_reprocess:
        print("Mode           : FORCE REPROCESS")
    else:
        print("Mode           : INCREMENTAL")
    print()

    all_stats = []

    for place_dir in tqdm(place_dirs, desc="Processing places"):
        place_name = place_dir.name
        print(f"\n[{place_name}]")
        try:
            stats = process_place(
                place_name, place_dir, OUTPUT_DIR, client, args.model, model_id,
                skip_cost=args.skip_cost,
                skip_divinity=args.skip_divinity,
                skip_vital_events=args.skip_vital_events,
                skip_community_benefactions=args.skip_community_benefactions,
                skip_benefaction_recipients=args.skip_benefaction_recipients,
                skip_career_locations=args.skip_career_locations,
                skip_benefaction_objects=args.skip_benefaction_objects,
                limit=args.limit,
                force_reprocess=args.force_reprocess,
            )
            all_stats.append(stats)
        except Exception as e:
            print(f"  Error processing {place_name}: {e}")
            all_stats.append({'place': place_name, 'files_processed': 0,
                               'total_inscriptions': 0, 'total_persons': 0,
                               'total_benefactions': 0, 'costs_converted': 0,
                               'divinities_found': 0, 'humans_found': 0,
                               'errors': 1})

    print("\n" + "=" * 80)
    print("Summary")
    print("=" * 80)
    print(f"Places processed      : {len(all_stats)}")
    print(f"Files processed       : {sum(s['files_processed'] for s in all_stats)}")
    print(f"Total inscriptions    : {sum(s['total_inscriptions'] for s in all_stats)}")
    print(f"  Skipped             : {sum(s['skipped_inscriptions'] for s in all_stats)}")
    print(f"  Processed           : {sum(s['processed_inscriptions'] for s in all_stats)}")
    print(f"Total persons         : {sum(s['total_persons'] for s in all_stats)}")
    print(f"Total benefactions    : {sum(s['total_benefactions'] for s in all_stats)}")
    print(f"Costs converted       : {sum(s['costs_converted'] for s in all_stats)}")
    print(f"Divinities found      : {sum(s['divinities_found'] for s in all_stats)}")
    print(f"Errors                : {sum(s['errors'] for s in all_stats)}")
    print("=" * 80)


if __name__ == '__main__':
    main()
