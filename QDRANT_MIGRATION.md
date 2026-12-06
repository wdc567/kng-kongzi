# Qdrant migration guide

KnG now supports either `NanoVectorDBStorage` or `QdrantVectorDBStorage`.
The default remains NanoVectorDB so merely uploading the new code cannot switch
an existing installation accidentally.

## Safety model

- The migration reads `data/kng_storage/vdb_*.json` without modifying it.
- Existing embeddings are decoded and copied; the embedding API is not called.
- Qdrant point IDs are deterministic, so an interrupted migration can be rerun.
- Do not delete the NanoVectorDB JSON files after cutover. They are the rollback
  copy until Qdrant has run stably and a fresh server snapshot exists.
- Never run the migration while a scan or the KnG service is writing vector
  data. Stop `kng.service` first on the server.

## 1. Install dependencies

```bash
uv sync
```

This installs `qdrant-client` and the streaming JSON reader `ijson`.

## 2. Start Qdrant locally

### Option A: embedded mode without Docker

For migration and compatibility testing on a disk-constrained Windows machine,
use the Qdrant engine bundled with `qdrant-client`:

```powershell
.\.venv\Scripts\python.exe scripts\migrate_nano_to_qdrant.py `
  --data-dir .\data `
  --qdrant-path .\data\qdrant_local `
  --workspace _ `
  --batch-size 128
```

No container or background service is required. To run KnG against the migrated
local database, configure:

```dotenv
KNG_VECTOR_STORAGE=QdrantVectorDBStorage
QDRANT_PATH=./data/qdrant_local
QDRANT_WORKSPACE=_
```

Remove or leave `QDRANT_URL` unused; `QDRANT_PATH` takes precedence. Embedded
mode is intended only to verify migration and application compatibility. It
does not represent the concurrency or ANN performance of a standalone Qdrant
server. Stop KnG before rerunning the migration because only one process may
open an embedded Qdrant directory at a time.

### Option B: Docker

Example with Docker and a persistent volume:

```powershell
docker volume create kng-qdrant-data
docker run -d --name kng-qdrant -p 6333:6333 -p 6334:6334 -v kng-qdrant-data:/qdrant/storage qdrant/qdrant
curl.exe http://127.0.0.1:6333/collections
```

The last command must return JSON with a successful status. For a production
server, bind Qdrant to a private interface and configure an API key; do not
expose an unauthenticated port 6333 to the public internet.

## 3. Validate NanoVectorDB files without writing

Run from the project root:

```bash
uv run python scripts/migrate_nano_to_qdrant.py --data-dir ./data --dry-run
```

All three namespaces must end with `VALID`, followed by `Dry-run passed.` This
step streams the large JSON files and verifies every vector's dimension and
numeric values.

## 4. Migrate and verify counts

```bash
uv run python scripts/migrate_nano_to_qdrant.py \
  --data-dir ./data \
  --qdrant-url http://127.0.0.1:6333 \
  --workspace _ \
  --batch-size 128
```

The script compares exact, workspace-filtered counts for `entities`,
`relationships`, and `chunks`. It exits with code 2 if any count differs. A
rerun is safe and overwrites the same point IDs. Use
`--clear-target-workspace` only when intentionally replacing all previously
migrated points for this workspace.

Expected final output resembles:

```text
OK       entities: source=..., qdrant=...
OK       relationships: source=..., qdrant=...
OK       chunks: source=..., qdrant=...
Migration verification passed.
```

## 5. Cut over KnG

Set these values in `.env` only after migration verification succeeds:

```dotenv
KNG_VECTOR_STORAGE=QdrantVectorDBStorage
QDRANT_URL=http://127.0.0.1:6333
QDRANT_API_KEY=
QDRANT_WORKSPACE=_
QDRANT_HNSW_EF=128
QDRANT_EXACT_SEARCH=false
```

Restart KnG and inspect startup logs. They should report all three
`lightrag_vdb_*` collections as initialized. Verify directory display, one
local-retrieval question with references, and a small incremental scan. Every
subsequent entity, relationship, and chunk vector is then written directly to
Qdrant. The JSON KV stores and GraphML remain in their current storage; only
the three vector stores move to Qdrant.

## Server sequence after the current scan finishes

1. Confirm the scan is complete and create an Alibaba Cloud snapshot.
2. `systemctl stop kng.service` and confirm no `kng_app.scan` or `kng_scan.py` process remains.
3. Upload the changed code with WinSCP and run `uv sync`.
4. Start and secure Qdrant with persistent storage; confirm `/collections`.
5. Run the migration first with `--dry-run`, then without it.
6. Confirm all three `OK` count lines.
7. Change `.env` to `QdrantVectorDBStorage` and start `kng.service`.
8. Run the smoke checks above before starting the next large scan.

Rollback is immediate: stop KnG, set
`KNG_VECTOR_STORAGE=NanoVectorDBStorage`, and start KnG again. The old Nano
files are unchanged by the migration.
