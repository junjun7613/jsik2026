#!/usr/bin/env python3
"""
Provenance-aware wrapper for validation/fix_and_export.py.

Runs the same schema-fix logic as the original script, but:
- Reads from provenance/modified_career_graphs/ (instead of modified_career_graphs/).
- Attaches a real-time _provenance.activities entry (type: schema_fix) to each record.
- Writes to provenance/validated_career_graphs/ (never modifies the originals).

Usage:
    python provenance/validation/fix_and_export.py
    python provenance/validation/fix_and_export.py --model claude
    python provenance/validation/fix_and_export.py --places "Place1,Place2"
    python provenance/validation/fix_and_export.py --dry-run
"""

import json
import argparse
import sys
from pathlib import Path
from datetime import datetime

# Resolve pipeline root and add to path for imports
SCRIPT_DIR = Path(__file__).parent          # pipeline/provenance/validation/
PROVENANCE_DIR = SCRIPT_DIR.parent          # pipeline/provenance/
PIPELINE_DIR = PROVENANCE_DIR.parent        # pipeline/
sys.path.insert(0, str(PIPELINE_DIR))
sys.path.insert(0, str(PIPELINE_DIR / 'validation'))
sys.path.insert(0, str(PROVENANCE_DIR))

from fix_and_export import (
    iter_place_dirs,
    fix_inscription,
)
from _provenance_utils import now_iso, schema_fix_activity
import change_log

MODIFIED_DIR = PROVENANCE_DIR / 'modified_career_graphs'
OUTPUT_DIR = PROVENANCE_DIR / 'validated_career_graphs'
LOG_DIR = SCRIPT_DIR / 'logs'


def main():
    parser = argparse.ArgumentParser(
        description="Fix and export validated career graphs with _provenance metadata"
    )
    parser.add_argument("--model", "-m", default="claude")
    parser.add_argument("--places", "-p", default=None)
    parser.add_argument("--dry-run", action="store_true",
                        help="Show stats without writing files")
    args = parser.parse_args()

    model_dir = MODIFIED_DIR / args.model
    if not model_dir.exists():
        print(f"Error: directory not found: {model_dir}")
        print(f"Run provenance/enrich_career_graphs.py first to populate: {model_dir}")
        return 1

    place_dirs = list(iter_place_dirs(model_dir))
    if args.places:
        names = {p.strip() for p in args.places.split(",")}
        place_dirs = [d for d in place_dirs if d.name in names]
        if not place_dirs:
            print(f"No matching places found: {args.places}")
            return 1

    # Capture run timestamp once for all records in this run
    run_timestamp = now_iso()

    # Set up log
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts_log = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = LOG_DIR / f"fix_export_{args.model}_{ts_log}.log"

    lines = []
    def log(msg):
        print(msg)
        lines.append(msg)

    log(f"Fix & Export (provenance) started : {run_timestamp}")
    log(f"Model                             : {args.model}")
    log(f"Source                            : {model_dir}")
    log(f"Output                            : {OUTPUT_DIR / args.model}")
    log(f"Places                            : {len(place_dirs)}")
    log(f"Dry run                           : {args.dry_run}")
    log("=" * 70)

    total_inscriptions = 0
    total_fixed = 0
    fix_counts = {}

    for place_dir in place_dirs:
        for json_path in sorted(place_dir.glob("*.json")):
            try:
                with open(json_path, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                log(f"[ERROR] {json_path.name}: {e}")
                continue

            fixed_data = []
            file_fixes = 0

            for insc in data:
                # 変更記録: 修正の前後を比べ、値が変わったときだけ schema_fix を追記する
                before = change_log.snapshot(insc)
                fixed_insc, fixes = fix_inscription(insc)
                if fixed_insc is not insc and '_provenance' in insc:
                    fixed_insc.setdefault('_provenance', insc['_provenance'])
                change_log.commit(fixed_insc, before, schema_fix_activity(run_timestamp))
                fixed_data.append(fixed_insc)
                if fixes:
                    file_fixes += len(fixes)
                    edcs_id = fixed_insc.get("edcs_id", "?")
                    log(f"  fixed {edcs_id}: {', '.join(fixes)}")
                    for fx in fixes:
                        fix_counts[fx] = fix_counts.get(fx, 0) + 1

            total_inscriptions += len(data)
            total_fixed += file_fixes

            rel_path = json_path.relative_to(MODIFIED_DIR)
            status = f"({file_fixes} fixes)" if file_fixes else "(no fixes)"
            log(f"[ {'FIX' if file_fixes else ' OK'} ] {rel_path} {status}")

            if not args.dry_run:
                province_name = place_dir.parent.name
                if province_name == args.model:
                    out_dir = OUTPUT_DIR / args.model / place_dir.name
                else:
                    out_dir = OUTPUT_DIR / args.model / province_name / place_dir.name
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / json_path.name
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(fixed_data, f, ensure_ascii=False, indent=2)

    log("\n" + "=" * 70)
    log(f"Total inscriptions : {total_inscriptions}")
    log(f"Total fixes applied: {total_fixed}")
    log("\nFix breakdown:")
    for k, v in sorted(fix_counts.items(), key=lambda x: -x[1]):
        log(f"  {k}: {v}")
    if not args.dry_run:
        log(f"\nOutput saved to: {OUTPUT_DIR / args.model}")
    log(f"Log saved to    : {log_path}")

    with open(log_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    return 0


if __name__ == "__main__":
    sys.exit(main())
