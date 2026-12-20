"""Cache su disco dei parquet per ``gcs_query``.

Perché: DuckDB ha una cache di file esterno **in memoria per connessione**
(le query ripetute sono quasi gratuite) ma riparte fredda a ogni processo
MCP, e ogni client ha il suo. La prima query su un clean multi-anno paga
decine di range request da ~200 ms: 6-17 s anche per poche colonne.

Come: quando lo stesso slug viene interrogato abbastanza volte
(``DCL_MCP_CACHE_THRESHOLD``, default 3) i file della sua location vengono
materializzati in ``~/.cache/dcl-mcp/parquet`` (``DCL_MCP_CACHE_DIR``) e
letti da disco. Ogni file ha un sidecar con ETag/size: la verifica è una
HEAD (in memoria per ``DCL_MCP_CACHE_TTL`` secondi, default 600). Se la
fonte cambia si riscarica; se la cache esiste ed è valida si usa anche da
un processo nuovo.

Regole:

- la cache non deve mai rompere una query: qualunque errore → ``None`` e i
  path remoti originali;
- il conteggio è per processo: evita di materializzare file grandi per
  slug interrogati una volta sola;
- l'indice dei file (glob) scade allo stesso TTL della verifica file
  (``DCL_MCP_CACHE_TTL``, default 600 s) e viene riespanso: un anno/parquet
  nuovo entra senza aspettare.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from lab_connectors.mcp import TtlCache

_THRESHOLD_ENV = "DCL_MCP_CACHE_THRESHOLD"
_TTL_ENV = "DCL_MCP_CACHE_TTL"
_DIR_ENV = "DCL_MCP_CACHE_DIR"
_MAX_MB_ENV = "DCL_MCP_CACHE_MAX_MB"
_DEFAULT_THRESHOLD = 3
_DEFAULT_TTL = 600.0
_DEFAULT_MAX_MB = 25
_USER_AGENT = "dcl-mcp-cache/0.1"


def _now() -> float:
    """Ora corrente (iniettabile nei test per la scadenza indice/TTL)."""
    return time.time()

# Stato di processo (non condiviso): conteggio usi per slug + verifiche fresche.
_counts: dict[str, int] = {}
_skipped: set[str] = set()
_verified: TtlCache[str, dict[str, Any]] | None = None


def _verifications() -> TtlCache[str, dict[str, Any]]:
    """TtlCache condivisa (lab-connectors): verifica HEAD valida per TTL."""
    global _verified
    if _verified is None:
        _verified = TtlCache(ttl_seconds=max(0, int(_ttl())))
    return _verified


def clear_state() -> None:
    """Azzera contatori, salti e verifiche in memoria (test / reset)."""
    global _verified
    _counts.clear()
    _skipped.clear()
    _verified = None


def _threshold() -> int:
    try:
        return max(1, int(os.environ.get(_THRESHOLD_ENV, _DEFAULT_THRESHOLD)))
    except ValueError:
        return _DEFAULT_THRESHOLD


def _ttl() -> float:
    try:
        return max(0.0, float(os.environ.get(_TTL_ENV, _DEFAULT_TTL)))
    except ValueError:
        return _DEFAULT_TTL


def _max_bytes() -> int:
    """Tetto per slug (somma dei file): oltre, niente materializzazione."""
    try:
        mb = float(os.environ.get(_MAX_MB_ENV, _DEFAULT_MAX_MB))
    except ValueError:
        mb = _DEFAULT_MAX_MB
    return int(max(0.0, mb) * 1024 * 1024)


def cache_dir() -> Path:
    raw = (os.environ.get(_DIR_ENV) or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".cache" / "dcl-mcp" / "parquet"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _file_paths(url: str, root: Path) -> tuple[Path, Path]:
    key = _digest(url)
    return root / f"{key}.parquet", root / f"{key}.json"


def _index_path(slug: str, root: Path) -> Path:
    return root / f"index-{_digest(slug)}.json"


def _expand_https(read_paths: list[str]) -> list[str]:
    """URL HTTPS concreti dai path risolti (espande i glob ``gs://``)."""
    from lab_connectors.gcs.paths import expand_glob, public_url

    urls: list[str] = []
    for path in read_paths:
        if path.startswith("gs://") and "*" in path:
            urls.extend(public_url(uri) for uri in expand_glob(path))
        elif path.startswith("https://"):
            urls.append(path)
        else:
            raise RuntimeError(f"path non gestito dalla cache: {path}")
    if not urls:
        raise RuntimeError("glob senza file")
    return urls


def _probe(url: str) -> dict[str, Any]:
    from lab_connectors.http.probe import probe_url_headers

    info = probe_url_headers(url, timeout=15, user_agent=_USER_AGENT)
    if info.get("status_code") != 200:
        raise RuntimeError(f"HEAD {info.get('status_code')} per {url}")
    return info


def _response_chunks(response: Any) -> Any:
    """Chunk del body se esposti, altrimenti il body intero.

    ``ResponseLike`` di lab-connectors non dichiara ``iter_content`` (lo
    espongono ``requests.Response`` e il fallback minimo): il getattr evita di
    dipendere dal protocollo, come in toolkit ``_response_chunks``.
    """
    iter_content = getattr(response, "iter_content", None)
    if callable(iter_content):
        return iter_content(chunk_size=1 << 20)
    return [response.content]


def _download(url: str, target: Path) -> None:
    from lab_connectors.http import HttpClient

    client = HttpClient(timeout=120, user_agent=_USER_AGENT, max_retries=2)
    result = client.get(url, stream=True)
    response = result.response
    if not result.is_ok or response is None or not response.ok:
        status = response.status_code if response is not None else (result.err or "nessuna risposta")
        raise RuntimeError(f"download fallito ({status}): {url}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    try:
        with tmp.open("wb") as handle:
            for chunk in _response_chunks(response):
                if chunk:
                    handle.write(chunk)
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _same_validator(meta: dict[str, Any], info: dict[str, Any]) -> bool:
    cached_etag = str(meta.get("etag") or "")
    fresh_etag = str(info.get("etag") or "")
    if cached_etag and fresh_etag:
        return cached_etag == fresh_etag
    cached_len = meta.get("size")
    fresh_len = info.get("content_length")
    return (
        cached_len is not None
        and fresh_len is not None
        and int(cached_len) == int(fresh_len)
    )


def _ensure_local(url: str, root: Path, info: dict[str, Any] | None = None) -> str:
    data, meta_path = _file_paths(url, root)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    if (
        data.is_file()
        and data.stat().st_size > 0
        and meta
        and _verifications().get(url) is not None
    ):
        return str(data)
    info = info or _probe(url)
    if data.is_file() and data.stat().st_size > 0 and meta and _same_validator(meta, info):
        _verifications().set(url, info)
        return str(data)
    length = info.get("content_length")
    if length is not None and int(length) > _max_bytes():
        raise RuntimeError(f"file oltre il tetto cache: {url}")
    _download(url, data)
    _verifications().set(url, info)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(
        json.dumps(
            {
                "url": url,
                "etag": info.get("etag"),
                "size": data.stat().st_size,
                "fetched_at": int(_now()),
            }
        ),
        encoding="utf-8",
    )
    return str(data)


def _load_index(slug: str, root: Path) -> dict[str, Any] | None:
    try:
        return json.loads(_index_path(slug, root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _materialize(slug: str, urls: list[str], root: Path) -> list[str] | None:
    """Scarica in cache i file dello slug, solo entro il tetto complessivo.

    Il tetto (``DCL_MCP_CACHE_MAX_MB``, default 25 MB) evita di tirare giù
    clean multi-anno da centinaia di MB: a singolo flusso sono minuti, e per
    uno slug usato poco non conviene comunque. Oltre il tetto lo slug viene
    saltato per il resto del processo.
    """
    infos: dict[str, dict[str, Any]] = {}
    total = 0
    for url in urls:
        info = _probe(url)
        infos[url] = info
        length = info.get("content_length")
        if length is not None:
            total += int(length)
    if total > _max_bytes():
        _skipped.add(slug)
        return None
    root.mkdir(parents=True, exist_ok=True)
    return [_ensure_local(url, root, info=infos[url]) for url in urls]


def _write_index(slug: str, root: Path, read_paths: list[str], urls: list[str]) -> None:
    _index_path(slug, root).write_text(
        json.dumps(
            {
                "slug": slug,
                "read_paths": list(read_paths),
                "files": urls,
                "expanded_at": int(_now()),
            }
        ),
        encoding="utf-8",
    )


def local_paths(slug: str, read_paths: list[str]) -> list[str] | None:
    """Path locali materializzati per ``slug``, o ``None`` per leggere da remoto.

    Se l'indice esiste ed è coerente con ``read_paths`` usa la cache (verificando
    gli ETag con HEAD, una volta per processo/TTL). Se l'indice è più vecchio del
    TTL viene riespanso (glob) e ri-materializzato: un nuovo parquet entra senza
    aspettare. Senza indice conta gli usi di questo processo e materializza al
    superamento della soglia, solo se la dimensione totale sta nel tetto.
    """
    try:
        root = cache_dir()
        if slug in _skipped:
            return None
        index = _load_index(slug, root)
        if index is not None and index.get("read_paths") != list(read_paths):
            index = None
        if index is not None and index.get("files"):
            age = _now() - float(index.get("expanded_at") or 0)
            if age < _ttl():
                return [_ensure_local(url, root) for url in index["files"]]
            # Indice scaduto: riespandi (glob) e aggiorna i file.
            urls = _expand_https(read_paths)
            paths = _materialize(slug, urls, root)
            if paths is None:
                return None
            _write_index(slug, root, read_paths, urls)
            return paths
        count = _counts.get(slug, 0) + 1
        _counts[slug] = count
        if count < _threshold():
            return None
        urls = _expand_https(read_paths)
        paths = _materialize(slug, urls, root)
        if paths is None:
            return None
        _write_index(slug, root, read_paths, urls)
        return paths
    except Exception:
        # La cache è un'ottimizzazione: qualunque errore torna al remoto.
        return None
