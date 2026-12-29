"""EDCS の原文（校訂記号つき）を JSON から読む。

RDF は原文を持たない（epig:inscriptionText は 2026-12-29 に廃止）。RDF にある本文
hmkp:textContent（atag のテキストの版）は、校訂記号を外して省略を展開したもので、
原文とは中身が違う。原文が要る処理はここから読む。
"""
import json
from pathlib import Path

GRAPHS_DIR = Path(__file__).resolve().parent / 'provenance' / 'validated_career_graphs' / 'claude'


def load_original_texts(graphs_dir: Path = GRAPHS_DIR) -> dict[str, str]:
    """EDCS ID → 原文。原文が空の碑文は含めない。"""
    files = sorted(graphs_dir.glob('*/*/*.json'))
    if not files:
        raise FileNotFoundError(f'no career graph JSON under {graphs_dir}')
    texts = {}
    for path in files:
        for record in json.loads(path.read_text(encoding='utf-8')):
            text = (record.get('original_data') or {}).get('inscription')
            if text:
                texts[record['edcs_id']] = text
    return texts
