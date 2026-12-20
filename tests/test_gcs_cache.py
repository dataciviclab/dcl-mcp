"""Cache su disco di ``gcs_query``: materializza dopo N usi, non rompe mai.

Contratto:
- sotto soglia si legge da remoto (nessun download);
- al raggiungimento della soglia i file dello slug vanno in cache e si
  leggono da lì;
- l'indice di cache vale anche per un processo nuovo (verifica con HEAD);
- se l'ETag cambia si riscarica; qualunque errore torna ai path remoti.
"""

from __future__ import annotations

import pytest

from dcl_mcp.gcs import cache

pytestmark = pytest.mark.pure_unit

URL_A = "https://storage.googleapis.com/dataciviclab-clean/x/2025/x_clean.parquet"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("DCL_MCP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DCL_MCP_CACHE_THRESHOLD", "2")
    monkeypatch.setenv("DCL_MCP_CACHE_TTL", "600")
    cache.clear_state()
    yield
    cache.clear_state()


class _Fake:
    def __init__(self, etag='"v1"'):
        self.etag = etag
        self.probes: list[str] = []
        self.downloads: list[str] = []

    def probe(self, url):
        self.probes.append(url)
        return {"status_code": 200, "etag": self.etag, "content_length": 10}

    def download(self, url, target):
        self.downloads.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"parquet!")


def test_sotto_soglia_resta_remoto(monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(cache, "_probe", fake.probe)
    monkeypatch.setattr(cache, "_download", fake.download)

    assert cache.local_paths("slug", [URL_A]) is None
    assert fake.probes == [] and fake.downloads == []

    paths = cache.local_paths("slug", [URL_A])
    assert paths and paths[0].endswith(".parquet")
    assert fake.probes == [URL_A]
    assert fake.downloads == [URL_A]
    assert open(paths[0], "rb").read() == b"parquet!"


def test_cache_valida_riusata_da_processo_nuovo(monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(cache, "_probe", fake.probe)
    monkeypatch.setattr(cache, "_download", fake.download)
    cache.local_paths("slug", [URL_A])
    cache.local_paths("slug", [URL_A])  # materializza
    assert len(fake.downloads) == 1 and len(fake.probes) == 1

    cache.clear_state()  # simula un processo nuovo
    paths = cache.local_paths("slug", [URL_A])
    assert paths is not None
    assert len(fake.downloads) == 1  # niente riscaricamento
    assert len(fake.probes) == 2  # una HEAD di verifica


def test_etag_cambia_riscarica(monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(cache, "_probe", fake.probe)
    monkeypatch.setattr(cache, "_download", fake.download)
    cache.local_paths("slug", [URL_A])
    cache.local_paths("slug", [URL_A])

    fake.etag = '"v2"'
    cache.clear_state()
    paths = cache.local_paths("slug", [URL_A])
    assert paths is not None
    assert len(fake.downloads) == 2


def test_errore_di_rete_ricade_sul_remoto(monkeypatch):
    def boom(url):
        raise RuntimeError("rete giù")

    monkeypatch.setattr(cache, "_probe", boom)
    assert cache.local_paths("slug", [URL_A]) is None
    assert cache.local_paths("slug", [URL_A]) is None


def test_read_paths_cambiati_ignorano_l_indice(monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(cache, "_probe", fake.probe)
    monkeypatch.setattr(cache, "_download", fake.download)
    cache.local_paths("slug", [URL_A])
    cache.local_paths("slug", [URL_A])

    other = URL_A.replace("x_clean", "y_clean")
    cache.clear_state()
    assert cache.local_paths("slug", [other]) is None


def test_slug_oltre_il_tetto_viene_saltato(monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(cache, "_probe", fake.probe)
    monkeypatch.setattr(cache, "_download", fake.download)
    monkeypatch.setenv("DCL_MCP_CACHE_MAX_MB", "0")  # tetto: 0 byte

    assert cache.local_paths("slug", [URL_A]) is None
    assert cache.local_paths("slug", [URL_A]) is None
    assert fake.downloads == []
    n_probe = len(fake.probes)
    assert n_probe >= 1
    # lo slug resta saltato per il processo: niente altre HEAD a ogni query
    assert cache.local_paths("slug", [URL_A]) is None
    assert len(fake.probes) == n_probe


def test_nuovo_file_nel_glob_entra_dopo_il_ttl(monkeypatch):
    """Un parquet aggiunto al glob dopo la materializzazione deve entrare
    alla scadenza del TTL (l'indice non resta fermo 24h)."""
    fake = _Fake()
    monkeypatch.setattr(cache, "_probe", fake.probe)
    monkeypatch.setattr(cache, "_download", fake.download)

    now = [1000.0]
    monkeypatch.setattr(cache, "_now", lambda: now[0])
    urls = [[URL_A]]
    expands: list[list[str]] = []

    def expand(_read_paths):
        expands.append(list(urls[0]))
        return list(urls[0])

    monkeypatch.setattr(cache, "_expand_https", expand)
    glob = ["gs://dataciviclab-clean/x/*/x_clean.parquet"]

    assert cache.local_paths("slug", glob) is None
    paths = cache.local_paths("slug", glob)
    assert paths is not None and len(paths) == 1 and len(expands) == 1

    # Nuovo parquet pubblicato: entro il TTL l'indice è ancora quello.
    url_b = URL_A.replace("x_clean", "y_clean")
    urls[0] = [URL_A, url_b]
    cache.clear_state()  # processo nuovo
    now[0] += 100  # < TTL (600)
    paths = cache.local_paths("slug", glob)
    assert paths is not None and len(paths) == 1 and len(expands) == 1

    # Scaduto il TTL: glob riespanso, nuovo file materializzato.
    cache.clear_state()
    now[0] += 700
    paths = cache.local_paths("slug", glob)
    assert paths is not None and len(paths) == 2
    assert len(expands) == 2
    assert set(fake.downloads) == {URL_A, url_b}
