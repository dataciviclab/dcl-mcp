"""Tool context — fetch artefatti (FakeHttpClient) e navigazione."""

from __future__ import annotations

import json

import pytest
from lab_connectors.http import HttpResult
from lab_connectors.testing import FakeHttpClient, fake_response

import dcl_mcp.app as app
import dcl_mcp.context.fetch as ctx_fetch
import dcl_mcp.context.tools as context_tools
from dcl_mcp.gcs.resolver import GcsResolveError
from tests.conftest import SAMPLE_INDEX


def _patch_fetch(fake: FakeHttpClient, path: str, text: str = "", status: int = 200) -> None:
    """Register a response for one of the context-branch artifact URLs."""
    url = f"{ctx_fetch.RAW_BASE}/{path}"
    resp = fake_response(status, text=text)
    err = Exception(f"HTTP {status}") if status >= 400 else None
    fake.responses[url] = HttpResult(response=resp, err=err)
    ctx_fetch.artifact_cache.invalidate(path)


def _use_fake(fake: FakeHttpClient) -> None:
    # Client HTTP condiviso (app): context e discussions usano lo stesso.
    app._http = fake


def _clear_fake() -> None:
    app._http = None
    ctx_fetch.artifact_cache.clear()


@pytest.fixture(autouse=True)
def _reset_state():
    """Isola lo stato globale del server tra i test."""
    yield
    _clear_fake()


# ── fetch-based tools ─────────────────────────────────────────────────────────


@pytest.mark.contract
def test_session_bootstrap():
    fake = FakeHttpClient()
    _patch_fetch(fake, "session_bootstrap.md", text="# Session Bootstrap\n")
    _use_fake(fake)
    result = context_tools.session_bootstrap()

    assert result["format"] == "markdown"
    assert "Session Bootstrap" in result["content"]


@pytest.mark.contract
def test_workspace_triage_compact():
    fake = FakeHttpClient()
    _patch_fetch(
        fake,
        "workspace_triage.json",
        text='{"open_prs": 2, "radar": {"green": 3, "yellow": 1}, "registry_summary": []}',
    )
    _use_fake(fake)
    result = context_tools.workspace_triage()

    assert result["ok"] is True
    assert result["prs"] == 2
    assert result["radar"]["green"] == 3


@pytest.mark.contract
def test_workspace_triage_section_and_invalid():
    fake = FakeHttpClient()
    _patch_fetch(fake, "workspace_triage.json", text='{"warnings": ["w1"], "radar": {}}')
    _use_fake(fake)

    section = context_tools.workspace_triage(section="warnings")
    assert section["content"] == {"warnings": ["w1"]}

    invalid = context_tools.workspace_triage(section="nope")
    assert invalid["ok"] is False


@pytest.mark.contract
def test_fetch_http_errors_return_error_dict():
    fake = FakeHttpClient()
    _patch_fetch(fake, "session_bootstrap.md", status=403)
    _use_fake(fake)
    result = context_tools.session_bootstrap()
    assert "error" in result

    fake2 = FakeHttpClient()
    _patch_fetch(fake2, "workspace_triage.json", status=404)
    _use_fake(fake2)
    assert "error" in context_tools.workspace_triage()


@pytest.mark.regression
def test_fetch_does_not_cache_http_error_body():
    """Un 404 non è un artefatto: il corpo d'errore non entra in cache."""
    fake = FakeHttpClient()
    url = f"{ctx_fetch.RAW_BASE}/session_bootstrap.md"
    # Come il client reale: response presente, nessuna eccezione.
    fake.responses[url] = HttpResult(response=fake_response(404, text="404: Not Found"), err=None)
    ctx_fetch.artifact_cache.invalidate("session_bootstrap.md")
    _use_fake(fake)

    result = context_tools.session_bootstrap()

    assert "error" in result
    assert "404" in result["message"] or "404" in str(result["error"])
    assert ctx_fetch.artifact_cache.get("session_bootstrap.md") is None


# ── lab_map / find / explore ──────────────────────────────────────────────────


@pytest.mark.contract
def test_lab_map_tree():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    content = context_tools.lab_map()["content"]

    assert content["ok"] is True
    assert content["totals"]["datasets"] == 3
    assert any(d["slug"] == "territorio-ambiente" for d in content["domains"])
    assert content["sources"]["ispra"] == 1


@pytest.mark.contract
def test_lab_map_domain_filter():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    content = context_tools.lab_map(domain="territorio-ambiente")["content"]
    assert [d["slug"] for d in content["domains"]] == ["territorio-ambiente"]


@pytest.mark.contract
def test_lab_map_datasets_view_enumerates():
    """view=datasets: enumerazione con anno, freschezza e accessibilità."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _patch_fetch(
        fake,
        "workspace_triage.json",
        text=json.dumps(
            {
                "registry_summary": [
                    {
                        "repo": "rifiuti-urbani",
                        "updated_at": "2026-11-22",
                        "signals_detail": [
                            {
                                "id": "ispra_ru_base",
                                "run": {"year": 2024, "started_at": "2026-11-06T22:12:55Z"},
                            }
                        ],
                    }
                ]
            }
        ),
    )
    _use_fake(fake)

    content = context_tools.lab_map(view="datasets")["content"]
    assert content["count"] == len(content["datasets"]) == 3
    row = next(r for r in content["datasets"] if r["slug"] == "ispra_ru_base")
    assert row["years"] == {"start": 2010, "end": 2024}
    assert row["gcs_available"] is True
    assert row["snapshot_year"] == 2024
    assert row["last_run"] == "2024-11-06T22:12:55Z"
    assert row["run_year"] == 2024

    filtered = context_tools.lab_map(domain="territorio-ambiente", view="datasets")["content"]
    assert filtered["count"] == 1


@pytest.mark.contract
def test_lab_map_invalid_view_is_honest():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    result = context_tools.lab_map(view="nope")
    assert result["ok"] is False
    assert result["valid_views"] == ["tree", "datasets"]


@pytest.mark.contract
def test_workspace_triage_registry_strips_legacy_signals_detail():
    """Compat: un triage ACB < v8 con signals_detail non gonfia la risposta."""
    fake = FakeHttpClient()
    _patch_fetch(
        fake,
        "workspace_triage.json",
        text=json.dumps(
            {
                "registry_summary": [
                    {
                        "repo": "appalti-pubblici",
                        "updated_at": "2026-11-16",
                        "datasets": 16,
                        "signals_detail": [{"id": "anac_bandi_gara", "run": {"year": 2026}}],
                    }
                ]
            }
        ),
    )
    _use_fake(fake)

    compact = context_tools.workspace_triage(section="registry")
    repo = compact["content"]["registry_summary"][0]
    assert "signals_detail" not in repo
    assert repo["updated_at"] == "2026-11-16"

    full = context_tools.workspace_triage(section="registry", detail=True)
    assert "signals_detail" not in full["content"]["registry_summary"][0]
    assert "lab_map" in full["content"]["note"]


@pytest.mark.regression
def test_find_invalid_type_is_honest():
    """type= sconosciuto: ok:false coi tipi validi, non zero risultati silenziosi."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    result = context_tools.find(query="appalti", type="boh")

    assert result["ok"] is False
    assert "boh" in result["error"]
    assert "dataset" in result["valid_types"]
    assert "mart" in result["valid_types"]

    # Gli alias storici continuano a funzionare.
    assert context_tools.find(query="appalti", type="datasets")["content"]["ok"] is True


@pytest.mark.contract
def test_find_invalid_domain_is_honest():
    """domain= sconosciuto non deve sembrare zero risultati del catalogo."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    result = context_tools.find(query="rifiuti", domain="dominio-inesistente")

    assert result["ok"] is False
    assert "dominio-inesistente" in result["error"]
    assert "territorio-ambiente" in result["valid_domains"]
    # domain="" resta "nessun filtro", come in lab_map
    empty = context_tools.find(query="rifiuti", domain="")
    assert empty["ok"] is True
    assert empty["content"]["returned"] >= 1


@pytest.mark.contract
def test_explore_source_exposes_acb_metadata():
    """ACB pubblica name/licenza/portale/verdict: explore(source) li espone."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    card = context_tools.explore(ref="ispra")["content"]

    assert card["found"] is True and card["type"] == "source"
    assert card["name"].startswith("ISPRA —")
    assert card["license"] == "cc-by-4.0"
    assert card["license_status"] == "declared"
    assert card["portal_url"] == "https://www.dati.gov.it"
    assert card["verdict"] == "STABLE"
    assert card["freshness_hours"] == 2.5
    assert card["usage"]["n_datasets"] == 1


@pytest.mark.contract
def test_find_source_by_human_name():
    """La ricerca source usa anche il nome ACB, non solo lo slug."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    content = context_tools.find(query="Istituto Superiore Protezione Ricerca", type="source")[
        "content"
    ]

    assert content["returned"] >= 1
    assert content["results"][0]["slug"] == "ispra"
    assert content["results"][0]["name"].startswith("ISPRA —")


@pytest.mark.contract
def test_explore_dataset_published_years_and_orphan_marts():
    """published_years da partitions; mart orfano dal fallback topic_index.marts."""
    fake = FakeHttpClient()
    idx = json.loads(json.dumps(SAMPLE_INDEX))
    orphan = {
        "slug": "mit_incidentalita_mensile",
        "name": "Incidentalita Mensile",
        "source_id": "mit",
        "registry_source": "appalti-pubblici",
        "domain": None,
        "category": "trasporti",
        "location": {
            "type": "gcs",
            "path": "gs://dataciviclab-clean/mit_incidentalita_mensile/*/f.parquet",
            "multi_file": True,
        },
        "partitions": {"2024": 100, "2025": 200},
        "mart_refs": [],
    }
    idx["datasets"]["mit"] = [orphan]
    idx["by_slug"]["mit_incidentalita_mensile"] = {
        "name": "Incidentalita Mensile",
        "source_id": "mit",
        "registry_source": "appalti-pubblici",
        "domain": None,
        "category": "trasporti",
    }
    idx["marts"]["mit_incidentalita_mensile__mart_mensile"] = {
        "dataset": "mit_incidentalita_mensile",
        "layout": "year",
        "location": {"type": "gcs", "path": "gs://dataciviclab-mart/x.parquet"},
    }
    _patch_fetch(fake, "topic_index.json", text=json.dumps(idx))
    _use_fake(fake)

    card = context_tools.explore(ref="mit_incidentalita_mensile")["content"]

    assert card["found"] is True
    assert card["published_years"] == [2024, 2025]
    assert card["marts"] == ["mit_incidentalita_mensile__mart_mensile"]

    found = context_tools.find(query="Incidentalita Mensile", type="dataset")["content"]
    row = next(r for r in found["results"] if r["slug"] == "mit_incidentalita_mensile")
    assert row["n_marts"] == 1
    assert row["marts"] == ["mit_incidentalita_mensile__mart_mensile"]


@pytest.mark.contract
def test_find_ambiguous_cig_and_oov_hints():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    cig = context_tools.find(query="CIG")["content"]
    assert cig["results"]
    assert "CIG è ambiguo" in cig["hint"]
    assert "inps_cig" in cig["hint"] and "anac_" in cig["hint"]

    # token sconosciuto (luogo) su una query che ha comunque risultati:
    # l'hint deve dire quale token non è nel catalogo
    place = context_tools.find(query="rifiuti xyzluogo")["content"]
    assert place["results"]
    assert "xyzluogo" in place["hint"]
    assert "comune" in place["hint"]

    # CUP da solo: hint dedicato quando il catalogo ha risultati
    import copy

    index = copy.deepcopy(SAMPLE_INDEX)
    index["datasets"]["anac"][0]["columns"].append(
        {
            "name": "cup",
            "type": "VARCHAR",
            "role": "dimension",
            "semantic_type": "cup_code",
            "description": "Codice Unico di Progetto",
        }
    )
    _patch_fetch(fake, "topic_index.json", text=json.dumps(index))
    cup = context_tools.find(query="CUP")["content"]
    assert cup["results"]
    assert "Codice Unico di Progetto" in cup["hint"]


@pytest.mark.contract
def test_find_mart_only_tokens_do_not_flood():
    """Query formate solo da 'mart'/'__mart': nessun match, niente inondazione."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    for query, entity_type in (
        ("mart", None),
        ("__mart", None),
        ("mart", "mart"),
        ("__mart", "mart"),
    ):
        content = context_tools.find(query=query, type=entity_type)["content"]
        assert content["total_catalog"] == 0
        assert content["results"] == []


@pytest.mark.contract
def test_find_mart_by_slug_and_dataset_marts():
    """I mart sono ricercabili (type=mart) e il dataset espone i mart."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    mart = context_tools.find(query="ispra_ru_base__mart_comuni", type="mart")["content"]
    assert mart["results"] and mart["results"][0]["type"] == "mart"
    assert mart["results"][0]["slug"] == "ispra_ru_base__mart_comuni"
    assert mart["results"][0]["dataset"] == "ispra_ru_base"
    assert mart["results"][0]["primary_key"] == ["anno", "codice_istat"]

    ds = context_tools.find(query="rifiuti urbani", type="dataset")["content"]
    first = next(r for r in ds["results"] if r["slug"] == "ispra_ru_base")
    assert first["marts"] == ["ispra_ru_base__mart_comuni"]


@pytest.mark.contract
def test_lab_map_invalid_domain_is_honest():
    """Dominio sconosciuto → ok:false + elenco domini validi (niente totali globali)."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    result = context_tools.lab_map(domain="inesistente")

    assert result["ok"] is False
    assert " Domini validi:" in result["error"]
    assert "territorio-ambiente" in result["valid_domains"]


@pytest.mark.contract
def test_find_ranks_dataset_with_parents():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    content = context_tools.find(query="ispra_ru_base", limit=5)["content"]

    assert content["ok"] is True
    assert content["total_catalog"] == len(content["results"])
    assert content["total"] == content["total_catalog"]
    top = content["results"][0]
    assert top["type"] == "dataset"
    assert top["parent_repo"] == "rifiuti-urbani"
    assert top["parent_domain"] == "territorio-ambiente"


@pytest.mark.regression
def test_find_total_catalog_is_not_capped_by_limit():
    """`total_catalog` era len(results), quindi al massimo `limit`."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    content = context_tools.find(query="rifiuti", limit=1)["content"]

    assert content["returned"] == 1
    assert content["total_catalog"] > content["returned"]
    assert content["total"] == content["total_catalog"]


@pytest.mark.contract
def test_find_type_filter_repo_and_no_github_by_default():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    repo = context_tools.find(query="toolkit", type="repo")["content"]
    assert repo["results"][0]["role"] == "infra"

    plain = context_tools.find(query="rifiuti")["content"]
    assert "issues" not in plain
    assert "total_external" not in plain


@pytest.mark.contract
def test_explore_dataset_repo_domain_not_found():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)

    card = context_tools.explore(ref="ispra_ru_base")["content"]
    assert card["found"] is True and card["type"] == "dataset"
    assert card["repo"]["role"] == "dati"

    repo = context_tools.explore(ref="rifiuti-urbani")["content"]
    assert repo["type"] == "repo" and repo["n_with_gcs"] == 1

    dom = context_tools.explore(ref="territorio-ambiente")["content"]
    assert dom["type"] == "domain" and "ispra_ru_base" in dom["datasets"]

    assert context_tools.explore(ref="does-not-exist")["content"]["found"] is False


@pytest.mark.contract
def test_explore_mart_describes_parquet_when_registry_empty(monkeypatch):
    """Le colonne dei mart vengono dal DESCRIBE del parquet (audit 4)."""
    fake = FakeHttpClient()
    idx = json.loads(json.dumps(SAMPLE_INDEX))
    idx["datasets"]["ispra"][0]["mart_refs"] = ["ispra_ru_base__mart_comuni"]
    _patch_fetch(fake, "topic_index.json", text=json.dumps(idx))
    _use_fake(fake)

    monkeypatch.setattr(
        "dcl_mcp.gcs.resolver.resolve",
        lambda topic, slug, layer="clean": {
            "read_paths": ["gs://dataciviclab-mart/x.parquet"],
            "gs_path": "gs://dataciviclab-mart/eurostat/x/mart_expenditure.parquet",
            "name": "Mart Expenditure",
        },
    )
    monkeypatch.setattr(
        "dcl_mcp.gcs.resolver.describe_parquet_columns",
        lambda paths: [{"name": "pil", "type": "DOUBLE"}, {"name": "export", "type": "DOUBLE"}],
    )
    content = context_tools.explore(ref="ispra_ru_base__mart_comuni")["content"]

    assert content["type"] == "mart"
    assert [c["name"] for c in content["columns"]] == ["pil", "export"]
    assert content["primary_key"] == ["anno", "codice_istat"]
    assert "note" not in content
    # gcs_path e query_hint devono puntare al mart, non al clean parent
    assert content["gcs_path"] == "gs://dataciviclab-mart/eurostat/x/mart_expenditure.parquet"
    assert "gs_path" not in content
    assert 'layer="mart"' in content["query_hint"]


@pytest.mark.regression
def test_explore_unknown_mart_keeps_note_when_schema_is_available(monkeypatch):
    """Il note 'non è nei mart noti' non va cancellato dal DESCRIBE riuscito."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    monkeypatch.setattr(
        "dcl_mcp.gcs.resolver.resolve",
        lambda topic, slug, layer="clean": {
            "read_paths": ["gs://dataciviclab-mart/x.parquet"],
            "gs_path": "gs://dataciviclab-mart/x.parquet",
            "name": "x",
        },
    )
    monkeypatch.setattr(
        "dcl_mcp.gcs.resolver.describe_parquet_columns",
        lambda paths: [{"name": "anno", "type": "INTEGER"}],
    )

    content = context_tools.explore(ref="ispra_ru_base__mart_fantasma")["content"]

    assert content["type"] == "mart"
    assert content["columns"] == [{"name": "anno", "type": "INTEGER"}]
    assert "non è nei mart noti" in content["note"]


@pytest.mark.contract
def test_explore_mart_without_schema_drops_parent_columns(monkeypatch):
    """DESCRIBE non disponibile: niente colonne/path del clean al posto del mart."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    monkeypatch.setattr(
        "dcl_mcp.gcs.resolver.resolve",
        lambda topic, slug, layer="clean": (_ for _ in ()).throw(GcsResolveError("nope")),
    )
    content = context_tools.explore(ref="ispra_ru_base__mart_comuni")["content"]

    assert content["type"] == "mart"
    assert "columns" not in content
    assert "gcs_path" not in content
    assert "query_hint" not in content
    assert "SELECT * FROM _data LIMIT 0" in content["note"]


# ── _search_github_issues ─────────────────────────────────────────────────────


@pytest.mark.adapter
def test_search_github_issues_error_and_malformed():
    fake = FakeHttpClient()
    fake.responses["https://api.github.com/search/issues"] = HttpResult(
        response=None, err=RuntimeError("403 rate limit exceeded")
    )
    _use_fake(fake)
    items, error = context_tools._search_github_issues("test", "tok", limit=5)
    assert items == []
    assert error and "403 rate limit" in error

    fake2 = FakeHttpClient()
    fake2.responses["https://api.github.com/search/issues"] = HttpResult(
        response=fake_response(200, text="not json"), err=None
    )
    _use_fake(fake2)
    items, error = context_tools._search_github_issues("test", "tok", limit=5)
    assert items == []
    assert error and "non JSON" in error


@pytest.mark.adapter
def test_search_github_issues_parses_items_and_pr():
    fake = FakeHttpClient()
    fake.responses["https://api.github.com/search/issues"] = HttpResult(
        response=fake_response(
            200,
            json_data={
                "items": [
                    {
                        "number": 42,
                        "title": "Test issue about rifiuti",
                        "state": "open",
                        "html_url": "https://github.com/dataciviclab/test-repo/issues/42",
                        "repository_url": "https://api.github.com/repos/dataciviclab/test-repo",
                    },
                    {
                        "number": 99,
                        "title": "feat: add rifiuti dataset",
                        "state": "open",
                        "html_url": "https://github.com/dataciviclab/repo/pull/99",
                        "repository_url": "https://api.github.com/repos/dataciviclab/repo",
                        "pull_request": {"url": "..."},
                    },
                ]
            },
        ),
        err=None,
    )
    _use_fake(fake)
    result, error = context_tools._search_github_issues("rifiuti", "tok", limit=5)

    assert error is None
    assert len(result) == 2
    assert result[0]["repo"] == "dataciviclab/test-repo"
    assert result[0]["type"] == "issue"
    assert result[1]["type"] == "pr"
    # Default: solo aperte (is:open) — le chiuse sporcano il segnale
    _, url, kwargs = fake.requests[0]
    assert "is:open" in kwargs["params"]["q"]


@pytest.mark.adapter
def test_find_include_github_merges_discussions(monkeypatch):
    """include_github=true aggiunge le top discussioni org-wide (GraphQL)."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    search_url = "https://api.github.com/search/issues"
    fake.responses[search_url] = HttpResult(
        response=fake_response(200, json_data={"items": []}), err=None
    )
    _use_fake(fake)

    def fake_graphql(query, variables):
        return {
            "search": {
                "discussionCount": 1,
                "nodes": [
                    {
                        "number": 443,
                        "title": "Rifiuti urbani",
                        "url": "https://github.com/orgs/dataciviclab/discussions/443",
                        "updatedAt": "2026-10-01T00:00:00Z",
                        "answerChosenAt": None,
                        "closed": False,
                        "category": {"name": "Domanda"},
                        "repository": {"nameWithOwner": "dataciviclab/rifiuti-urbani"},
                    }
                ],
            }
        }

    seen: dict = {}

    def fake_graphql_capture(query, variables):
        seen.update(variables)
        return fake_graphql(query, variables)

    monkeypatch.setattr("dcl_mcp.discussions.client._graphql", fake_graphql_capture)
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token")
    monkeypatch.setattr(app, "_ENV_LOADED", True)

    content = context_tools.find(query="rifiuti", include_github=True)["content"]

    assert content["discussions"][0]["number"] == 443
    assert content["discussions"][0]["type"] == "discussion"
    assert content["discussions"][0]["repo"] == "dataciviclab/rifiuti-urbani"
    # Discussion search di default solo aperte
    assert "is:open" in seen["query"]


@pytest.mark.regression
def test_find_include_github_accepts_personal_access_token(monkeypatch):
    """Regression: find leggeva solo GITHUB_TOKEN mentre github_* ne accettava 3."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    fake.responses["https://api.github.com/search/issues"] = HttpResult(
        response=fake_response(200, json_data={"items": []}), err=None
    )
    _use_fake(fake)
    monkeypatch.setattr(app, "_ENV_LOADED", True)
    for var in app.GITHUB_TOKEN_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GITHUB_PERSONAL_ACCESS_TOKEN", "pat-token")

    # La GraphQL passa dallo stesso FakeHttpClient: verifichiamo davvero
    # quale token è finito nell'header, non solo che la funzione sia chiamata.
    fake.responses["https://api.github.com/graphql"] = HttpResult(
        response=fake_response(
            200, json_data={"data": {"search": {"discussionCount": 0, "nodes": []}}}
        ),
        err=None,
    )

    content = context_tools.find(query="rifiuti", include_github=True)["content"]

    assert content["github_ok"] is True
    assert "github_errors" not in content
    graphql_calls = [call for call in fake.requests if call[1] == "https://api.github.com/graphql"]
    assert graphql_calls, "la ricerca discussioni non è partita"
    assert graphql_calls[0][2]["headers"]["Authorization"] == "Bearer pat-token"


@pytest.mark.adapter
def test_find_include_github_reports_auth_failure(monkeypatch):
    """Token assente/scaduto non deve sembrare 'nessun risultato'."""
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    fake.responses["https://api.github.com/search/issues"] = HttpResult(
        response=fake_response(401, text="Bad credentials"), err=None
    )
    _use_fake(fake)
    monkeypatch.setenv("GITHUB_TOKEN", "expired-token")
    monkeypatch.setattr(app, "_ENV_LOADED", True)

    def raising_graphql(query, variables):
        raise RuntimeError("GitHub GraphQL HTTP 401: Bad credentials")

    monkeypatch.setattr("dcl_mcp.discussions.client._graphql", raising_graphql)

    content = context_tools.find(query="rifiuti", include_github=True)["content"]

    assert content["github_ok"] is False
    assert content["issues"] == []
    assert content["discussions"] == []
    assert content["total_external"] == 0
    # un errore per sorgente (REST issues e GraphQL discussions)
    assert len(content["github_errors"]) == 2
    assert any("Bad credentials" in e for e in content["github_errors"])
    assert any("HTTP 401" in e for e in content["github_errors"])


@pytest.mark.adapter
def test_search_github_issues_filters_by_title_tokens():
    """Solo issue il cui titolo contiene tutti i token (audit giro 4)."""
    fake = FakeHttpClient()
    url = "https://api.github.com/search/issues"
    fake.responses[url] = HttpResult(
        response=fake_response(
            200,
            json_data={
                "items": [
                    {
                        "number": 1,
                        "title": "PNRR: report spesa farmaceutica 2024",
                        "state": "open",
                        "html_url": "https://github.com/dataciviclab/r/pull/1",
                        "repository_url": "https://api.github.com/repos/dataciviclab/r",
                        "pull_request": {},
                    },
                    {
                        "number": 2,
                        "title": "Riordino script italia-corpus",
                        "state": "open",
                        "html_url": "https://github.com/dataciviclab/r/issues/2",
                        "repository_url": "https://api.github.com/repos/dataciviclab/r",
                    },
                ]
            },
        ),
        err=None,
    )
    _use_fake(fake)
    # "pnrr" c'è solo nel titolo #1; "script" solo nel #2 → nessuna hit con entrambi
    assert context_tools._search_github_issues("pnrr script", "tok")[0] == []
    # query con un solo token → solo la issue pertinente
    fake2 = FakeHttpClient()
    fake2.responses[url] = fake.responses[url]
    _use_fake(fake2)
    result, _error = context_tools._search_github_issues("pnrr", "tok")
    assert [i["number"] for i in result] == [1]


@pytest.mark.adapter
def test_search_github_discussions_without_token(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(app, "_ENV_LOADED", True)
    items, error = context_tools._search_github_discussions("x", None)
    assert items == []
    assert error == context_tools.GITHUB_TOKEN_MISSING


# ── artifact TTL cache ────────────────────────────────────────────────────────


@pytest.mark.policy
def test_artifact_cache_reuses_topic_index():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text=json.dumps(SAMPLE_INDEX))
    _use_fake(fake)
    try:
        context_tools.lab_map()
        context_tools.lab_map()
        context_tools.find(query="ispra_ru_base", limit=1)
        context_tools.explore(ref="toolkit")
        assert ctx_fetch.artifact_cache.stats.entries >= 1
    finally:
        _clear_fake()


@pytest.mark.contract
def test_join_suggestions_tool_returns_dataset_pairs():
    fake = FakeHttpClient()
    index = {
        "datasets": {
            "anac": [
                {
                    "slug": "bandi",
                    "name": "Bandi",
                    "category": "appalti",
                    "period": {"start": 2020, "end": 2023},
                    "columns": [
                        {
                            "name": "cig",
                            "type": "VARCHAR",
                            "role": "dimension",
                            "semantic_type": "cig_code",
                        },
                        {
                            "name": "anno",
                            "type": "INTEGER",
                            "role": "dimension",
                            "semantic_type": "year",
                        },
                    ],
                },
                {
                    "slug": "subappalti",
                    "name": "Subappalti",
                    "category": "appalti",
                    "period": {"start": 2021, "end": 2023},
                    "columns": [
                        {
                            "name": "cig",
                            "type": "VARCHAR",
                            "role": "dimension",
                            "semantic_type": "cig_code",
                        },
                    ],
                },
            ]
        },
        "by_slug": {"subappalti": {"registry_source": "appalti-pubblici"}},
    }
    _patch_fetch(fake, "topic_index.json", text=json.dumps(index))
    _use_fake(fake)

    result = context_tools.join_suggestions("bandi")

    assert result["ok"] is True
    assert result["suggestions"][0]["slug"] == "subappalti"
    assert result["suggestions"][0]["repo"] == "appalti-pubblici"
    assert result["suggestions"][0]["on"][0]["type"] == "cig_code"


@pytest.mark.contract
def test_join_suggestions_tool_unknown_slug_is_honest():
    fake = FakeHttpClient()
    _patch_fetch(fake, "topic_index.json", text='{"datasets": {}}')
    _use_fake(fake)

    result = context_tools.join_suggestions("non_esiste")

    assert result["ok"] is True
    assert result["found"] is False
    assert "non presente" in result["message"]


@pytest.mark.contract
def test_topic_index_is_parsed_once(monkeypatch, sample_index):
    """La cache dell'oggetto evita json.loads di 2,4 MB a ogni chiamata."""
    calls = {"n": 0}

    def fake_download(path, retries, backoff, use_cache):
        calls["n"] += 1
        body = json.dumps(sample_index)
        ctx_fetch.artifact_cache.set(path, body)  # come il download reale
        return body

    monkeypatch.setattr(ctx_fetch, "_download", fake_download)
    ctx_fetch.artifact_cache.clear()
    ctx_fetch._parsed.clear()

    first = ctx_fetch.load_topic_index()
    second = ctx_fetch.load_topic_index()

    assert first is second
    assert calls["n"] == 1


@pytest.mark.contract
def test_fetch_is_single_flight(monkeypatch, sample_index):
    """Chiamate concorrenti sullo stesso path: un solo download."""
    import threading
    import time as _time

    calls = {"n": 0}

    def slow_download(path, retries, backoff, use_cache):
        calls["n"] += 1
        _time.sleep(0.05)
        body = json.dumps(sample_index)
        ctx_fetch.artifact_cache.set(path, body)  # come il download reale
        return body

    monkeypatch.setattr(ctx_fetch, "_download", slow_download)
    ctx_fetch.artifact_cache.clear()
    ctx_fetch._parsed.clear()

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(ctx_fetch.fetch("topic_index.json")))
        for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls["n"] == 1
    assert len(results) == 5
