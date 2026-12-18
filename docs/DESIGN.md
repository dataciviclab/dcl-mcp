# Design e note tecniche — dcl-mcp

Dettagli per chi mantiene il server. Per l'uso quotidiano vedi il
[README](README.md).

## Architettura in una riga

Un server MCP locale (stdio) che parla con tre sorgenti: gli artefatti di
contesto su GitHub (branch `context` di ACB), l'API GraphQL di GitHub per le
discussion, e i parquet pubblici su GCS via DuckDB.

## Contesto: artefatti remoti, zero checkout

`session_bootstrap`, `workspace_triage`, `lab_map`, `find`, `explore` e
`join_suggestions` leggono gli artefatti prodotti dalla CI di
[agent-context-builder](https://github.com/dataciviclab/agent-context-builder):
`session_bootstrap.md`, `workspace_triage.json`, `topic_index.json`, serviti da
`raw.githubusercontent.com` sul branch `context` (configurabile con
`ACB_REPO`/`ACB_BRANCH`).

- Cache TTL 120 secondi per processo.
- Nessun checkout del workspace richiesto: il server funziona anche su una
  macchina dove nessun repo del Lab è clonato.

## Card di `explore`

- **Una card = un layer**: `gcs_path` e `query_hint` puntano sempre al layer
  della card (clean per un dataset, mart per uno slug `dataset__table`).
- La card mart **non eredita** `clean_rows` né la lista `marts` del dataset
  padre; la lista `marts` sulla card dataset resta dato, non hint — per
  l'hint del mart si fa `explore(<mart_slug>)`.
- Il `name` di un mart viene dal registry del producer e, se il registry non
  lo committa, coincide con lo slug `dataset__table` (mai col nome del dataset
  padre, che rendeva indistinguibili i mart dello stesso dataset).

## `stage` non è esposto

`stage` (`published` / `incubating`) è un campo editoriale del builder, non uno
stato tecnico: alla data dell'audit copriva 33 dataset su 547, mentre **536**
avevano un parquet leggibile su GCS. Esporlo induceva a scartare dati
interrogabili. L'accessibilità reale è `gcs_available` (presenza di
`location.path`); la promozione editoriale resta un fatto dei repo, non del MCP.

## Provenienza: `as_of` e `snapshot_year`

Ogni risposta databile espone due cose diverse, da non confondere:

- **`as_of`** (+ `source`, `schema_version`): quando è stato costruito il
  catalogo ACB. Vale per la *scoperta*, non per i dati.
- **`snapshot_year`**: l'anno del file pubblicato su GCS, letto dal path della
  `location` (`.../<slug>/<anno>/file.parquet`). È `null` quando il path è un
  glob multi-file: non si indovina. Dice se un dataset è vecchio, non se la
  serie è completa.

`find` restituisce per ogni dataset anche `snippet`, `years` (copertura del
dato, non freschezza), `n_columns`, `n_marts`: servono a scegliere senza aprire
la card con `explore`. Motivo misurato: 34–74 `explore` per task, oltre il 60%
delle chiamate (audit usabilità 2026-11-23).

## `clean_rows` non è la serie completa

Con `topic_index` v8 `clean_rows` è la **somma delle righe delle partizioni
pubblicate** (`partitions`); senza `partitions` ricade sull'ultimo snapshot
clean pubblicato dal producer. Per numeri citabili usare `query_hint`
(`count(*)`) via `gcs_query`. La card dataset espone anche `published_years`
(dagli anni di `partitions`): è l'unico modo per conoscere gli anni pubblicati
quando il path è un glob e `snapshot_year` resta `null`.

## `join_suggestions`: come deriva i join

- Fonte: `columns[].semantic_type` già risolto dal `registry build` e
  presente in `topic_index`. Il vocabolario (`semantic_types.yaml`) **non**
  viene caricato a runtime.
- Escluse le chiavi rumore (`year`, `month`, `country_code`); i nomi comune
  (`municipality_name`) solo con `include_names=true`.
- Ranking: chiavi specifiche (CIG/CUP/CF/codice ente) prima delle
  geografiche, poi chiavi condivise, overlap anni, stessa categoria.
- `type_mismatch` segnala coppie con tipi dichiarati diversi (es. BIGINT vs
  VARCHAR): è un match grossolano, la verifica dei valori resta all'agente.

## GCS: read-only con guardrail sull'AST

- Solo bucket `dataciviclab-clean` e `dataciviclab-mart`, una sola istruzione
  per chiamata (SELECT o `WITH…SELECT`, niente DML/PRAGMA), limite 500 righe
  (clamp dichiarato).
- La query deve leggere la tabella `_data` (view sul parquet).
- La validazione gira sull'**AST** che DuckDB produce con
  `json_serialize_sql`: ogni sorgente di righe (`BASE_TABLE`) deve essere
  `_data` o una CTE della query — **incluse le sorgenti scritte come stringa**
  (`FROM '/tmp/x.csv'`, sintassi DuckDB valida che legge il file) — e nessuna
  funzione di lettura (`read_*`, `*_scan`, `glob`, …) può comparire, né in
  `FROM` né come scalare in `WHERE`. Le sole table function ammesse sono
  quelle in memoria (`unnest`, `range`, `generate_series`).
- **È un guardrail, non un sandbox**: non eseguire query di terzi non fidati.
- Per i mart usare `layer=mart` e lo slug `dataset__table` (in `marts` della
  card, o dal registry del repo produttore).

## Ref tipizzati

In caso di collisione di slug (es. repo e analysis con lo stesso nome)
`explore("analysis:slug")` forza il tipo; senza prefisso l'ordine è dataset →
repo → domain → source → analysis.

## Fonti, mart e anni pubblicati (2026-12-18)

- `explore(<source_id>)` include i metadati che ACB pubblica in
  `topic_index.sources`: `name` leggibile, `portal_url`, `base_url`, licenza
  (`license`/`license_status`/`license_title`/`license_url`/`license_attribution`),
  `verdict`, `freshness_hours` (età dell'osservazione SO, non del dato),
  copertura probe e `last_inventory`; `usage` da `topic_index.usage` quando
  presente. `find(type="source")` cerca anche sul `name` leggibile e include
  fonti con scheda anche se non hanno dataset.
- I mart sono un tipo di entità ricercabile: `find(type="mart")` cerca
  slug/table (`dataset__table`) e, se presenti un giorno, name/description/
  grain. I risultati dataset includono `marts` (slug); nella ricerca generica
  i mart entrano solo quando la query nomina un riferimento mart (`mart` o
  `__`) per non inondare i risultati comuni. Il token `mart`/`__` è solo un
  segnale di inclusione: non entra nello scoring (altrimenti tutti i mart
  pareggerebbero). Lo slug esatto di un mart (`dataset__table`) vince sempre
  su dataset padre e mart fratelli, dopo i filtri `type=`/`domain=`. Le query
  formate solo da `mart`/`__mart` danno zero risultati; una query con la sola
  parola generica `mart` su `type="dataset"` resta invariata.
- `explore` accetta il prefisso tipizzato `mart:<slug>`; `gcs_available` di un
  mart usa solo la `location` del mart (non eredita il parquet del padre).
- `explore(dataset)` ricava `marts` da `mart_refs` **e** da `topic_index.marts`
  (recupera i mart orfani) e `published_years` dalle chiavi di `partitions`
  (per i glob `snapshot_year` è `null`). `lab_map(view="datasets")` aggiunge
  `latest_partition`.

## Discovery da agente (issue #15, 2026-12-18)

- Lo scoring parziale usa `coverage²` (non `coverage³`) e pesa le colonne
  (`column`, 22) meno della description (`text`, 35): una frase naturale con
  parole accessorie non viene azzerata da `MIN_SCORE`.
- `mart_refs` è un campo ricercabile del dataset (peso `mart`), così
  `sfitto`, `comuni`, `tasso` trovano il dataset padre del mart; alias curati
  `abitativo→abitazioni`, `speso/spende/spendono/spesi→spese/uscite`.
- Hint in `find`: token assenti dal catalogo (es. `roma`) → suggerisce di
  togliere il luogo e filtrare con `gcs_query` su `comune`/`codice_istat`;
  `CIG` e `CUP` da soli → hint di ambiguità (es. Cassa Integrazione vs Codice
  Gara).
- Suite smoke MCP (`test_mcp_stdio_agent_discovery_queries`) su query reali da
  agente.

## `find`: totali e affidabilità

- `find.total` = `total_catalog` + `total_external` (quest'ultimo solo con
  `include_github=true`).
- `total_catalog` conta tutti i match nel catalogo; `returned` dice quanti ne
  stai vedendo (`limit`).
- Con `include_github=true` la risposta ha anche `github_ok` e, se qualcosa
  fallisce, `github_errors`: un token assente/scaduto non viene confuso con
  "nessun risultato".
- `type=` sconosciuto → `ok:false` con `valid_types` (non zero risultati
  silenziosi).

## Envelope e trasporto

- Ogni risposta ha `ok` (anche gli errori, con `error`/`message`).
- Context, `find(include_github=true)` e Discussions passano dallo stesso
  `HttpClient` di lab-connectors (retry, circuit breaker, un solo pool) e
  dalla stessa risoluzione del token.
- La ricerca discussioni org-wide usa la query GraphQL di
  `discussions.client` — non esiste una seconda copia in `context/`.
- **Cache**: schema dei parquet mart (`DESCRIBE`) cachato 10 minuti come il
  registry — `explore` non ripete il round-trip GCS.

## Contratto

I nomi dei tool sono contratti cross-repo (skill, docs, config utente): non
vanno cambiati senza migrazione. I cambi di contratto sono registrati in
[CHANGELOG.md](CHANGELOG.md).

## Storia

Il server nasce dalla migrazione di `dataciviclab-context` (ACB) e
`github-discussions` (lab-connectors), più il nuovo `gcs_query`, modellato su
tre passate di audit con agenti newcomer. Il builder degli artefatti resta in
ACB; le librerie condivise in
[lab-connectors](https://github.com/dataciviclab/lab-connectors).
