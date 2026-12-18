"""Contratto della diagnostica discovery (``context.eval``).

La diagnostica produce i numeri con cui si decide se un fix a ``find`` ha
funzionato: se il calcolo delle metriche è sbagliato, il baseline è carta
strappata. Questi test bloccano le definizioni, non l'implementazione.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from dcl_mcp.context.eval import (
    build_report,
    evaluate,
    freshness,
    load_cases,
    metadata_coverage,
    render_markdown,
    stale_expectations,
    truncation,
)
from dcl_mcp.context.search import CHILD_LIST_LIMIT

pytestmark = pytest.mark.contract


def test_metrics_hit_mrr_zero_result(sample_index):
    cases = [
        {"q": "ispra_ru_base", "kind": "exact", "expect_any": ["ispra_ru_base"]},
        {"q": "bandi di gara", "kind": "intent", "expect_any": ["anac_bandi_gara"]},
        {"q": "dataset_fantasma", "kind": "intent", "expect_any": ["anac_bandi_gara"]},
    ]
    result = evaluate(sample_index, cases, limit=10)

    assert result["n_cases"] == 3
    assert result["hit_rate"] == round(2 / 3, 3)
    assert result["mrr"] == round((1.0 + 1.0 + 0.0) / 3, 3)
    # Un caso su tre non restituisce nulla: è il sintomo "non c'è niente".
    assert result["zero_result_rate"] == round(1 / 3, 3)
    assert [c["rank"] for c in result["cases"]] == [1, 1, None]


def test_noise_and_absence_are_measured_separately(sample_index):
    cases = [
        # 'entrate' deve trovare bdap_entrate_stato ma non inciampare in un
        # rumore dichiarato: qui il rumore c'è, quindi la violazione si conta.
        {
            "q": "entrate",
            "kind": "noise_probe",
            "expect_any": ["bdap_entrate_stato"],
            "must_not_top3": ["bdap_entrate_stato"],
        },
        {"q": "inesistente_xyz", "kind": "absence", "expect_empty": True},
    ]
    result = evaluate(sample_index, cases)

    assert result["noise_violations"] == 1
    assert result["absence_ok_rate"] == 1.0
    # I casi absence non entrano nelle metriche di hit: non hanno un bersaglio.
    assert result["n_cases"] == 2
    assert result["by_kind"]["absence"]["measured"] == 0


def test_exposure_counts_hidden_matches(sample_index):
    # limit=1 su una query con 3 entità: i match nascosti si contano anche
    # quando il bersaglio non entra in top-1.
    report = build_report(
        sample_index,
        [{"q": "rifiuti", "kind": "intent", "expect_any": ["ispra_ru_base"]}],
        limit=1,
    )
    case = report["cases"][0]
    assert case["total"] > 1
    assert case["returned"] == 1
    assert report["exposure"]["cases_over_limit"] == 1
    assert report["exposure"]["hidden_max"] == case["total"] - 1


def test_load_cases_rejects_unusable_rows():
    cases, errors = load_cases(
        [
            {"q": "ok", "kind": "intent", "expect_any": ["ispra_ru_base"]},
            {"q": "", "expect_any": ["x"]},
            {"q": "senza attese"},
            {"q": "kind errato", "kind": "boh", "expect_any": ["x"]},
        ]
    )
    assert [c["q"] for c in cases] == ["ok"]
    assert len(errors) == 3


def test_stale_expectations_flags_unknown_slugs(sample_index):
    stale = stale_expectations(
        sample_index,
        [
            {"q": "a", "expect_any": ["ispra_ru_base", "rinominato_dopo"]},
            {"q": "b", "must_not_top3": ["sparito"]},
        ],
    )
    assert {s["slug"] for s in stale} == {"rinominato_dopo", "sparito"}


def test_metadata_coverage_counts_fields(sample_index):
    coverage = metadata_coverage(sample_index)["datasets"]
    assert coverage["total"] == 3
    assert coverage["with_description"] == 3
    assert coverage["with_semantic_type"] == 1  # solo anac_bandi_gara ha cig_code
    assert coverage["columns_total"] == 2
    assert coverage["columns_with_semantic_type"] == 1


def test_freshness_uses_explicit_now(sample_index):
    index = {**sample_index, "generated_at": "2026-11-16T06:00:00", "schema_version": 7}
    fresh = freshness(index, now=datetime(2026, 11, 16, 8, 0, tzinfo=UTC))
    assert fresh["age_hours"] == 2.0
    assert fresh["stale"] is False

    old = freshness(index, now=datetime(2026, 11, 18, 8, 0, tzinfo=UTC))
    assert old["stale"] is True

    assert freshness({"generated_at": "non-una-data"}, now=datetime.now(UTC))["stale"] is True


def test_truncation_uses_shared_limit(sample_index):
    big = dict(sample_index)
    big["by_repo"] = {"enorme": [f"ds_{i}" for i in range(CHILD_LIST_LIMIT + 2)]}
    over = truncation(big)["over_limit"]
    assert over == [{"type": "repo", "slug": "enorme", "children": CHILD_LIST_LIMIT + 2}]


def test_report_is_json_serializable_and_rendered(sample_index):
    report = build_report(
        sample_index,
        [{"q": "bandi di gara", "kind": "intent", "expect_any": ["anac_bandi_gara"]}],
    )
    assert json.loads(json.dumps(report))["metrics"]["hit_rate"] == 1.0
    markdown = render_markdown(report)
    assert "# Diagnostica discovery" in markdown
    assert "## 1. Qualità della query (find)" in markdown
    assert "## 4. Troncamenti silenziosi (explore)" in markdown
