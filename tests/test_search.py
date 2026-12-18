"""Query sul topic_index: search_index, lab_map_summary, explore_ref."""

from __future__ import annotations

import pytest

from dcl_mcp.context.search import (
    _field_words,
    _tokenize_query,
    _word_forms,
    explore_ref,
    lab_map_summary,
    search_index,
)

pytestmark = pytest.mark.pure_unit


# ── tokenize / word helpers ───────────────────────────────────────────────────


def test_tokenize_query_drops_stopwords_and_accents():
    assert _tokenize_query("bandi di gara") == ["bandi", "gara"]
    assert _tokenize_query("appalti pubblici ANAC") == ["appalti", "pubblici", "anac"]
    assert _tokenize_query("spesa più recente") == ["spesa", "recente"]
    assert _tokenize_query("di delle dei") == []


def test_field_words_split_snake_case():
    assert _field_words("anac_bandi_gara") == ["anac", "bandi", "gara"]


def test_word_forms_match_plural_gender():
    assert _word_forms("gara") & _word_forms("gare")
    assert _word_forms("pubblico") & _word_forms("pubblici")
    assert _word_forms("appalto") & _word_forms("appalti")


# ── search_index ──────────────────────────────────────────────────────────────


def test_search_exact_slug(sample_index):
    results = search_index(sample_index, "ispra_ru_base")
    assert results
    assert results[0]["type"] == "dataset"
    assert results[0]["slug"] == "ispra_ru_base"
    assert results[0]["parent_repo"] == "rifiuti-urbani"
    assert results[0]["parent_domain"] == "territorio-ambiente"


def test_search_type_filter_repo(sample_index):
    results = search_index(sample_index, "toolkit", entity_type="repo")
    assert results
    assert results[0]["type"] == "repo"
    assert results[0]["role"] == "infra"


def test_search_domain_filter(sample_index):
    results = search_index(sample_index, "rifiuti", domain="territorio-ambiente")
    assert any(r["slug"] == "ispra_ru_base" for r in results)
    results2 = search_index(sample_index, "entrate", domain="territorio-ambiente")
    assert results2 == []


def test_search_source_and_analysis(sample_index):
    src = search_index(sample_index, "ispra", entity_type="source")
    assert src and src[0]["type"] == "source" and src[0]["n_datasets"] == 1
    ana = search_index(sample_index, "rifiuti", entity_type="analysis")
    assert ana and ana[0]["type"] == "analysis"


def test_search_natural_query_cross_field(sample_index):
    """Regression: 'appalti pubblici anac' trova anac_bandi_gara (token sparsi)."""
    results = search_index(sample_index, "appalti pubblici anac", entity_type="dataset")
    assert results
    assert results[0]["slug"] == "anac_bandi_gara"


def test_search_stopword_query_finds_snake_case_slug(sample_index):
    results = search_index(sample_index, "bandi di gara", entity_type="dataset")
    assert "anac_bandi_gara" in [r["slug"] for r in results]


def test_search_morphology_plural(sample_index):
    results = search_index(sample_index, "bandi gare anac", entity_type="dataset")
    assert results and results[0]["slug"] == "anac_bandi_gara"


def test_search_column_name_and_semantic_type(sample_index):
    assert search_index(sample_index, "importo aggiudicazione")[0]["slug"] == "anac_bandi_gara"
    assert search_index(sample_index, "cig")[0]["slug"] == "anac_bandi_gara"


def test_search_single_stopword_returns_nothing(sample_index):
    assert search_index(sample_index, "e", entity_type="dataset") == []
    assert search_index(sample_index, "di dei delle", entity_type="dataset") == []


def test_search_natural_question(sample_index):
    assert _tokenize_query("quanti bandi di gara ha anac") == ["bandi", "gara", "anac"]
    results = search_index(sample_index, "quanti bandi di gara ha anac", entity_type="dataset")
    assert results and results[0]["slug"] == "anac_bandi_gara"


def test_search_respects_limit(sample_index):
    unlimited = search_index(sample_index, "rifiuti", limit=10)
    limited = search_index(sample_index, "rifiuti", limit=1)
    assert len(unlimited) > 1
    assert len(limited) == 1


# ── lab_map_summary ───────────────────────────────────────────────────────────


def test_lab_map_summary_tree(sample_index):
    summary = lab_map_summary(sample_index)
    assert summary["ok"] is True
    assert summary["totals"]["datasets"] == 3
    assert summary["totals"]["with_gcs"] == 2
    assert {d["slug"] for d in summary["domains"]} == {"territorio-ambiente", "finanza-pubblica"}
    assert any(r["repo"] == "toolkit" for r in summary["repos"])
    assert summary["sources"]["ispra"] == 1


def test_lab_map_summary_domain_filter(sample_index):
    summary = lab_map_summary(sample_index, domain="finanza-pubblica")
    assert len(summary["domains"]) == 1
    assert summary["domains"][0]["slug"] == "finanza-pubblica"
    assert all(r["domain"] == "finanza-pubblica" for r in summary["repos"])
    # I totali seguono il filtro: prima restavano globali (3 dataset su 1 dominio).
    assert summary["totals"]["datasets"] == 1
    assert summary["totals"]["with_gcs"] == 0
    assert summary["totals"]["analyses"] == 0


# ── explore_ref ───────────────────────────────────────────────────────────────


def test_explore_clean_rows_note_v1_fallback(sample_index):
    """Entry senza `partitions` (v7/v1): resta il disclaimer sullo snapshot."""
    import copy

    index = copy.deepcopy(sample_index)
    for entries in index["datasets"].values():
        for ds in entries:
            ds.pop("partitions", None)
    card = explore_ref(index, "ispra_ru_base")
    assert card["clean_rows_scope"] == "single_file"
    assert "serie completa" in card["clean_rows_note"]


def test_explore_dataset_repo_domain(sample_index):
    ds = explore_ref(sample_index, "ispra_ru_base")
    assert ds["found"] is True
    assert ds["type"] == "dataset"
    assert ds["registry_source"] == "rifiuti-urbani"
    assert ds["analyses"] == ["rifiuti-urbani"]
    assert ds["repo"]["role"] == "dati"
    # Enrichment explore → gcs_query
    assert ds["description"] == "Rifiuti urbani per comune"
    assert ds["year_min"] == 2010 and ds["year_max"] == 2024
    assert ds["clean_rows"] == 123456
    # v8: clean_rows = somma delle partizioni dichiarate
    assert ds["clean_rows_scope"] == "sum_of_partitions"
    assert "partizioni" in ds["clean_rows_note"]
    # Un solo hint (clean): la lista dei mart resta dato, l'hint per il
    # mart lo dà explore(<mart_slug>) col layer giusto.
    assert ds["marts"] == ["ispra_ru_base__mart_comuni"]
    assert "marts_hint" not in ds
    assert ds["gcs_path"].startswith("gs://dataciviclab-clean/")
    assert 'slug="ispra_ru_base"' in ds["query_hint"]
    assert "SELECT count(*)" in ds["query_hint"]

    repo = explore_ref(sample_index, "rifiuti-urbani")
    assert repo["found"] is True and repo["type"] == "repo"
    assert repo["datasets"] == ["ispra_ru_base"]
    assert repo["n_with_gcs"] == 1

    dom = explore_ref(sample_index, "territorio-ambiente")
    assert dom["found"] is True and dom["type"] == "domain"
    assert "ispra_ru_base" in dom["datasets"]


def test_explore_typed_refs_disambiguate_collision(sample_index):
    """Prefisso analysis: risolve la collisione slug analysis/repo."""
    untyped = explore_ref(sample_index, "rifiuti-urbani")
    assert untyped["type"] == "repo"  # senza prefisso il repo vince

    typed = explore_ref(sample_index, "analysis:rifiuti-urbani")
    assert typed["found"] is True
    assert typed["type"] == "analysis"
    assert typed["datasets"] == ["ispra_ru_base"]

    forced_repo = explore_ref(sample_index, "repo:rifiuti-urbani")
    assert forced_repo["type"] == "repo"

    missing_analysis = explore_ref(sample_index, "analysis:inexistent")
    assert missing_analysis["found"] is False


def test_explore_not_found_suggests_similar(sample_index):
    card = explore_ref(sample_index, "rifiut")
    assert card["found"] is False
    assert card["suggestions"]
    slugs = [s["slug"] for s in card["suggestions"]]
    assert "ispra_ru_base" in slugs


def test_explore_not_found_no_match_has_hint(sample_index):
    card = explore_ref(sample_index, "dataset_fantasma_123")
    assert card["found"] is False
    assert "suggestions" not in card
    assert "find(query=" in card["hint"]


def test_unknown_query_tokens_ignores_numbers_and_includes_mart_metadata(sample_index):
    import copy

    from dcl_mcp.context.search import unknown_query_tokens

    index = copy.deepcopy(sample_index)
    index["marts"]["ispra_ru_base__mart_comuni"].update(
        {
            "table": "mart_granulare",
            "primary_key": ["codiceraro"],
            "description": "descr raraparola",
        }
    )
    assert unknown_query_tokens(index, "rifiuti 1999") == []
    assert unknown_query_tokens(index, "granulare codiceraro raraparola") == []


def test_explore_resolves_mart_slug(sample_index):
    """Slug mart (dataset__table) collegati al dataset padre (audit giro 4)."""
    known = explore_ref(sample_index, "ispra_ru_base__mart_comuni")
    assert known["found"] is True
    assert known["type"] == "mart"
    assert known["dataset"] == "ispra_ru_base"
    assert known["table"] == "mart_comuni"
    assert known["layout"] == "year"
    assert known["primary_key"] == ["anno", "codice_istat"]
    assert "marts_query_hint" not in known
    assert "note" not in known

    unknown = explore_ref(sample_index, "ispra_ru_base__mart_fantasma")
    assert unknown["found"] is True
    assert unknown["type"] == "mart"
    assert "primary_key" not in unknown
    assert "non è nei mart noti" in unknown["note"]


def test_explore_mart_table_falls_back_to_slug_suffix(sample_index):
    """Artifact v8 senza `table`: lo stesso fallback di find (suffisso dopo `__`)."""
    import copy

    index = copy.deepcopy(sample_index)
    index["marts"]["ispra_ru_base__mart_comuni"].pop("table", None)
    card = explore_ref(index, "ispra_ru_base__mart_comuni")
    assert card["found"] is True
    assert card["type"] == "mart"
    assert card["table"] == "mart_comuni"
    assert card["primary_key"] == ["anno", "codice_istat"]

    # Se l'artifact lo dichiara, il valore del produttore vince sul fallback.
    index["marts"]["ispra_ru_base__mart_comuni"]["table"] = "tabella_custom"
    card = explore_ref(index, "ispra_ru_base__mart_comuni")
    assert card["table"] == "tabella_custom"


def test_search_analysis_domain_filter_and_parent(sample_index):
    """Il filtro domain= deve valere anche per le analysis (audit giro 3)."""
    # analysis "rifiuti-urbani" collegata a ispra_ru_base → territorio-ambiente
    in_domain = search_index(
        sample_index, "rifiuti", entity_type="analysis", domain="territorio-ambiente"
    )
    assert any(a["slug"] == "rifiuti-urbani" for a in in_domain)
    assert in_domain[0]["parent_domain"] == "territorio-ambiente"

    out_domain = search_index(
        sample_index, "rifiuti", entity_type="analysis", domain="finanza-pubblica"
    )
    assert out_domain == []


def test_explore_dataset_card_includes_compact_columns(sample_index):
    card = explore_ref(sample_index, "anac_bandi_gara")
    assert card["found"] is True
    assert [c["name"] for c in card["columns"]] == ["cig", "importo"]
    # colonna compatta, ma con la semantica quando esiste: è ciò che dice
    # all'agente a cosa serve la colonna senza doverla interrogare.
    assert card["columns"][0]["semantic_type"] == "cig_code"
    assert "semantic_type" not in card["columns"][1]
    assert "*" in card["gcs_path"]


def test_explore_analysis_and_source(sample_index):
    ana = explore_ref(sample_index, "rifiuti-urbani")
    # repo wins over analysis with the same slug — repo è il tipo primario
    assert ana["type"] == "repo"

    src = explore_ref(sample_index, "ispra")
    assert src["found"] is True and src["type"] == "source"
    assert src["datasets"] == ["ispra_ru_base"]


def test_explore_source_dedupes_slugs(sample_index):
    sample_index["datasets"]["ispra"].append(dict(sample_index["datasets"]["ispra"][0]))
    src = explore_ref(sample_index, "ispra")
    assert src["datasets"] == ["ispra_ru_base"]
    assert src["n_datasets"] == 1


def test_explore_source_includes_acb_metadata(sample_index):
    src = explore_ref(sample_index, "anac")
    assert src["type"] == "source"
    assert src["name"] == "ANAC — Open Data"
    assert src["license_status"] == "mixed"
    assert src["portal_url"].startswith("https://dati.anticorruzione.it")
    assert src["freshness_hours"] == 17.0


def test_search_mart_entity_and_generic_query(sample_index):
    # type=mart esplicito trova per slug/table
    marts = search_index(sample_index, "mart_comuni", entity_type="mart")
    assert marts and marts[0]["type"] == "mart"
    assert marts[0]["slug"] == "ispra_ru_base__mart_comuni"
    assert marts[0]["dataset"] == "ispra_ru_base"
    assert marts[0]["primary_key"] == ["anno", "codice_istat"]
    # primary_key non entra (ancora) nello scoring: una colonna del grano non
    # rende il mart un match testuale
    assert search_index(sample_index, "codice_istat", entity_type="mart") == []
    # una query generica non inonda con i mart (solo dataset/repo/analysis)
    generic = search_index(sample_index, "rifiuti")
    assert all(r["type"] != "mart" for r in generic)
    # un riferimento mart esplicito lo porta anche nel default
    explicit = search_index(sample_index, "ispra_ru_base__mart_comuni")
    assert explicit and explicit[0]["type"] == "mart"


def test_agent_natural_query_sfitto_finds_dataset(sample_index):
    """Query reale da agente: i token in più non devono azzerare il match."""
    import copy

    index = copy.deepcopy(sample_index)
    index["datasets"]["istat"] = [
        {
            "slug": "istat_abitazioni_censimento",
            "name": "Istat Abitazioni Censimento",
            "source_id": "istat_sdmx",
            "registry_source": "dataset-incubator",
            "category": "welfare-lavoro",
            "tags": ["welfare-lavoro", "istat", "housing", "censimento", "sfitto", "abitazioni"],
            "mart_refs": [
                "istat_abitazioni_censimento__mart_comuni_sfitto",
                "istat_abitazioni_censimento__mart_italia_serie",
            ],
            "location": {"path": "gs://dataciviclab-clean/istat/2026/f.parquet"},
        }
    ]
    index["by_slug"]["istat_abitazioni_censimento"] = {
        "name": "Istat Abitazioni Censimento",
        "source_id": "istat_sdmx",
        "registry_source": "dataset-incubator",
        "domain": "welfare-lavoro",
        "category": "welfare-lavoro",
    }
    index["marts"]["istat_abitazioni_censimento__mart_comuni_sfitto"] = {
        "dataset": "istat_abitazioni_censimento",
        "layout": "year",
        "location": {"path": "gs://dataciviclab-mart/istat/mart_comuni_sfitto.parquet"},
    }
    # Catalogo abbastanza grande perché l'IDF non azzeri i match rari
    index["datasets"]["vuoti"] = [
        {
            "slug": f"vuoto_{i}",
            "name": f"Dataset vuoto {i}",
            "source_id": "vuoti",
            "registry_source": "vuoti",
            "description": "Nessun dato",
        }
        for i in range(30)
    ]

    for query in (
        "tasso di sfitto abitativo nei comuni",
        "tasso sfitto",
        "sfitto comuni",
    ):
        results = search_index(index, query, entity_type="dataset")
        assert results, f"zero risultati per {query!r}"
        assert results[0]["slug"] == "istat_abitazioni_censimento"
        entry = index["datasets"]["istat"][0]
        from dcl_mcp.context.search import dataset_matched_fields

        assert "mart" in dataset_matched_fields(entry, query)


def test_agent_spending_query_alias(sample_index):
    """'speso/spendono' devono incontrare spese/uscite (alias documentato)."""
    from dcl_mcp.context.search import _query_forms, _word_forms

    assert _query_forms("speso") & _word_forms("uscite")
    assert _query_forms("spendono") & _word_forms("spese")


def test_search_mart_domain_filter(sample_index):
    assert search_index(
        sample_index, "mart_comuni", entity_type="mart", domain="territorio-ambiente"
    )
    assert (
        search_index(sample_index, "mart_comuni", entity_type="mart", domain="finanza-pubblica")
        == []
    )


def test_mart_generic_query_does_not_rank_all_marts_equal(sample_index):
    """Regressione review: il token generico 'mart' non deve inondare/dominare."""
    import copy

    index = copy.deepcopy(sample_index)
    index["datasets"]["mit"] = [
        {
            "slug": "mit_incidentalita_mensile",
            "name": "Incidentalita Mensile",
            "source_id": "mit",
            "registry_source": "appalti-pubblici",
            "category": "trasporti",
            "description": "Incidenti stradali mensili",
            "mart_refs": ["mit_incidentalita_mensile__mart_mensile"],
            "location": {"path": "gs://dataciviclab-clean/mit/2024/f.parquet"},
        }
    ]
    index["by_slug"]["mit_incidentalita_mensile"] = {
        "name": "Incidentalita Mensile",
        "source_id": "mit",
        "registry_source": "appalti-pubblici",
        "domain": None,
        "category": "trasporti",
    }
    for i in range(5):
        index["marts"][f"altro_{i}__mart_prova"] = {
            "dataset": f"altro_{i}",
            "layout": "flat",
            "location": {"path": f"gs://dataciviclab-mart/altro_{i}/mart_prova.parquet"},
        }
    index["marts"]["mit_incidentalita_mensile__mart_mensile"] = {
        "dataset": "mit_incidentalita_mensile",
        "layout": "year",
        "location": {"path": "gs://dataciviclab-mart/mit/mart_mensile.parquet"},
    }
    # Catalogo abbastanza grande perché l'IDF non azzeri il dataset pertinente
    index["datasets"]["vuoti"] = [
        {
            "slug": f"vuoto_{i}",
            "name": f"Dataset vuoto {i}",
            "source_id": "vuoti",
            "registry_source": "vuoti",
            "description": "Nessun dato",
        }
        for i in range(30)
    ]

    results = search_index(index, "mart mensile", limit=10)

    assert results[0]["type"] == "mart"
    assert results[0]["slug"] == "mit_incidentalita_mensile__mart_mensile"
    # i dataset pertinenti restano nella prima pagina
    assert "mit_incidentalita_mensile" in [r["slug"] for r in results if r["type"] == "dataset"]
    # gli altri mart non hanno tutti lo stesso punteggio massimo
    other_scores = {
        r["score"] for r in results if r["type"] == "mart" and r["slug"] != results[0]["slug"]
    }
    assert not other_scores or max(other_scores) < results[0]["score"]


def test_mart_only_generic_tokens_do_not_inflate(sample_index):
    """Query formate solo da 'mart' / '__mart': nessuna inondazione di mart."""
    assert search_index(sample_index, "mart", entity_type="mart") == []
    assert search_index(sample_index, "__mart", entity_type="mart") == []
    assert all(r["type"] != "mart" for r in search_index(sample_index, "__mart"))


def test_mart_gcs_available_uses_only_mart_location(sample_index):
    """Un mart senza location non eredita la disponibilità dal dataset padre."""
    import copy

    index = copy.deepcopy(sample_index)
    index["marts"]["ispra_ru_base__mart_comuni"].pop("location")
    result = search_index(index, "mart_comuni", entity_type="mart")[0]
    assert result["gcs_available"] is False


def test_explore_mart_typed_prefix(sample_index):
    card = explore_ref(sample_index, "mart:ispra_ru_base__mart_comuni")
    assert card["found"] is True
    assert card["type"] == "mart"
    assert card["slug"] == "ispra_ru_base__mart_comuni"


def test_mart_exact_slug_wins_over_parent_and_siblings(sample_index):
    """Lo slug esatto di un mart è il primo risultato (generico e type=mart)."""
    slug = "ispra_ru_base__mart_comuni"
    generic = search_index(sample_index, slug)
    assert generic[0]["type"] == "mart" and generic[0]["slug"] == slug
    assert generic[0]["score"] == 1000
    # il dataset padre resta presente, non viene cancellato
    assert any(r["type"] == "dataset" and r["slug"] == "ispra_ru_base" for r in generic)

    typed = search_index(sample_index, slug, entity_type="mart")
    assert typed[0]["slug"] == slug
    # con type=dataset il mart non deve comparire
    only_ds = search_index(sample_index, slug, entity_type="dataset")
    assert all(r["type"] == "dataset" for r in only_ds)


def test_mart_exact_slug_with_ambiguous_siblings(sample_index):
    import copy

    index = copy.deepcopy(sample_index)
    index["datasets"]["iter"] = [
        {
            "slug": "iter_costituzionale",
            "name": "Iter Costituzionale",
            "source_id": "iter",
            "registry_source": "open-politica",
            "location": {"path": "gs://dataciviclab-clean/iter/f.parquet"},
        }
    ]
    index["by_slug"]["iter_costituzionale"] = {
        "name": "Iter Costituzionale",
        "source_id": "iter",
        "registry_source": "open-politica",
        "domain": "politica",
        "category": "politica",
    }
    for table in ("mart_iter_ddl", "mart_ddl_per_stato"):
        index["marts"][f"iter_costituzionale__{table}"] = {
            "dataset": "iter_costituzionale",
            "layout": "year",
            "location": {"path": f"gs://dataciviclab-mart/iter/{table}.parquet"},
        }
    target = "iter_costituzionale__mart_iter_ddl"
    typed = search_index(index, target, entity_type="mart")
    assert typed[0]["slug"] == target
    generic = search_index(index, target)
    assert generic[0]["slug"] == target and generic[0]["type"] == "mart"


def test_mart_exact_slug_respects_domain_filter(sample_index):
    slug = "ispra_ru_base__mart_comuni"
    # il padre è in territorio-ambiente: con un altro dominio non deve uscire
    other = search_index(sample_index, slug, domain="finanza-pubblica")
    assert all(r["slug"] != slug for r in other)
    ok = search_index(sample_index, slug, domain="territorio-ambiente")
    assert ok and ok[0]["slug"] == slug


def test_dataset_exact_slug_stays_first_with_marts(sample_index):
    results = search_index(sample_index, "ispra_ru_base")
    assert results[0]["type"] == "dataset"
    assert results[0]["slug"] == "ispra_ru_base"


def test_dataset_listing_and_card_expose_published_years(sample_index):
    from dcl_mcp.context.search import dataset_listing

    rows = {r["slug"]: r for r in dataset_listing(sample_index)}
    assert rows["ispra_ru_base"]["latest_partition"] == 2024
    assert "published_years" not in rows["ispra_ru_base"]  # payload compatto
    assert rows["bdap_entrate_stato"]["latest_partition"] is None

    card = explore_ref(sample_index, "ispra_ru_base")
    assert card["published_years"] == [2023, 2024]


def test_explore_not_found(sample_index):
    assert explore_ref(sample_index, "nope")["found"] is False


@pytest.mark.pure_unit
def test_tokenize_skips_articulated_prepositions():
    """`della`/`nella`/`sulla` sono parole vuote: non devono azzerare la query."""
    from dcl_mcp.context.search import _tokenize_query

    assert _tokenize_query("personale della scuola") == ["personale", "scuola"]
    assert _tokenize_query("spese nella regione") == ["spese", "regione"]
    assert _tokenize_query("dati sulla spesa") == ["dati", "spesa"]
