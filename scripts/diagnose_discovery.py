#!/usr/bin/env python3
"""Diagnostica la discovery del Lab (``find``, ``explore``, catalogo).

Misura separatamente le tre cause possibili di "con find trovo poco":
qualità della query, esposizione dei risultati, metadati del catalogo.

Uso:

    # artifact live (branch context di ACB)
    python scripts/diagnose_discovery.py

    # artifact locale già scaricato, baseline archiviato
    python scripts/diagnose_discovery.py --artifact /tmp/topic_index.json \
        --json _local/generated/find_baseline.json --md _local/generated/find_baseline.md

Non modifica niente: legge l'artifact, l'eval set e stampa/scrive il report.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dcl_mcp.context.eval import build_report, load_cases, render_markdown

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL = REPO_ROOT / "tests" / "data" / "find_eval.jsonl"
# Allineato al default di find(limit=10) in dcl_mcp.context.tools.
DEFAULT_LIMIT = 10


def _load_index(artifact: str | None) -> tuple[dict, str]:
    """Indice da file locale (riproducibile) o dal branch context (live)."""
    if artifact:
        path = Path(artifact)
        data = json.loads(path.read_text(encoding="utf-8"))
        return data, str(path)
    from dcl_mcp.context.fetch import load_topic_index

    return load_topic_index(), "live:agent-context-builder@context"


def _load_cases(path: Path) -> list[dict]:
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--artifact", help="topic_index.json locale (default: fetch live)")
    parser.add_argument("--eval", default=str(DEFAULT_EVAL), help="eval set JSONL")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="limit di find da simulare")
    parser.add_argument("--json", dest="json_out", help="scrivi il report JSON in questo path")
    parser.add_argument("--md", dest="md_out", help="scrivi il report markdown in questo path")
    args = parser.parse_args(argv)

    try:
        index, label = _load_index(args.artifact)
        rows = _load_cases(Path(args.eval))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"errore: {exc}", file=sys.stderr)
        return 2

    cases, errors = load_cases(rows)
    for error in errors:
        print(f"eval set: {error}", file=sys.stderr)
    if not cases:
        print("errore: eval set vuoto dopo la validazione", file=sys.stderr)
        return 2

    report = build_report(index, cases, limit=args.limit, artifact_label=label)
    markdown = render_markdown(report)

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if args.md_out:
        Path(args.md_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md_out).write_text(markdown, encoding="utf-8")
    if not args.md_out:
        print(markdown)

    metrics = report["metrics"]
    print(
        f"hit@{metrics['limit']}={metrics['hit_rate']} mrr={metrics['mrr']} "
        f"zero_result={metrics['zero_result_rate']} noise={metrics['noise_violations']}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
