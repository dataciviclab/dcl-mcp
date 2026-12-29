"""Resolver GCS (clean/mart) e tool gcs_query."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from dcl_mcp.gcs import resolver
from dcl_mcp.gcs import tools as gcs_tools
from dcl_mcp.gcs.resolver import (
    GcsResolveError,
    resolve,
    resolve_clean,
    resolve_mart,
    to_read_paths,
    validate_sql,
)

pytestmark = pytest.mark.pure_unit


@pytest.fixture(autouse=True)
def _clear_registry_cache():
    yield
    resolver._registry_cache.clear()
    resolver._schema_cache.clear()


# ── to_read_paths / bucket allowlist ──────────────────────────────────────────


def test_single_file_becomes_https():
    paths = to_read_paths("gs://dataciviclab-clean/rifiuti/x/2024/x_clean.parquet")
    assert paths == [
        "https://storage.googleapis.com/dataciviclab-clean/rifiuti/x/2024/x_clean.parquet"
    ]


def test_glob_stays_gs_for_httpfs():
    glob_path = "gs://dataciviclab-clean/appalti_pubblici/anac_bandi_gara/*/anac_*_clean.parquet"
    assert to_read_paths(glob_path) == [glob_path]


def test_foreign_bucket_rejected():
    with pytest.raises(GcsResolveError, match="Bucket non permesso"):
        to_read_paths("gs://other-bucket/file.parquet")


# ── resolve_clean ─────────────────────────────────────────────────────────────


def test_resolve_clean_single_file(sample_index):
    resolved = resolve_clean(sample_index, "ispra_ru_base")
    assert resolved["layer"] == "clean"
    assert resolved["read_paths"][0].startswith("https://storage.googleapis.com/")
    assert resolved["gs_path"].startswith("gs://dataciviclab-clean/")


def test_resolve_clean_glob(sample_index):
    resolved = resolve_clean(sample_index, "anac_bandi_gara")
    assert "*" in resolved["read_paths"][0]
    assert resolved["read_paths"][0].startswith("gs://")


def test_resolve_clean_unknown_slug(sample_index):
    with pytest.raises(GcsResolveError, match="non trovato"):
        resolve_clean(sample_index, "nope")


def test_resolve_clean_without_location(sample_index):
    with pytest.raises(GcsResolveError, match="senza location"):
        resolve_clean(sample_index, "bdap_entrate_stato")


# ── resolve_mart ──────────────────────────────────────────────────────────────


def _fake_registry(marts):
    return SimpleNamespace(marts=[SimpleNamespace(**m) for m in marts])


_MARTS = [
    {
        "slug": "anzianita__anzianita_comparti",
        "dataset": "anzianita",
        "table": "anzianita_comparti",
        "name": "",
        "location": SimpleNamespace(
            path="gs://dataciviclab-mart/conto-annuale/anzianita/2024/anzianita_comparti.parquet"
        ),
    },
    {
        "slug": "anzianita__altra_tabella",
        "dataset": "anzianita",
        "table": "altra_tabella",
        "name": "",
        "location": SimpleNamespace(
            path="gs://dataciviclab-mart/conto-annuale/anzianita/2024/altra_tabella.parquet"
        ),
    },
]


@pytest.fixture
def mart_index(sample_index):
    """Indice con un dataset 'anzianita' il cui registry ha 2 mart."""
    entry = {
        "slug": "anzianita",
        "name": "Anzianita",
        "stage": "published",
        "source_id": "openbdap",
        "registry_source": "open-conto-annuale",
        "category": "pa",
    }
    sample_index["datasets"]["openbdap"] = [entry]
    sample_index["by_slug"]["anzianita"] = {
        "name": "Anzianita",
        "stage": "published",
        "source_id": "openbdap",
        "registry_source": "open-conto-annuale",
        "domain": None,
        "category": "pa",
    }
    # Questo fixture collauda il fallback registry (topic_index senza `marts`).
    sample_index.pop("marts", None)
    return sample_index


def test_resolve_mart_exact_slug(monkeypatch, mart_index):
    monkeypatch.setattr(resolver, "load_registry_github", lambda repo: _fake_registry(_MARTS))
    resolved = resolve_mart(mart_index, "anzianita__anzianita_comparti")
    assert resolved["layer"] == "mart"
    assert resolved["table"] == "anzianita_comparti"
    assert resolved["read_paths"][0].startswith("https://storage.googleapis.com/dataciviclab-mart/")


def test_resolve_mart_dataset_slug_ambiguous(monkeypatch, mart_index):
    monkeypatch.setattr(resolver, "load_registry_github", lambda repo: _fake_registry(_MARTS))
    with pytest.raises(GcsResolveError, match="dataset__table"):
        resolve_mart(mart_index, "anzianita")


def test_resolve_mart_dataset_slug_single(monkeypatch, mart_index):
    only_one = [_MARTS[0]]
    monkeypatch.setattr(resolver, "load_registry_github", lambda repo: _fake_registry(only_one))
    resolved = resolve_mart(mart_index, "anzianita")
    assert resolved["slug"] == "anzianita__anzianita_comparti"


def test_resolve_mart_unknown(monkeypatch, mart_index):
    monkeypatch.setattr(resolver, "load_registry_github", lambda repo: _fake_registry([]))
    # dataset presente nell'indice ma senza mart nel registry
    with pytest.raises(GcsResolveError, match="Nessun mart"):
        resolve_mart(mart_index, "ispra_ru_base")
    # dataset completely unknown → fallisce prima la risoluzione del repo
    with pytest.raises(GcsResolveError, match="repo produttore"):
        resolve_mart(mart_index, "unknown_ds")


_MART_VIEW = {
    "anzianita__anzianita_comparti": {
        "dataset": "anzianita",
        "layout": "year",
        "location": {
            "type": "gcs",
            "path": "gs://dataciviclab-mart/conto-annuale/anzianita/2024/anzianita_comparti.parquet",
            "multi_file": False,
        },
    },
    "anzianita__altra_tabella": {
        "dataset": "anzianita",
        "layout": "year",
        "location": {
            "type": "gcs",
            "path": "gs://dataciviclab-mart/conto-annuale/anzianita/2024/altra_tabella.parquet",
            "multi_file": False,
        },
    },
}


@pytest.fixture
def mart_view_index(mart_index):
    """Indice con la vista ``marts`` materializzata da ACB."""
    mart_index["marts"] = dict(_MART_VIEW)
    return mart_index


def _no_registry(repo):
    raise AssertionError("con topic_index.marts non si carica il registry del repo")


def test_resolve_mart_from_view_without_registry(monkeypatch, mart_view_index):
    monkeypatch.setattr(resolver, "load_registry_github", _no_registry)

    resolved = resolve_mart(mart_view_index, "anzianita__anzianita_comparti")

    assert resolved["layer"] == "mart"
    assert resolved["dataset"] == "anzianita"
    assert resolved["table"] == "anzianita_comparti"
    assert resolved["gs_path"].startswith("gs://dataciviclab-mart/")
    assert resolved["read_paths"][0].startswith("https://storage.googleapis.com/")


def test_resolve_mart_from_view_dataset_slug_single(monkeypatch, mart_index):
    mart_index["marts"] = {"anzianita__anzianita_comparti": _MART_VIEW["anzianita__anzianita_comparti"]}
    monkeypatch.setattr(resolver, "load_registry_github", _no_registry)

    resolved = resolve_mart(mart_index, "anzianita")
    assert resolved["slug"] == "anzianita__anzianita_comparti"


def test_resolve_mart_from_view_dataset_slug_ambiguous(monkeypatch, mart_view_index):
    monkeypatch.setattr(resolver, "load_registry_github", _no_registry)
    with pytest.raises(GcsResolveError, match="dataset__table"):
        resolve_mart(mart_view_index, "anzianita")


def test_resolve_mart_from_view_without_location(monkeypatch, mart_index):
    mart_index["marts"] = {"anzianita__rotto": {"dataset": "anzianita", "layout": "flat"}}
    monkeypatch.setattr(resolver, "load_registry_github", _no_registry)
    with pytest.raises(GcsResolveError, match="senza location GCS nel topic_index"):
        resolve_mart(mart_index, "anzianita__rotto")


def test_resolve_dispatch_and_bad_layer(sample_index):
    assert resolve(sample_index, "ispra_ru_base", layer="clean")["layer"] == "clean"
    with pytest.raises(GcsResolveError, match="Layer"):
        resolve(sample_index, "x", layer="raw")


# ── validate_sql ──────────────────────────────────────────────────────────────


def test_validate_sql_accepts_select_and_cte():
    assert validate_sql("SELECT * FROM _data") == "SELECT * FROM _data"
    assert validate_sql("select count(*) from _data;") == "select count(*) from _data"
    # CTE ammesse (audit giro 3: le query di analysis reali le usano)
    cte = "WITH t AS (SELECT anno FROM _data) SELECT anno, count(*) FROM t GROUP BY 1"
    assert validate_sql(cte) == cte


def test_validate_sql_rejects_non_select_and_multi():
    # Il serializzatore AST di DuckDB rifiuta da sé tutto ciò che non è SELECT.
    for bad in (
        "UPDATE _data SET x = 1",
        "DROP TABLE _data",
        "ATTACH 'x.db'",
        "PRAGMA database_list",
        "SET threads = 1",
        "CALL foo()",
        "COPY _data TO '/tmp/x.csv'",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SELECT * FROM _data; DROP TABLE _data",
    ):
        with pytest.raises(GcsResolveError, match="SELECT"):
            validate_sql(bad)

    # Due SELECT sono comunque due istruzioni.
    with pytest.raises(GcsResolveError, match="sola"):
        validate_sql("SELECT * FROM _data; SELECT 1")
    with pytest.raises(GcsResolveError, match="vuota"):
        validate_sql("   ")
    with pytest.raises(GcsResolveError, match="_data"):
        validate_sql("SELECT 1")


@pytest.mark.regression
def test_validate_sql_rejects_string_sources():
    """`FROM '/tmp/x.csv'` è sintassi DuckDB valida e legge il file.

    Il vecchio check cancellava i letterali prima di estrarre le sorgenti,
    quindi la tabella-stringa era invisibile e bastava che `_data`
    comparisse altrove. Trovato in review sulla PR #4.
    """
    for bad in (
        "SELECT * FROM _data, '/tmp/seg.csv'",
        "WITH _data AS (SELECT * FROM '/tmp/seg.csv') SELECT * FROM _data",
        "SELECT * FROM (SELECT * FROM _data), '/tmp/seg.csv'",
        "SELECT * FROM '/tmp/seg.csv' WHERE 1 IN (SELECT 1 FROM _data)",
        "SELECT * FROM '/tmp/seg.parquet'",
    ):
        with pytest.raises(GcsResolveError, match="Sorgente non permessa"):
            validate_sql(bad)


def test_validate_sql_keyword_columns_are_not_false_positives():
    """Una colonna che si chiama come una keyword non è una minaccia."""
    for ok in (
        "SELECT copy FROM _data",
        "SELECT * FROM _data WHERE drop = 1",
        'SELECT "export" FROM _data',
        "SELECT * FROM _data WHERE load IS NULL",
    ):
        assert validate_sql(ok) == ok


def test_validate_sql_accepts_schema_qualified_data():
    """`main._data` è la stessa view: il vecchio regex la rifiutava."""
    assert validate_sql("SELECT * FROM main._data") == "SELECT * FROM main._data"


def test_validate_sql_quoted_column_not_false_positive():
    """Colonne legittime con nome keyword: "export" nel mart eurostat (audit giro 4)."""
    assert (
        validate_sql('SELECT "export" FROM _data LIMIT 5') == 'SELECT "export" FROM _data LIMIT 5'
    )
    assert (
        validate_sql('SELECT anno, "export", count(*) FROM _data GROUP BY 1, 2')
        == 'SELECT anno, "export", count(*) FROM _data GROUP BY 1, 2'
    )
    # Le stringhe letterali non devono triggerare la guardia
    assert validate_sql("SELECT * FROM _data WHERE x = 'copy'") == (
        "SELECT * FROM _data WHERE x = 'copy'"
    )


@pytest.mark.regression
def test_validate_sql_rejects_data_substring_bypass():
    """Il vecchio check era `"_data" in sql`: bastava una stringa per passare.

    `SELECT 1 WHERE '_data' = '_data'` non toccava `_data` e veniva eseguita.
    """
    for bad in (
        "SELECT 1 WHERE '_data' = '_data'",
        "SELECT 'x_data' AS col",
        "SELECT * FROM _data WHERE nota = '_data'",
    ):
        if "FROM _data" in bad:
            # Il riferimento alla tabella è reale: la query è legittima.
            assert validate_sql(bad) == bad
            continue
        with pytest.raises(GcsResolveError, match="_data"):
            validate_sql(bad)


@pytest.mark.regression
def test_validate_sql_rejects_filesystem_functions():
    """Nessuna table function di lettura: l'unica sorgente è `_data`.

    `SELECT content FROM read_text('/etc/hostname') WHERE '_data' = '_data'`
    leggeva un file locale prima di questo check.
    """
    for bad in (
        "SELECT content FROM read_text('/etc/hostname') WHERE '_data' = '_data'",
        "SELECT * FROM read_parquet('https://example.com/x.parquet') WHERE '_data' = '_data'",
        "SELECT * FROM glob('/home/*') WHERE '_data' = '_data'",
        "SELECT * FROM parquet_scan('/tmp/x.parquet') WHERE '_data' = '_data'",
        "SELECT * FROM sqlite_scan('/tmp/x.db', 't') WHERE '_data' = '_data'",
        "SELECT * FROM _data WHERE read_text('/etc/passwd') IS NOT NULL",
    ):
        with pytest.raises(GcsResolveError, match="non permessa"):
            validate_sql(bad)


@pytest.mark.regression
def test_validate_sql_rejects_unknown_source():
    with pytest.raises(GcsResolveError, match="Sorgente non permessa"):
        validate_sql("SELECT * FROM altre_tabelle")
    with pytest.raises(GcsResolveError, match="Sorgente non permessa"):
        validate_sql("SELECT * FROM _data JOIN segreto USING (id)")
    # CTE mai definita
    with pytest.raises(GcsResolveError, match="Sorgente non permessa"):
        validate_sql("SELECT * FROM fantasma")


def test_validate_sql_allows_cte_chain_and_unnest():
    cte = "WITH a AS (SELECT anno FROM _data), b AS (SELECT * FROM a) SELECT * FROM b"
    assert validate_sql(cte) == cte
    assert validate_sql("SELECT unnest([1, 2]) AS n, count(*) FROM _data") == (
        "SELECT unnest([1, 2]) AS n, count(*) FROM _data"
    )
    # Sottoquery in FROM: la sorgente interna è comunque `_data`.
    assert validate_sql("SELECT * FROM (SELECT anno FROM _data) t") == (
        "SELECT * FROM (SELECT anno FROM _data) t"
    )
    # Spine temporali: generatori in memoria, non letture dal filesystem.
    spine = "SELECT a.anno FROM generate_series(2010, 2024) AS a(anno) CROSS JOIN _data"
    assert validate_sql(spine) == spine
    assert validate_sql("SELECT * FROM range(3) AS r(i) CROSS JOIN _data") == (
        "SELECT * FROM range(3) AS r(i) CROSS JOIN _data"
    )


def test_describe_parquet_columns_local(tmp_path):
    import duckdb

    parquet = tmp_path / "m.parquet"
    duckdb.execute(f"COPY (SELECT 1 AS year, 2.5 AS \"export\") TO '{parquet}' (FORMAT PARQUET)")
    cols = resolver.describe_parquet_columns([str(parquet)])
    assert [c["name"] for c in cols] == ["year", "export"]
    assert resolver.describe_parquet_columns([]) is None
    assert resolver.describe_parquet_columns([str(tmp_path / "missing.parquet")]) is None


def test_describe_parquet_columns_is_cached(tmp_path):
    """Il DESCRIBE è un round-trip GCS: seconda chiamata dalla cache."""
    import duckdb

    parquet = tmp_path / "cached.parquet"
    duckdb.execute(f"COPY (SELECT 1 AS anno) TO '{parquet}' (FORMAT PARQUET)")

    first = resolver.describe_parquet_columns([str(parquet)])
    assert first == [{"name": "anno", "type": "INTEGER"}]
    assert resolver._schema_cache.stats.entries == 1

    # Rimuovere il file non conta: la cache risponde senza toccare DuckDB.
    parquet.unlink()
    assert resolver.describe_parquet_columns([str(parquet)]) == first


# ── gcs_query tool ────────────────────────────────────────────────────────────


@pytest.mark.contract
def test_gcs_query_end_to_end_local_parquet(monkeypatch, tmp_path, sample_index):
    """Tool + DuckDB su un parquet locale (resolver monkeypatchato)."""
    import duckdb

    import dcl_mcp.gcs.tools as gcs_tools

    parquet = tmp_path / "demo_clean.parquet"
    duckdb.execute(
        f"COPY (SELECT 1 AS anno, 'Roma' AS comune UNION ALL SELECT 2, 'Milano') "
        f"TO '{parquet}' (FORMAT PARQUET)"
    )

    fake_resolved = {
        "slug": "demo_ds",
        "layer": "clean",
        "gs_path": f"gs://dataciviclab-clean/demo/{parquet.name}",
        "read_paths": [str(parquet)],
    }
    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)
    monkeypatch.setattr(gcs_tools, "resolve", lambda *_a, **_k: fake_resolved)

    result = gcs_tools.gcs_query(
        slug="demo_ds", sql="SELECT anno, comune FROM _data ORDER BY anno", limit=10
    )

    assert result["ok"] is True
    assert result["columns"] == ["anno", "comune"]
    assert result["n_rows"] == 2
    assert result["rows"][0] == [1, "Roma"]
    assert result["truncated"] is False


@pytest.mark.regression
def test_gcs_query_blocks_local_file_read(monkeypatch, tmp_path, sample_index):
    """Exploit reale: la query leggeva un file locale e tornava ok=true."""
    import duckdb

    import dcl_mcp.gcs.tools as gcs_tools

    parquet = tmp_path / "demo_clean.parquet"
    duckdb.execute(f"COPY (SELECT 1 AS anno) TO '{parquet}' (FORMAT PARQUET)")
    secret = tmp_path / "segreto.txt"
    secret.write_text("non-deve-uscire", encoding="utf-8")

    fake_resolved = {
        "slug": "demo_ds",
        "layer": "clean",
        "gs_path": f"gs://dataciviclab-clean/demo/{parquet.name}",
        "read_paths": [str(parquet)],
    }
    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)
    monkeypatch.setattr(gcs_tools, "resolve", lambda *_a, **_k: fake_resolved)

    result = gcs_tools.gcs_query(
        slug="demo_ds",
        sql=f"SELECT content FROM read_text('{secret}') WHERE '_data' = '_data'",
    )
    assert result["ok"] is False
    assert "non permessa" in result["error"]
    assert "non-deve-uscire" not in str(result)


@pytest.mark.contract
def test_gcs_query_slug_error_before_sql_error(monkeypatch, sample_index):
    """Lo slug inesistente non è mascherato dall'errore di convenzione _data."""
    import dcl_mcp.gcs.tools as gcs_tools

    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)

    # slug fantasma + SQL senza _data → errore sullo slug (lookup prima)
    missing = gcs_tools.gcs_query(slug="nope", sql="SELECT 1")
    assert missing["ok"] is False
    assert "non trovato" in missing["error"]

    # slug valido + SQL senza _data → errore sulla convenzione
    bad_sql = gcs_tools.gcs_query(slug="ispra_ru_base", sql="SELECT 1")
    assert bad_sql["ok"] is False
    assert "_data" in bad_sql["error"]


@pytest.mark.contract
def test_gcs_query_limit_and_truncation(monkeypatch, tmp_path, sample_index):
    import duckdb

    import dcl_mcp.gcs.tools as gcs_tools

    parquet = tmp_path / "big.parquet"
    duckdb.execute(f"COPY (SELECT i AS n FROM range(20) t(i)) TO '{parquet}' (FORMAT PARQUET)")
    fake_resolved = {
        "slug": "demo_ds",
        "layer": "clean",
        "gs_path": "gs://dataciviclab-clean/demo/big.parquet",
        "read_paths": [str(parquet)],
    }
    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)
    monkeypatch.setattr(gcs_tools, "resolve", lambda *_a, **_k: fake_resolved)

    result = gcs_tools.gcs_query(slug="demo_ds", sql="SELECT n FROM _data", limit=5)
    assert result["ok"] is True
    assert result["n_rows"] == 5
    assert result["truncated"] is True

    capped = gcs_tools.gcs_query(slug="demo_ds", sql="SELECT n FROM _data", limit=9999)
    assert capped["limit"] == 500
    assert capped["limit_clamped"] == "9999 → 500 (max consentito)"


@pytest.mark.contract
def test_gcs_query_exact_limit_not_truncated(monkeypatch, tmp_path, sample_index):
    """Esattamente `limit` righe non è troncamento (audit: falso positivo)."""
    import duckdb

    import dcl_mcp.gcs.tools as gcs_tools

    parquet = tmp_path / "two.parquet"
    duckdb.execute(f"COPY (SELECT 1 AS n UNION ALL SELECT 2) TO '{parquet}' (FORMAT PARQUET)")
    fake_resolved = {
        "slug": "demo_ds",
        "layer": "clean",
        "gs_path": "gs://dataciviclab-clean/demo/two.parquet",
        "read_paths": [str(parquet)],
    }
    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)
    monkeypatch.setattr(gcs_tools, "resolve", lambda *_a, **_k: fake_resolved)

    result = gcs_tools.gcs_query(slug="demo_ds", sql="SELECT n FROM _data", limit=2)
    assert result["n_rows"] == 2
    assert result["truncated"] is False


class _FakeConn:
    closed = False

    def close(self) -> None:
        self.closed = True


@pytest.mark.contract
def test_persistent_connection_is_reused(monkeypatch):
    """Una sola connessione DuckDB per processo: la listing del glob è pagata
    una volta (~2 s), non a ogni query."""
    sentinel = _FakeConn()
    monkeypatch.setattr(gcs_tools, "_CONN", sentinel)
    assert gcs_tools._persistent_conn() is sentinel


@pytest.mark.policy
def test_reset_connection_closes_and_forgets(monkeypatch):
    fake = _FakeConn()
    monkeypatch.setattr(gcs_tools, "_CONN", fake)
    gcs_tools.reset_connection()
    assert fake.closed is True
    assert gcs_tools._CONN is None


@pytest.mark.contract
def test_persistent_connection_uses_lc_open_connection(monkeypatch):
    """La connessione persistente delega a open_connection con config GCS pubblica."""
    sentinel = object()
    calls: dict[str, object] = {}

    def fake_open_connection(
        database: str = ":memory:",
        extensions: list[str] | None = None,
        config: dict[str, object] | None = None,
        client: str | None = None,
    ) -> object:
        calls.update(database=database, extensions=extensions, config=config, client=client)
        return sentinel

    monkeypatch.setattr(gcs_tools, "open_connection", fake_open_connection)
    monkeypatch.setattr(gcs_tools, "_CONN", None)
    assert gcs_tools._persistent_conn() is sentinel
    assert calls["database"] == ":memory:"
    assert calls["extensions"] == ["httpfs"]
    assert calls["client"] is None
    config = calls["config"]
    assert isinstance(config, dict)
    assert config["s3_endpoint"] == "storage.googleapis.com"
    assert config["s3_use_ssl"] == "true"


# ── hint layer mart + fingerprint SQL ─────────────────────────────────────────


@pytest.mark.pure_unit
def test_resolve_clean_slug_mart_suggerisce_layer(sample_index):
    """Uno slug dataset__table passato come clean deve dire di usare layer=mart."""
    with pytest.raises(GcsResolveError, match="layer='mart'"):
        resolve_clean(sample_index, "anac_bandi_gara__mart_annuale")


@pytest.mark.pure_unit
def test_sql_fingerprint_star_e_filtro():
    star = gcs_tools._sql_fingerprint("SELECT * FROM _data LIMIT 1")
    assert star["star"] is True and star["filtered"] is False
    agg = gcs_tools._sql_fingerprint(
        "select anno, count(*) from _data where anno = 2025 group by 1"
    )
    assert agg["star"] is False and agg["filtered"] is True
    assert len(agg["sql_hash"]) == 8 and agg["sql_len"] > 0


@pytest.mark.contract
def test_gcs_query_telemetria_registra_fingerprint_sql(monkeypatch, tmp_path, sample_index):
    import json

    import duckdb

    parquet = tmp_path / "demo_clean.parquet"
    duckdb.execute(
        f"COPY (SELECT 1 AS anno, 'Roma' AS comune UNION ALL SELECT 2, 'Milano') "
        f"TO '{parquet}' (FORMAT PARQUET)"
    )
    fake_resolved = {
        "slug": "demo_tel",
        "layer": "clean",
        "gs_path": f"gs://dataciviclab-clean/demo/{parquet.name}",
        "read_paths": [str(parquet)],
    }
    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)
    monkeypatch.setattr(gcs_tools, "resolve", lambda *_a, **_k: fake_resolved)
    monkeypatch.setattr(gcs_tools.cache, "local_paths", lambda *_a, **_k: None)
    target = tmp_path / "calls.jsonl"
    monkeypatch.setenv("DCL_MCP_SEARCH_LOG", str(target))

    result = gcs_tools.gcs_query(slug="demo_tel", sql="SELECT * FROM _data WHERE anno = 1")
    assert result["ok"] is True
    line = json.loads(target.read_text(encoding="utf-8").splitlines()[-1])
    assert line["tool"] == "gcs_query"
    assert line["star"] is True and line["filtered"] is True
    assert line["sql_len"] > 0 and len(line["sql_hash"]) == 8


@pytest.mark.pure_unit
def test_marts_for_dataset_da_topic_index(sample_index):
    from dcl_mcp.context.search import marts_for_dataset

    assert marts_for_dataset(sample_index, "ispra_ru_base") == ["ispra_ru_base__mart_comuni"]
    assert marts_for_dataset(sample_index, "nope") == []


@pytest.mark.contract
def test_gcs_query_clean_suggerisce_mart_e_limite_schema(monkeypatch, tmp_path, sample_index):
    """Su clean con mart disponibili: elenco mart + hint; su SELECT * anche LIMIT 0."""
    import duckdb

    parquet = tmp_path / "x.parquet"
    duckdb.execute(
        f"COPY (SELECT 1 AS anno, 'Roma' AS comune) TO '{parquet}' (FORMAT PARQUET)"
    )
    fake_resolved = {
        "slug": "ispra_ru_base",
        "layer": "clean",
        "gs_path": f"gs://dataciviclab-clean/demo/{parquet.name}",
        "read_paths": [str(parquet)],
    }
    monkeypatch.setattr(gcs_tools, "load_topic_index", lambda: sample_index)
    monkeypatch.setattr(gcs_tools, "resolve", lambda *_a, **_k: fake_resolved)
    monkeypatch.setattr(gcs_tools.cache, "local_paths", lambda *_a, **_k: None)

    r = gcs_tools.gcs_query(slug="ispra_ru_base", sql="SELECT * FROM _data LIMIT 1", layer="clean")
    assert r["ok"] is True
    assert r["marts"] == ["ispra_ru_base__mart_comuni"]
    assert "layer='mart'" in r["hint"]
    assert "LIMIT 0" in r["hint"]

    r2 = gcs_tools.gcs_query(slug="ispra_ru_base", sql="SELECT anno FROM _data", layer="clean")
    assert r2["ok"] is True
    assert "marts" in r2 and "layer='mart'" in r2["hint"]
    assert "SELECT * legge" not in r2["hint"]
