"""Tool MCP GCS — SELECT read-only sui parquet pubblici del Lab.

Differenza rispetto a ``toolkit_query`` (MCP del repo toolkit): qui non
c'è workspace locale — solo i dataset/mart pubblicati sui bucket
``dataciviclab-clean`` e ``dataciviclab-mart``, risolti dal catalogo
remoto (topic_index + registry). Orientato al contributor che partecipa
senza clonare il multi-repo.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from typing import Any

from dcl_mcp import telemetry
from dcl_mcp.app import mcp
from dcl_mcp.context.fetch import load_topic_index
from dcl_mcp.context.search import marts_for_dataset
from dcl_mcp.gcs import cache
from dcl_mcp.gcs.resolver import GcsResolveError, resolve, validate_sql
from dcl_mcp.guards import guard_ok
from dcl_mcp.provenance import catalog_meta, signal_index, snapshot_year

_MAX_LIMIT = 500
_DEFAULT_LIMIT = 100

_SQL_STAR = re.compile(r"(?is)^\s*select\s+(?:distinct\s+)?\*")
_SQL_WHERE = re.compile(r"(?is)\bwhere\b")


def _sql_fingerprint(sql: str) -> dict[str, Any]:
    """Metadati leggeri della SQL per la telemetria (mai il testo).

    ``star``/``filtered`` dicono se la query legge tutte le colonne o ha un
    filtro: servono a leggere il consumo (le ``SELECT * … LIMIT n`` di
    esplorazione sono le più care).
    """
    norm = " ".join(str(sql).split())
    return {
        "sql_len": len(norm),
        "sql_hash": hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8],
        "star": bool(_SQL_STAR.match(norm)),
        "filtered": bool(_SQL_WHERE.search(norm)),
    }

# Connessione DuckDB riusata tra le chiamate. La prima query su un glob
# multi-file paga la listing del bucket (~2 s); le successive nella stessa
# connessione costano ~250 ms. Con una connessione per chiamata quel lavoro
# andava perso ogni volta: un agente che interroga lo stesso dataset 27 volte
# ripagava 27 listing.
_CONN_LOCK = threading.Lock()
_CONN: Any = None


def _apply_env(con: Any) -> None:
    """Applica i SET da env di lab-connectors (DUCKDB_THREADS, …).

    `_persistent_conn` ricostruisce `safe_connect` a mano: senza questo, le
    variabili che il Lab usa per ridurre il picco di memoria non avrebbero
    effetto proprio sul processo che tiene viva una connessione da 2 GB.
    """
    from lab_connectors.duckdb.core import _apply_env_settings

    _apply_env_settings(con)


def _persistent_conn() -> Any:
    """Connessione DuckDB condivisa, creata alla prima query.

    Riusa la config GCS di lab-connectors (`GCS_S3_CONFIG`); il bootstrap
    (INSTALL/LOAD httpfs) è qui perché `gcs_connect` è un context manager
    pensato per una query sola. Quando lab-connectors esporrà una factory,
    questa funzione diventa un wrapper.
    """
    global _CONN
    if _CONN is None:
        import duckdb
        from lab_connectors.duckdb.core import GCS_S3_CONFIG, client_name

        con = duckdb.connect(
            ":memory:",
            config={
                "memory_limit": os.environ.get("DUCKDB_MEMORY_LIMIT", "2GB"),
                # Identità nei usage log GCS: `custom_user_agent` si può
                # impostare solo qui, non con SET dopo l'apertura.
                "custom_user_agent": client_name(),
            },
        )
        con.execute("PRAGMA disable_progress_bar")
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
        for key, value in GCS_S3_CONFIG.items():
            con.execute(f"SET {key} = '{value}'")
        _apply_env(con)
        _CONN = con
    return _CONN


def reset_connection() -> None:
    """Chiude e dimentica la connessione (usato dai test e dopo errori I/O)."""
    global _CONN
    if _CONN is not None:
        try:
            _CONN.close()
        except Exception:
            pass
        _CONN = None


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _run_query(read_paths: list[str], sql: str, limit: int) -> tuple[list[str], list[list[Any]]]:
    """Esegue la SELECT dell'utente su una view `_data` del parquet. Restituisce (columns, rows).

    La query arriva già validata da ``validate_sql`` (unica sorgente `_data`):
    qui resta solo il binding su DuckDB.
    """
    path_list = ", ".join(f"'{p}'" for p in read_paths)
    create_view = f"CREATE OR REPLACE TEMP VIEW _data AS SELECT * FROM read_parquet([{path_list}])"
    final = f"SELECT * FROM ({sql}) AS _inner LIMIT {limit}"

    with _CONN_LOCK:
        con = _persistent_conn()
        try:
            con.execute(create_view)
            cur = con.execute(final)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchall()
        except Exception as exc:
            # Solo errori di rete/IO invalidano la connessione: un binder error
            # (colonna sbagliata) non deve far perdere la cache calda. Il test
            # è sul tipo, non sul testo del messaggio.
            import duckdb

            if isinstance(
                exc,
                (duckdb.IOException, duckdb.HTTPException, duckdb.ConnectionException),
            ):
                reset_connection()
            raise
    return columns, [[_json_safe(v) for v in row] for row in rows]


@mcp.tool(
    description=(
        "SELECT read-only su un dataset clean o mart pubblicato sui bucket "
        "publici del Lab (dataciviclab-clean / dataciviclab-mart). "
        "slug= del dataset (layer=clean, default) o mart dataset__table "
        "(layer=mart). I mart sono più piccoli e veloci del clean: se il "
        "dataset ne ha (campo `marts` in explore() o nella risposta), "
        "preferiscili quando bastano. La query deve referenziare la tabella `_data` "
        "(es. SELECT anno, count(*) FROM _data GROUP BY anno); sono ammesse "
        "anche CTE (WITH … SELECT). "
        "Una sola istruzione, limit= max righe in output (default 100, max 500). "
        "La risposta riporta snapshot_year (anno del file letto), as_of "
        "(quando è stato costruito il catalogo) e l'aggiornamento della "
        "pipeline (last_run, run_year): servono a datare un numero. "
        "Scopri gli slug con find()/explore() — explore restituisce anche "
        "columns, gcs_path, published_years e i metadati della fonte. "
        "Per vedere le colonne senza leggere dati: explore(slug) oppure "
        "`SELECT * FROM _data LIMIT 0`. Serve "
        "solo per i dati pubblicati (clean/mart): per raw/contratti/pipeline "
        "usa la CLI `toolkit` sul repo locale."
    ),
    structured_output=True,
)
def gcs_query(slug: str, sql: str, layer: str = "clean", limit: int = 100) -> dict[str, Any]:
    """Esegue una SELECT read-only su parquet GCS pubblici."""

    def _exec() -> dict[str, Any]:
        started = time.perf_counter()
        sql_fp = _sql_fingerprint(sql)
        try:
            requested = int(limit) if limit else _DEFAULT_LIMIT
            safe_limit = max(1, min(requested, _MAX_LIMIT))
            # Ordine: lookup slug PRIMA della validazione SQL — altrimenti un
            # errore di convenzione (_data) maschera uno slug inesistente
            # (friction audit giro 2).
            topic = load_topic_index()
            resolved = resolve(topic, slug, layer=layer)
            query = validate_sql(sql)
            # Cache su disco dopo N usi dello stesso slug (vedi gcs/cache.py):
            # se disponibile si legge da locale, altrimenti dai path remoti.
            read_paths = cache.local_paths(resolved["slug"], resolved["read_paths"]) or resolved[
                "read_paths"
            ]
            # Leggi una riga in più del limite richiesto: serve a distinguere
            # "esattamente `limit` righe" (non troncato) da "ce n'erano altre".
            try:
                columns, rows = _run_query(read_paths, query, safe_limit + 1)
            except GcsResolveError:
                raise
            except Exception as exc:
                # Errore di binding/execution DuckDB: dillo come errore della
                # query, non come guasto del tool. LIMIT 0 restituisce solo lo
                # schema (nessun byte di dati): molto meglio di LIMIT 1.
                raise GcsResolveError(
                    f"Query fallita: {exc}. Controlla le colonne con "
                    "SELECT * FROM _data LIMIT 0 (solo schema) o explore(slug)."
                ) from exc
            truncated = len(rows) > safe_limit
            rows = rows[:safe_limit]
            payload: dict[str, Any] = {
                "slug": resolved["slug"],
                "layer": resolved["layer"],
                # Stesso nome della card `explore` (era `gs_path` qui e
                # `gcs_path` là: due nomi per lo stesso dato).
                "gcs_path": resolved["gs_path"],
                # Provenienza: catalogo (as_of) e snapshot del file letto.
                "snapshot_year": snapshot_year(resolved["gs_path"]),
                **catalog_meta(topic),
                "columns": columns,
                "n_rows": len(rows),
                "limit": safe_limit,
                "truncated": truncated,
                "rows": rows,
                "ok": True,
            }
            if requested > _MAX_LIMIT:
                payload["limit_clamped"] = f"{requested} → {_MAX_LIMIT} (max consentito)"
            hints: list[str] = []
            if resolved["layer"] == "clean":
                marts = marts_for_dataset(topic, resolved.get("dataset") or resolved["slug"])
                if marts:
                    payload["marts"] = marts
                    sample = ", ".join(marts[:4]) + ("…" if len(marts) > 4 else "")
                    hints.append(
                        f"Questo dataset ha {len(marts)} mart ({sample}): se basta "
                        "un'aggregazione usa layer='mart' (file più piccoli e query "
                        "più veloci); explore(slug_mart) dà le colonne."
                    )
            if sql_fp.get("star") and len(rows) <= 5:
                hints.append(
                    "SELECT * legge tutte le colonne: per lo schema usa "
                    "SELECT * FROM _data LIMIT 0 (nessun dato) o explore(slug)."
                )
            if hints:
                payload["hint"] = " ".join(hints)
            # Aggiornamento della pipeline per il dataset dietro lo slug.
            signal = signal_index(load_topic_index()).get(
                resolved.get("dataset") or resolved["slug"]
            )
            if signal:
                payload.update(signal)
            telemetry.record(
                "gcs_query",
                {
                    "slug": resolved["slug"],
                    "layer": resolved["layer"],
                    "limit": safe_limit,
                    **sql_fp,
                },
                {"n_rows": len(rows), "truncated": truncated, "ok": True},
                int((time.perf_counter() - started) * 1000),
            )
            return payload
        except GcsResolveError as exc:
            telemetry.record(
                "gcs_query",
                {"slug": slug, "layer": layer, **sql_fp},
                {"ok": False, "error": str(exc)[:200]},
                int((time.perf_counter() - started) * 1000),
            )
            return {"ok": False, "error": str(exc)}

    return guard_ok(_exec, "gcs_query")
