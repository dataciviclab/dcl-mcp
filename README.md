# dcl-mcp — il MCP del DataCivicLab

Il modo più rapido per **consultare il Lab e partecipare alle sue discussioni**
da un agente AI, senza clonare nessun repository.

Un solo server, nome `dataciviclab`, 12 tool.

## Cosa ti dà

| Puoi… | Con | Cosa ottieni |
|---|---|---|
| capire com'è organizzato il Lab | `session_bootstrap`, `lab_map` | domini, repo, fonti, stato recente |
| trovare un dataset, un'analisi o un mart | `find`, `explore` | slug, anni pubblicati, colonne, marts, fonte/licenza, dove sta il parquet |
| leggere i dati pubblicati | `gcs_query` | SELECT su clean e mart, read-only (max 500 righe) |
| capire se due dataset si possono unire | `join_suggestions` | coppie di colonne, overlap anni, mismatch di tipo |
| vedere cosa è aperto | `workspace_triage`, `find(include_github=true)` | PR, issue, discussioni del tema |
| partecipare | `github_get_discussion`, `github_create_discussion`, `github_add_discussion_comment` | leggi, apri, commenta |

## Cosa non puoi fare

Il server è **read-only sui dati** e **non esegue pipeline**:

- non scarica né trasforma dati → usa `toolkit`, sul repo locale
- non modifica file nei repo né apre PR → usa il server `github`
- non pubblica dataset né rigenera il catalogo → lo fa la CI di
  [agent-context-builder](https://github.com/dataciviclab/agent-context-builder)

## Tre percorsi

### 1. Mi oriento

```
session_bootstrap()          # cosa è successo nel Lab
lab_map()                    # domini → repo → fonti
find("rifiuti urbani")       # cerca dataset, analisi, repo, fonti
explore("ispra_ru_base")     # card: anni, colonne, marts, gcs_path
```

### 2. Mi serve un numero verificabile

```
find("irpef comunale")        # trova lo slug
explore("irpef_comunale")     # controlla colonne e periodo
gcs_query(slug="irpef_comunale", sql="SELECT count(*) FROM _data")
```

`clean_rows` nella card è la somma delle righe clean delle partizioni
pubblicate (`partitions`, schema v8) — o l'ultimo snapshot quando il registry
non ha partizioni. **Non è garantito sia la serie completa**: per un numero
citabile usa sempre `count(*)` via `gcs_query`. `explore` espone anche
`published_years`, gli anni realmente presenti nelle partizioni (utile per i
dataset con path glob, dove `snapshot_year` è `null`).

### 3. Voglio partecipare

```
find("appalti", include_github=true)      # cosa è già aperto
github_get_discussion(number=123, include_comments=true)
github_list_discussion_categories()       # prima di creare
github_create_discussion(category_name="…", title=…, body=…)
github_add_discussion_comment(number=123, body=…)
```

## Installazione

```bash
pip install "lab-connectors[mcp,duckdb] @ git+https://github.com/dataciviclab/lab-connectors.git"
pip install "dcl-mcp @ git+https://github.com/dataciviclab/dcl-mcp.git"
```

Config OpenCode (V2):

```jsonc
{
  "mcp": {
    "servers": {
      "dataciviclab": {
        "type": "local",
        "command": ["dcl-mcp"],
        "environment": { "DCL_MCP_ENV_FILE": "/percorso/.env" }
      }
    }
  }
}
```

Per altri client che usano il formato `mcpServers`, l'entry è
`{"command": "dcl-mcp", "env": {...}}`.

| Env var | Ruolo | Obbligatoria |
|---|---|---|
| `GITHUB_TOKEN` (o `GITHUB_PERSONAL_ACCESS_TOKEN` / `GH_TOKEN`) | Discussions e `find(include_github=true)` — GraphQL richiede auth anche in lettura | sì, per discussions/write |
| `DCL_MCP_ENV_FILE` | Path a un file `.env` (fallback: `.env` cercato verso l'alto dal cwd) | no |
| `ACB_REPO` / `ACB_BRANCH` | Sorgente artefatti contesto (default: ACB, branch `context`) | no |
| `DCL_MCP_SEARCH_LOG` | Path JSONL del log locale delle chiamate (`find`/`explore`/`lab_map`/`gcs_query`); spento se assente | no |
| `DCL_MCP_CACHE_DIR` | Directory della cache su disco dei parquet di `gcs_query` (default: `~/.cache/dcl-mcp/parquet`) | no |
| `DCL_MCP_CACHE_THRESHOLD` | Usi dello stesso slug nel processo prima di materializzare in cache (default: 3) | no |
| `DCL_MCP_CACHE_TTL` | Secondi di validità della verifica HEAD e dell'indice dei glob (default: 600) | no |
| `DCL_MCP_CACHE_MAX_MB` | Tetto per slug: oltre, niente materializzazione (default: 25 MB) | no |

### Cache di `gcs_query`

`gcs_query` materializza in `~/.cache/dcl-mcp/parquet` i file di uno slug
dopo 3 usi nello stesso processo, con sidecar ETag/size e verifica HEAD.
Tetto **25 MB per slug**: i clean multi-anno da centinaia di MB vengono
saltati (nessun download). L'indice dei glob scade allo stesso TTL (10
minuti): alla scadenza il glob viene riespanso, così un nuovo anno/parquet
entra; ogni errore di rete o disco fa tornare ai path remoti. La risposta su
`layer=clean` include `marts` e un `hint` verso `layer='mart'`.

## Riferimento tool

| Famiglia | Tool | Cosa fa |
|---|---|---|
| **Context** | `session_bootstrap` | Orientamento rapido (markdown) |
| | `lab_map(domain=, view=)` | Domini → repo → fonti; `view="datasets"` elenca i dataset con anni, freschezza e accessibilità GCS |
| | `find(query, type=, domain=, include_github=)` | Ricerca ranked cross-entity (`dataset|repo|domain|source|analysis|mart`), con `total_catalog` e `returned`; `domain` validato |
| | `explore(ref)` | Deep-dive di dataset/repo/domain/source/mart/analysis; fonti con licenza/portale/freschezza, dataset con `published_years` e mart (orfani inclusi) |
| | `join_suggestions(slug, limit=, min_years=, include_names=)` | Dataset joinabili dai semantic_type: colonne, overlap anni, `type_mismatch` |
| | `workspace_triage(section=, detail=)` | Stato Lab: radar, PR, issue, discussioni; `registry` compatto, `detail=true` per i run per dataset |
| **Discussions** | `github_list_discussions(query=, category_name=)` | Elenca o cerca full-text/categoria |
| | `github_list_discussion_categories` | Categorie valide per la creazione |
| | `github_get_discussion(include_comments=)` | Legge una discussion, con commenti e reply |
| | `github_create_discussion` | Apre una discussion |
| | `github_add_discussion_comment` | Commenta una discussion |
| **GCS** | `gcs_query(slug, sql, layer=, limit=)` | SELECT/CTE read-only sui parquet pubblici; su clean restituisce `marts` e un hint verso `layer='mart'` |

Ogni risposta ha `ok` (anche gli errori, con `error`/`message`). I tool che
leggono il catalogo espongono `as_of` (quando è stato costruito) e le card
dataset/mart `snapshot_year` (anno del file pubblicato). I tool
Discussions usano `repo_full_name` con default `dataciviclab/dataciviclab`.

## Limiti e sicurezza

- **GCS read-only**: solo i bucket `dataciviclab-clean` e `dataciviclab-mart`,
  una sola istruzione per chiamata, max 500 righe, tabella `_data` (view sul
  parquet). Nessun DML/PRAGMA.
- **È un guardrail, non un sandbox**: non eseguire query di terzi non fidati.
  I dettagli della validazione AST sono in [docs/DESIGN.md](docs/DESIGN.md).
- **Nomi dei tool = contratto cross-repo** (skill, config utente, docs): non
  cambiano senza migrazione.

## Altri server del Lab

| Server | A cosa serve |
|---|---|
| **dcl-mcp** (questo) | org-wide: dove cerco, cosa è successo, come partecipo, dati pubblicati |
| **toolkit** | repo locale: pipeline, contratti, SQL su raw/clean/mart del workspace |
| **source-observatory** | scouting fonti e inventory |
| **github** | leggere/scrivere un issue o una PR specifica |

`find(include_github=true)` qui è **scoperta Lab-scoped** (issue/PR aperte i
cui titoli contengono i token della query), non sostituisce il server `github`.

## Sviluppo

```bash
pip install -e ".[dev]"
pytest tests/ -q -m "not smoke"
pytest tests/test_smoke.py -q -m smoke      # golden path in-process, rete
pytest tests/test_e2e_stdio.py -q -m smoke  # spawn del server + protocollo MCP
ruff check src/ tests/
mypy src/dcl_mcp/
```

Storia e scelte di design: [docs/DESIGN.md](docs/DESIGN.md).
Cambi di contratto: [CHANGELOG.md](CHANGELOG.md).

## Licenza

MIT — vedi [LICENSE](LICENSE).
