"""Diagnostica della discovery: metriche di ``find`` e dei tool di navigazione.

Funzioni pure su dict plain (stesso stile di ``search.py``): zero I/O.
Il CLI che le usa è ``scripts/diagnose_discovery.py``.

Perché esiste: ``find`` è un motore lessicale su un catalogo piccolo con
metadati disomogenei. "Trovo poco" può dipendere da tre cause diverse e
queste funzioni le separano:

1. **query** — tokenizzazione, AND, ranking (misurato con le metriche di
   recall/noise sull'eval set);
2. **catalogo** — campi assenti o troppo corti (``metadata_coverage``);
3. **esposizione** — match calcolati ma non restituiti (``exposure``) e
   liste troncate nelle card di ``explore`` (``truncation``).

Senza separarle, un calo di recall viene attribuito al motore anche quando
il dataset non contiene le parole cercate.

Le metriche si calcolano sullo stesso ``search_index`` usato dai tool: se la
diagnostica avesse una sua copia del ranking misurerebbe un altro motore.
"""

from __future__ import annotations

import statistics
from datetime import UTC, datetime
from typing import Any

from dcl_mcp.context.search import (
    CHILD_LIST_LIMIT,
    _tokenize_query,
    flatten_datasets,
    search_index,
)

# Un artifact più vecchio di così non descrive più il Lab (ACB rigenera
# ogni ~6h): sopra questa soglia i risultati mancano i dataset nuovi.
STALE_AFTER_HOURS = 24

QUERY_KINDS: tuple[str, ...] = (
    "exact",
    "intent",
    "morphology",
    "oov",
    "absence",
    "noise_probe",
    # Query reali estratte dalle sessioni (log OpenCode): misurano l'uso vero,
    # non quello immaginato dal catalogo.
    "real",
    # Query sulla struttura del Lab (repo/MCP/docs): oggi `find` non le copre
    # se l'entità non è nell'artifact.
    "lab",
)


def _dataset_slugs(index: dict[str, Any]) -> list[str]:
    return [
        str(entry["slug"])
        for entry in flatten_datasets(index.get("datasets") or {})
        if entry.get("slug")
    ]


def load_cases(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Valida le righe dell'eval set; restituisce (casi validi, errori).

    Una riga senza ``q`` o senza nessuna attesa esplicita è inutile: non
    misura niente e falserebbe le medie. Meglio scartarla e dirlo.
    """
    valid: list[dict[str, Any]] = []
    errors: list[str] = []
    for pos, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"riga {pos}: non è un oggetto JSON")
            continue
        query = str(row.get("q") or "").strip()
        if not query:
            errors.append(f"riga {pos}: 'q' mancante")
            continue
        kind = row.get("kind") or "intent"
        if kind not in QUERY_KINDS:
            errors.append(f"riga {pos}: kind '{kind}' non valido ({list(QUERY_KINDS)})")
            continue
        has_expectation = bool(
            row.get("expect_any") or row.get("expect_empty") or row.get("must_not_top3")
        )
        if not has_expectation:
            errors.append(f"riga {pos} ({query!r}): nessuna attesa dichiarata")
            continue
        valid.append({**row, "q": query, "kind": kind})
    return valid, errors


def stale_expectations(index: dict[str, Any], cases: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Attese che puntano a slug non più nel catalogo.

    Non è un errore: i dataset vengono rinominati o deprecati. Va segnalato
    perché un'attesa stantia abbassa la recall senza che il motore c'entri.
    """
    known = set(_dataset_slugs(index))
    stale: list[dict[str, str]] = []
    for case in cases:
        for slug in case.get("expect_any") or []:
            if slug not in known:
                stale.append({"q": case["q"], "slug": slug})
        for slug in case.get("must_not_top3") or []:
            if slug not in known:
                stale.append({"q": case["q"], "slug": slug, "role": "must_not_top3"})
    return stale


def _tokens_known(index: dict[str, Any], tokens: list[str], cache: dict[str, bool]) -> list[str]:
    """Token che non compaiono in nessuna entità del catalogo (OOV).

    Un token OOV è la causa più frequente di "0 risultati" con l'AND attuale:
    basta una parola fuori vocabolario per azzerare tutto.
    """
    unknown: list[str] = []
    for token in tokens:
        if token not in cache:
            cache[token] = bool(search_index(index, token, limit=None))
        if not cache[token]:
            unknown.append(token)
    return unknown


def evaluate(
    index: dict[str, Any],
    cases: list[dict[str, Any]],
    limit: int = 10,
) -> dict[str, Any]:
    """Esegue l'eval set e restituisce metriche + dettaglio per query.

    Metriche:
      - ``hit_rate``: quota di casi con attesa trovata entro ``limit``;
      - ``mrr``: media di 1/rank del primo slug atteso (0 se assente);
      - ``zero_result_rate``: quota di casi con attesa in cui il catalogo non
        restituisce **nulla** (il sintomo "non c'è niente che parli di X");
      - ``noise_violations``: slug vietati che finiscono in top-3;
      - ``absence_ok``: quota di casi ``absence`` con zero risultati.

    ``hit_rate`` e ``mrr`` ignorano i casi senza ``expect_any``: contano solo
    dove esiste un bersaglio verificabile.
    """
    token_cache: dict[str, bool] = {}
    details: list[dict[str, Any]] = []

    for case in cases:
        query = case["q"]
        matched = search_index(index, query, limit=None)
        top = matched[: max(limit, 1)]
        tokens = _tokenize_query(query)
        top_slugs = [str(r.get("slug") or "") for r in top]
        by_type: dict[str, int] = {}
        for item in matched:
            kind = str(item.get("type") or "")
            by_type[kind] = by_type.get(kind, 0) + 1

        expected = [str(s) for s in (case.get("expect_any") or [])]
        forbidden = [str(s) for s in (case.get("must_not_top3") or [])]
        rank: int | None = None
        for pos, slug in enumerate(top_slugs, 1):
            if slug in expected:
                rank = pos
                break
        violations = [slug for slug in forbidden if slug in top_slugs[:3]]
        absent = bool(case.get("expect_empty"))

        details.append(
            {
                "q": query,
                "kind": case["kind"],
                "tokens": tokens,
                "oov_tokens": _tokens_known(index, tokens, token_cache),
                "total": len(matched),
                "returned": len(top),
                "hidden": max(0, len(matched) - len(top)),
                "by_type": dict(sorted(by_type.items())),
                "rank": rank,
                "hit": rank is not None if expected else None,
                "absence_ok": (len(matched) == 0) if absent else None,
                "violations": violations,
                "top3": [
                    {"type": r.get("type"), "slug": r.get("slug"), "score": r.get("score")}
                    for r in top[:3]
                ],
                "note": case.get("note"),
            }
        )

    measured = [d for d in details if d["hit"] is not None]
    hits = [d for d in measured if d["hit"]]
    mrr = (
        sum(1.0 / d["rank"] for d in measured if d.get("rank")) / len(measured)
        if measured
        else 0.0
    )
    absence = [d for d in details if d["absence_ok"] is not None]
    by_kind: dict[str, dict[str, Any]] = {}
    for kind in QUERY_KINDS:
        subset = [d for d in details if d["kind"] == kind]
        if not subset:
            continue
        sub_measured = [d for d in subset if d["hit"] is not None]
        sub_hits = [d for d in sub_measured if d["hit"]]
        by_kind[kind] = {
            "n": len(subset),
            "measured": len(sub_measured),
            "hit_rate": round(len(sub_hits) / len(sub_measured), 3) if sub_measured else None,
            "zero_result_rate": round(
                sum(1 for d in sub_measured if d["total"] == 0) / len(sub_measured), 3
            )
            if sub_measured
            else None,
            "noise_violations": sum(len(d["violations"]) for d in subset),
        }

    return {
        "limit": limit,
        "n_cases": len(details),
        "hit_rate": round(len(hits) / len(measured), 3) if measured else 0.0,
        "mrr": round(mrr, 3),
        "zero_result_rate": round(
            sum(1 for d in measured if d["total"] == 0) / len(measured), 3
        )
        if measured
        else 0.0,
        "absence_ok_rate": round(
            sum(1 for d in absence if d["absence_ok"]) / len(absence), 3
        )
        if absence
        else None,
        "noise_violations": sum(len(d["violations"]) for d in details),
        "by_kind": by_kind,
        "cases": details,
    }


def metadata_coverage(index: dict[str, Any]) -> dict[str, Any]:
    """Quanto testo utile ha il catalogo, per tipo di entità.

    La discovery lessicale non può trovare parole che il catalogo non
    contiene: ``description`` assente o ``semantic_type`` vuoto sui campi
    schema riducono il recall anche con un ranking perfetto.
    """
    entries = flatten_datasets(index.get("datasets") or {})
    columns = [c for e in entries for c in (e.get("columns") or []) if isinstance(c, dict)]
    desc_lengths = [len(str(e.get("description") or "")) for e in entries]

    def _with(items: list[dict[str, Any]], key: str) -> int:
        return sum(1 for i in items if i.get(key))

    repos = [c for c in (index.get("repos") or {}).values() if isinstance(c, dict)]
    domains = [d for d in (index.get("domains") or []) if isinstance(d, dict)]
    analyses = [a for a in (index.get("analyses") or []) if isinstance(a, dict)]
    return {
        "datasets": {
            "total": len(entries),
            "with_description": _with(entries, "description"),
            "with_tags": sum(1 for e in entries if e.get("tags")),
            "with_columns": sum(1 for e in entries if e.get("columns")),
            "with_semantic_type": sum(
                1
                for e in entries
                if any(c.get("semantic_type") for c in (e.get("columns") or []) if isinstance(c, dict))
            ),
            "description_chars_median": (
                int(statistics.median(desc_lengths)) if desc_lengths else 0
            ),
            "columns_total": len(columns),
            "columns_with_description": _with(columns, "description"),
            "columns_with_semantic_type": _with(columns, "semantic_type"),
        },
        "repos": {"total": len(repos), "with_description": _with(repos, "description")},
        "domains": {"total": len(domains), "with_description": _with(domains, "description")},
        "analyses": {"total": len(analyses), "with_description": _with(analyses, "description")},
    }


def exposure(evaluation: dict[str, Any]) -> dict[str, Any]:
    """Match calcolati ma non mostrati con il ``limit`` corrente di ``find``.

    ``total_catalog`` senza i tipi è fuorviante: se i primi 10 risultati sono
    analysis e repo, sembra che i dataset non esistano. Qui si misura.
    """
    cases = evaluation.get("cases") or []
    measured = [c for c in cases if c.get("hit") is not None]
    hidden = [c["hidden"] for c in measured]
    return {
        "limit": evaluation.get("limit"),
        "cases_over_limit": sum(1 for c in measured if c["hidden"] > 0),
        "cases_measured": len(measured),
        "hidden_max": max(hidden) if hidden else 0,
        "hidden_mean": round(sum(hidden) / len(hidden), 1) if hidden else 0.0,
        "worst": sorted(
            (
                {"q": c["q"], "total": c["total"], "returned": c["returned"], "hidden": c["hidden"]}
                for c in measured
                if c["hidden"] > 0
            ),
            key=lambda c: -c["hidden"],
        )[:5],
    }


def truncation(index: dict[str, Any]) -> dict[str, Any]:
    """Entità le cui liste figlie superano ``CHILD_LIST_LIMIT`` in ``explore``.

    Oggi il taglio è silenzioso: chi legge la card crede di vedere tutto.
    """
    over: list[dict[str, Any]] = []
    for name, slugs in (index.get("by_repo") or {}).items():
        if len(slugs) > CHILD_LIST_LIMIT:
            over.append({"type": "repo", "slug": name, "children": len(slugs)})
    for name, slugs in (index.get("by_domain") or {}).items():
        if len(slugs) > CHILD_LIST_LIMIT:
            over.append({"type": "domain", "slug": name, "children": len(slugs)})
    sources: dict[str, int] = {}
    for entry in flatten_datasets(index.get("datasets") or {}):
        source = str(entry.get("source_id") or "")
        if source:
            sources[source] = sources.get(source, 0) + 1
    for name, count in sources.items():
        if count > CHILD_LIST_LIMIT:
            over.append({"type": "source", "slug": name, "children": count})
    over.sort(key=lambda o: -int(o["children"]))
    return {"child_list_limit": CHILD_LIST_LIMIT, "over_limit": over}


def freshness(index: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Età dell'artifact: ``find`` non la espone, quindi uno stantio è invisibile."""
    raw = index.get("generated_at")
    moment = now or datetime.now(UTC)
    if not raw:
        return {"generated_at": None, "age_hours": None, "stale": True, "reason": "generated_at assente"}
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return {
            "generated_at": str(raw),
            "age_hours": None,
            "stale": True,
            "reason": "generated_at non parsabile",
        }
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    age_hours = (moment - parsed).total_seconds() / 3600
    return {
        "generated_at": str(raw),
        "schema_version": index.get("schema_version"),
        "age_hours": round(age_hours, 1),
        "stale": age_hours > STALE_AFTER_HOURS,
        "stale_after_hours": STALE_AFTER_HOURS,
    }


def build_report(
    index: dict[str, Any],
    cases: list[dict[str, Any]],
    limit: int = 10,
    artifact_label: str = "",
) -> dict[str, Any]:
    """Report completo della discovery, serializzabile e confrontabile nel tempo."""
    evaluation = evaluate(index, cases, limit=limit)
    return {
        "artifact": {
            "label": artifact_label,
            "generated_at": index.get("generated_at"),
            "schema_version": index.get("schema_version"),
            "datasets": len(_dataset_slugs(index)),
            "repos": len(index.get("repos") or {}),
            "analyses": len(index.get("analyses") or []),
        },
        "freshness": freshness(index),
        "metrics": {k: v for k, v in evaluation.items() if k != "cases"},
        "exposure": exposure(evaluation),
        "metadata": metadata_coverage(index),
        "truncation": truncation(index),
        "stale_expectations": stale_expectations(index, cases),
        "cases": evaluation["cases"],
    }


# ── Rendering ─────────────────────────────────────────────────────────────────


def _pct(value: Any) -> str:
    return "n/d" if value is None else f"{value:.0%}" if isinstance(value, float) else str(value)


def render_markdown(report: dict[str, Any]) -> str:
    """Report leggibile, stesso contenuto del JSON (ordine: sintomo → causa)."""
    artifact = report.get("artifact") or {}
    fresh = report.get("freshness") or {}
    metrics = report.get("metrics") or {}
    meta = report.get("metadata") or {}
    lines: list[str] = [
        "# Diagnostica discovery",
        "",
        f"- artifact: `{artifact.get('label')}` schema v{artifact.get('schema_version')}",
        f"- generated_at: {artifact.get('generated_at')} "
        f"(età {fresh.get('age_hours')}h, stantio: {'sì' if fresh.get('stale') else 'no'})",
        f"- catalogo: {artifact.get('datasets')} dataset, {artifact.get('repos')} repo, "
        f"{artifact.get('analyses')} analysis",
        "",
        "## 1. Qualità della query (find)",
        "",
        "| metrica | valore |",
        "|---|---|",
        f"| casi | {metrics.get('n_cases')} |",
        f"| hit@{metrics.get('limit')} | {_pct(metrics.get('hit_rate'))} |",
        f"| MRR | {metrics.get('mrr')} |",
        f"| zero-result rate | {_pct(metrics.get('zero_result_rate'))} |",
        f"| noise violations | {metrics.get('noise_violations')} |",
        f"| absence ok | {_pct(metrics.get('absence_ok_rate'))} |",
        "",
        "| kind | n | hit | zero-result | noise |",
        "|---|---|---|---|---|",
    ]
    for kind, stats in (metrics.get("by_kind") or {}).items():
        lines.append(
            f"| {kind} | {stats.get('n')} | {_pct(stats.get('hit_rate'))} | "
            f"{_pct(stats.get('zero_result_rate'))} | {stats.get('noise_violations')} |"
        )

    lines += [
        "",
        "### Casi non trovati o rumorosi",
        "",
        "| query | kind | total | rank | OOV | top3 |",
        "|---|---|---|---|---|---|",
    ]
    bad = [
        c
        for c in (report.get("cases") or [])
        if c.get("hit") is False or c.get("violations") or c.get("absence_ok") is False
    ]
    for case in bad[:25]:
        top3 = ", ".join(str(t.get("slug")) for t in (case.get("top3") or []))
        lines.append(
            f"| {case.get('q')} | {case.get('kind')} | {case.get('total')} | "
            f"{case.get('rank') or '-'} | {', '.join(case.get('oov_tokens') or []) or '-'} | {top3} |"
        )
    if not bad:
        lines.append("| — | — | — | — | — | — |")

    exposure_stats = report.get("exposure") or {}
    lines += [
        "",
        "## 2. Esposizione (limit di find)",
        "",
        f"- casi con match nascosti: {exposure_stats.get('cases_over_limit')}"
        f"/{exposure_stats.get('cases_measured')}",
        f"- match nascosti: max {exposure_stats.get('hidden_max')}, "
        f"media {exposure_stats.get('hidden_mean')}",
        "",
        "| query | total | mostrati |",
        "|---|---|---|",
    ]
    for worst in exposure_stats.get("worst") or []:
        lines.append(f"| {worst.get('q')} | {worst.get('total')} | {worst.get('returned')} |")

    ds = meta.get("datasets") or {}
    columns_total = ds.get("columns_total") or 0
    lines += [
        "",
        "## 3. Metadati del catalogo",
        "",
        f"- dataset con description: {ds.get('with_description')}/{ds.get('total')} "
        f"(mediana {ds.get('description_chars_median')} caratteri)",
        f"- dataset con tags: {ds.get('with_tags')}/{ds.get('total')}",
        f"- dataset con ≥1 semantic_type: {ds.get('with_semantic_type')}/{ds.get('total')}",
        f"- colonne con description: {ds.get('columns_with_description')}/{columns_total}",
        f"- colonne con semantic_type: {ds.get('columns_with_semantic_type')}/{columns_total}",
    ]

    trunc = report.get("truncation") or {}
    lines += [
        "",
        "## 4. Troncamenti silenziosi (explore)",
        "",
        f"- liste figlie tagliate a {trunc.get('child_list_limit')} senza flag: "
        f"{len(trunc.get('over_limit') or [])} entità",
    ]
    for item in (trunc.get("over_limit") or [])[:10]:
        lines.append(f"  - {item.get('type')} `{item.get('slug')}`: {item.get('children')} figli")

    stale = report.get("stale_expectations") or []
    lines += [
        "",
        "## 5. Attese stantie nell'eval set",
        "",
        f"- slug attesi non più nel catalogo: {len(stale)}",
    ]
    for item in stale[:10]:
        lines.append(f"  - {item.get('q')} → `{item.get('slug')}`")
    lines.append("")
    return "\n".join(lines)
