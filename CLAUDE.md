# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

### Python (server + core)

Requires Python >=3.11.

```bash
uv sync                                                          # API-only install (no torch; requires remote MinerU/Docling servers)
uv sync --group local                                            # Full install (includes torch for local parsing)
uv sync --group dev                                              # Dev tools (pytest, black, isort, flake8, mypy)
uv run python kng_server.py <input_dir> --data-dir <data_dir>    # Start server (default port 50000)
uv run python kng.py <input_dir> --data-dir <data_dir>           # Standalone CLI (no server)
uv run python test_language_detection.py                          # Run language detection tests
```

**Dependency modes:**
- **API-only install** (`uv sync`, default): lightweight, no torch — no `mineru` or `docling`. Both MinerU and Docling remote modes use direct httpx calls to their REST APIs. MinerU local mode requires `--group local`.
- **Full install** (`uv sync --group local`): includes `mineru[core]` + `docling` with torch — supports both local and remote parsing
- **Dev tools** (`uv sync --group dev`): pytest, black, isort, flake8, mypy — for linting and testing

**System dependency:** LibreOffice is required for Docling's Office document conversion. Install via `brew install libreoffice` (macOS), `apt-get install libreoffice` (Ubuntu), or `yum install libreoffice` (CentOS).

In API-only mode, attempting local parsing without remote URLs configured produces clear error messages directing users to install the `local` group.

CLI args override env vars; see `env.example` for all env var config. Key ones:
- `KNG_OPENAI_API_KEY`, `KNG_BASE_URL` — default API key/base (used if per-model vars not set)
- `KNG_LLM_MODEL_NAME`, `KNG_EMBED_MODEL_NAME`, `KNG_VLM_MODEL_NAME` — model names
- `KNG_LLM_BASE_URL`, `KNG_EMBED_BASE_URL`, `KNG_VLM_BASE_URL` — per-model base URLs (fall back to `KNG_BASE_URL`)
- `KNG_LLM_API_KEY`, `KNG_EMBED_API_KEY`, `KNG_VLM_API_KEY` — per-model API keys (fall back to `KNG_OPENAI_API_KEY`)
- `KNG_LLM_MAX_TOKENS`, `KNG_VLM_MAX_TOKENS` — max output tokens for LLM/VLM (0=unlimited)
- `KNG_EMBED_MAX_TOKEN_SIZE` — max input token size for embedding model (default 8192); also sets LightRAG's `chunk_token_size`
- `PARSER` — parser selection: `hybrid` (default), `mineru`, `docling`
- `MINERU_MODEL_SOURCE` — `local` or cloud
- `MINERU_API_URL` — remote MinerU API server URL (when set, uses httpx `POST /file_parse` directly instead of mineru CLI)
- `DOCLING_API_URL` — remote Docling API server URL (when set, uses httpx `POST /v1/convert/file` directly instead of docling CLI). On the Docling server side, `DOCLING_SERVE_MAX_SYNC_WAIT` controls the synchronous endpoint timeout (default 120s); increase it for slow Office documents.
- `MINERU_DEVICE_MODE` — `cpu` or `cuda` (MinerU's `get_device()` reads this env var; if unset, auto-detects CUDA > MPS > CPU)
- `KNG_WEB_DEV_URL` — set to Vite dev URL to enable proxy mode; unset to serve static files
- `KNG_LOG_LEVEL`, `KNG_LOG_DIR` — logging
- `LOG_MAX_BYTES` (default 10MB), `LOG_BACKUP_COUNT` (default 5) — log rotation

Server CLI also supports scan config args (override defaults, UI can still change at runtime):
- `--no-image`, `--no-table`, `--no-equation` — disable processing of image/table/equation content
- `--parser` — parser selection (same env var as above)
- `--mineru-api-url`, `--docling-api-url` — remote service URLs

### Web UI (`web/`)

```bash
cd web
npm install        # Install deps
npm run dev        # Vite dev server (port 51730)
npm run build      # Production build → web/dist/ (base path: /api/kng/web/)
npm run lint       # tsc + eslint
```

In dev mode, set `KNG_WEB_DEV_URL=http://localhost:51730` in `.env` so the server reverse-proxies `/web` to Vite.

### Testing & linting

```bash
uv run pytest                                    # Run all Python tests
uv run pytest test_language_detection.py         # Run a single test file
uv run pytest test_language_detection.py::test_bar  # Run a single test function
```

No `tests/` directory — test files live at the project root (e.g., `test_language_detection.py`). No pytest/Black/isort/mypy config in pyproject.toml — all use defaults.

### VS Code debug

Two launch configs in `.vscode/launch.json`: KnG standalone, Server. Both pass `--data-dir ${workspaceFolder}/data ${workspaceFolder}/input`.

## Architecture

KnG is a document ingestion + RAG pipeline built on two forked libraries: **LightRAG** (knowledge graph) and **RAGAnything** (document processing orchestration). The server exposes a FastAPI API and serves a React SPA.

### Core data flow

```
Input files → MinerU/Docling parser → RAGAnything (chunking + multimodal) → LightRAG (entity/relation extraction → KG) → Storage → Query
```

### Key modules

| File | Role |
|------|------|
| `kng.py` | Core `kng` class: RAG init, scan orchestration, querying, file/document management, bot/agent integration |
| `kng_server.py` | FastAPI entry point: arg parsing, `kng` init, app assembly, uvicorn |
| `kng_server_api.py` | All REST/WebSocket endpoints + `ScanProcessManager` (subprocess lifecycle) |
| `kng_server_web.py` | Web serving: httpx reverse proxy (dev) or static SPA mount (prod) |
| `kng_scan.py` | Standalone subprocess scanner: runs `kng.scan()`, reports progress via HTTP callback. Also supports `--completion-mode` for temporary KB queries with `run_completion()` |
| `kng_bot_tools.py` | Nanobot agent tools: 14 tools in 6 categories. **Query & Search**: `kng_query`, `kng_query_file` — both accept `knowledge_source`, `top_k`, `response_type`, `user_prompt`, `enable_rerank` QueryParam fields. `kng_query_file` auto-processes unindexed files (checks `doc_status`, calls `process_document_complete_lightrag_api()` if not `processed`, then queries with post-filtering by `file_path`). **Status & Scan**: `kng_status`, `kng_scan`, `kng_scan_cancel`. **File Ops**: `kng_list_files`, `kng_file_preview`, `kng_file_manage`. **Chunks**: `kng_list_documents`, `kng_chunks`. **KG**: `kng_entity`, `kng_relation`, `kng_graph`. **Config**: `kng_config`. `kng_query` auto-overrides mode to `"naive"` when `skip_entity_extraction` is true. AGENTS.md in bot workspace enforces `kng_query` as primary knowledge source and prohibits file tools (grep/glob/read_file) for answering questions. |
| `raganything/` | Forked RAGAnything: `processor.py` (doc pipeline), `parser.py` (MinerU/Docling), `batch.py` (batch processing), `modalprocessors.py` (images/tables/equations), `query.py` |
| `lightrag/` | Forked LightRAG: `lightrag.py` (KG engine), `operate.py` (entity/relation ops), `llm/openai.py` (OpenAI client with caching), `kg/` (storage backends) |

### Scan subprocess architecture

Scans run out-of-process to avoid blocking the server:

1. `POST /scan/start` → `ScanProcessManager` spawns `kng_scan.py` as a child process
2. `kng_scan.py` creates its own `kng` instance and runs the scan pipeline
3. Progress is reported via HTTP POST callbacks to `/scan/progress/callback/{session_id}`
4. On completion, the server reinitializes its `kng` instance to load fresh data

Both `kng_server.py` and `kng_scan.py` watch stdin — when the parent closes the pipe, the child exits (`os._exit(0)`). The scan subprocess also kills its entire process group on exit.

### Completion subprocess architecture

The `/v1/chats_openai/{chat_id}/completions` endpoint (file-based KB query) spawns `kng_scan.py --completion-mode` as a subprocess. Supports two modes:

#### Upload mode (temp dirs)

When files are uploaded via the request, the server creates isolated temp directories. Data is cleaned up after the subprocess finishes.

1. Client sends multipart request (uploaded files + optional `data` JSON with messages)
2. Server creates a single temp dir (`/tmp/kng_completion_xxx/`) with `input/` and `data/` subdirs
3. Uploaded files are saved to `input/`; `file_paths` references are copied from `kng_instance.input_dir` into `input/`
4. Server spawns `kng_scan.py <temp_input_dir> --data-dir <temp_data_dir> --completion-mode ...`
5. Subprocess creates a `kng` instance, runs chunk-only scan (`is_force=True`, `skip_entity_extraction=True`, `parser="docling"`, multimodal disabled), then queries with `aquery_llm(mode="naive")`
6. LLM streaming chunks are sent via HTTP POST callbacks to `/completions/callback/{session_id}`
7. Server relays callbacks through an `asyncio.Queue` → SSE generator to the client
8. On completion/error, server cleans up the entire temp root directory

#### file_paths mode (real dirs)

When only `file_paths` are provided (no uploads), the server uses the real `input_dir` and `data_dir` directly — no temp files, no cleanup. This lets the subprocess query existing knowledge graph data.

1. Server validates that no scan is currently running (HTTP 409 if scanning — concurrent writes to `data_dir` would corrupt storage since LightRAG locks are per-process, not cross-process)
2. Server spawns `kng_scan.py <real_input_dir> --data-dir <real_data_dir> --completion-mode --completion-file-paths ...`
3. Subprocess checks each file against `doc_status.get_doc_by_file_path()`:
   - All files already `processed` (lowercase — `DocStatus` enum values are lowercase, e.g., `DocStatus.PROCESSED == "processed"`) → skip scan entirely, query directly
   - Some files unprocessed → build temp input_dir with symlinks to only those files, run `scan(is_force=False)` (incremental)
4. Queries with `aquery_llm(mode="naive")`

`doc_status` stores file paths relative to `input_dir` without leading slash (e.g., `subdir/file.pdf`). The `file_paths` from the frontend have leading slashes — use `fp.lstrip('/')` for lookup. `DocStatus` enum values are lowercase (`"processed"`, `"pending"`, etc.) — always compare against lowercase strings, not uppercase like `"PROCESSED"`.

#### Temp directory layout (upload mode only)

```
/tmp/kng_completion_xxx/
├── input/    ← uploaded files + copied file_paths (kng.input_dir)
└── data/     ← LightRAG working dir (kng.data_dir)
```

All temp data is isolated per request. Server owns `temp_root` and cleans it up via `shutil.rmtree(temp_root)` in `cleanup()`. Startup cleanup (`_cleanup_stale_completion_dirs()`) removes any orphaned `kng_completion_*` dirs from previous crashes.

#### Subprocess cleanup safety

`kng_scan.py` has `_completion_temp_dirs` tracking for atexit cleanup. `_cleanup_completion_temp_dirs()` runs synchronously before `_kill_process_group()` in both `atexit` and `_exit_on_stdin_close` paths. When `data_dir` is provided by the server (normal case), the subprocess doesn't need to clean it — the server handles it. The atexit cleanup is a fallback for when the subprocess creates its own temp dir.

#### Callback relay

- Server creates an `asyncio.Queue` per session, registered in `_completion_sessions` dict
- `POST /completions/callback/{session_id}` puts callback data into the queue
- `_queue_sse_generator()` reads from the queue and yields SSE events (context, chunks, complete, error)
- For non-streaming mode, the server accumulates chunks from the queue and returns a single JSON response

#### Completion scan progress in SystemStatus

When `file_paths` mode triggers scanning of unprocessed files, the parsing progress is reflected in SystemStatus (same as a regular scan):

1. Server sets `scan_manager.is_scanning = True`, `kng_instance.scanning = True`, registers a scan session ID in `_scan_sessions`
2. Server passes `--completion-scan-callback-url` (pointing to `/api/scan/progress/callback`) and `--completion-scan-session-id` to the subprocess
3. Subprocess creates a `ProcessProgressTracker` that reports scan progress via the scan callback endpoint — same `progress`/`complete`/`error` callbacks as regular scans
4. The existing `scan_progress_callback` handler updates `scan_manager.scan_progress` → SystemStatus shows progress
5. When all files are already processed (scan skipped), the subprocess sends a `complete` callback immediately with 100% progress
6. On completion, `scan_manager._on_scan_complete()` resets `is_scanning` and cleans up the scan session
7. After the SSE stream ends, `cleanup()` calls `_reinitialize_kng_instance()` to reload data written by the subprocess

This only applies to `file_paths` mode (no uploads). Upload mode uses isolated temp dirs — no SystemStatus integration needed.

#### File upload handling

Uploaded files are `starlette.datastructures.UploadFile` instances. Use `hasattr(upload, 'read')` duck-typing check instead of `isinstance(upload, UploadFile)` — the `fastapi.UploadFile` and `starlette.UploadFile` may not match in `isinstance` checks depending on import paths.

#### Completion scan config passing

Scan config flows through the same three layers as regular scans, but with `--completion-*` prefixed CLI flags:

1. **Server** reads from `kng_instance._last_scan_config`, passes `--completion-no-image`/`--completion-no-table`/`--completion-no-equation` CLI flags (inverted, same pattern as scan mode's `--no-image`)
2. **Subprocess** parses CLI args, passes `enable_image/table/equation` to `kng()` constructor → `RAGAnythingConfig`
3. `parser`, `mineru_api_url`, `docling_api_url` use the same `--parser`/`--mineru-api-url`/`--docling-api-url` flags as scan mode

**Upload mode override**: When `has_uploads=True` (file upload Q&A), the server forces `--parser docling` + `--completion-no-image/table/equation` for speed, regardless of `_last_scan_config`. The `--docling-api-url` is still passed from `_last_scan_config` or `kng_instance.docling_api_url`. The `file_paths` mode (referencing existing KnG input_dir files) uses `_last_scan_config` as-is.

#### Scan parameter passing

Scan config (enable_image/table/equation, parser, mineru_api_url, docling_api_url) flows through three layers:

1. **Web UI** → `POST /api/scan/start` body (JSON fields like `enable_image`, `mineru_api_url`)
2. **Server API** (`kng_server_api.py`) → extracts fields, passes as `--no-image`/`--parser`/`--mineru-api-url` CLI flags to `kng_scan.py` subprocess; also sets `MINERU_API_URL`/`DOCLING_API_URL` env vars
3. **Subprocess** (`kng_scan.py`) → parses CLI args, passes to `kng()` constructor → `RAGAnythingConfig`

For completion mode, the same config is passed with `--completion-*` prefixed flags (`--completion-no-image`, `--completion-file-paths`, etc.).

Model config (API keys, base URLs, model names) is NOT passed as CLI args — it goes via env vars in `_get_env_config()`.

#### Skip entity extraction mode

When `skip_entity_extraction` is enabled (via scan config), the processor skips entity extraction/merge and only chunks documents. Set on the `kng` instance as `kng_instance.rag.lightrag.skip_entity_extraction = True` after initialization. The full scan config including this flag is persisted in `_last_scan_config` via `save_status()` and restored on auto-resume.

When `skip_entity_extraction` is true, both the chat completions endpoint and `KngQueryTool` automatically override `mode` to `"naive"` (chunk retrieval) since no knowledge graph exists. This ensures queries return chunk-based results instead of empty KG hits. The ChatPane does not expose a mode selector — it always sends `mode: "hybrid"` and relies on the server auto-override.

### Bot system prompt (SOUL.md)

The bot's custom system prompt is persisted in `kng.bot_system_prompt` (saved to `status.json`) and written to `data_dir/bot_workspace/SOUL.md`. Nanobot's `ContextBuilder._load_bootstrap_files()` reads SOUL.md automatically alongside AGENTS.md on each LLM call, so no nanobot code changes are needed.

- `update_bot_system_prompt(prompt)` — Sets the prompt, calls `save_status()`, writes SOUL.md
- `_write_soul_md()` — Writes SOUL.md, resolving `{{file: path}}` template references via `_resolve_file_refs()` into bot guidance blocks (instructions to use `kng_query_file`/`kng_file_preview` for that file)
- `inject_context_files_to_soul(context_files)` — Temporarily appends referenced file instructions to SOUL.md so the bot's system prompt includes guidance on how to think about and use those files
- `restore_soul_md()` — Restores SOUL.md to the user's original system prompt (called after task completes or on WS disconnect)

API endpoints: `GET /api/bot/system_prompt`, `POST /api/bot/system_prompt`

### Bot file upload

BotPane supports uploading local files for bot Q&A. Uploaded files are processed by nanobot's `extract_documents()` (text from PDF/DOCX/XLSX/PPTX, base64 images for vision) — simpler than KnG's MinerU/Docling pipeline, but fine for conversational Q&A.

**Data flow:**
1. Frontend calls `POST /api/bot/upload` (multipart: `files` + `session_key`) → server saves to `data_dir/bot_workspace/uploads/{session_key}/{timestamp}/`
2. Server returns `{"paths": [abs_path1, ...]}` and registers paths in `_bot_uploads[session_key]`
3. Frontend sends WS JSON with `message` + `media_paths`
4. WS handler passes `media_paths` to `run_bot_task()` → `process_direct(media=media_paths)`
5. After task completes, `_cleanup_uploads()` removes uploaded files
6. On WS disconnect, `_cleanup_session_uploads()` removes all remaining uploads for the session

`run_bot_task()` in `kng.py` accepts `media_paths: list[str] | None` parameter, passed as `media` to `process_direct()`. This is separate from `context_files` (which references existing KnG input_dir files via SOUL.md injection).

### QueryParam passthrough

LightRAG's `QueryParam` dataclass (19 fields) controls retrieval behavior. Key fields passed from both ChatPane and bot tools:

- `mode` — hybrid (default), local, global, naive
- `knowledge_source` — kg, web, both
- `top_k` — Number of top items to retrieve
- `chunk_top_k` — Number of top chunks to retrieve
- `response_type` — "Multiple Paragraphs" (default), "Single Paragraph", "Bullet Points"
- `user_prompt` — Extra instructions injected into the LLM prompt
- `enable_rerank` — Enable result reranking

**ChatPane flow**: Advanced options UI (top_k, response_type, user_prompt) → `POST /chat/completions` body fields → server constructs `QueryParam`

**Bot tool flow**: `kng_query`/`kng_query_file` accept optional parameters (knowledge_source, top_k, response_type, user_prompt, enable_rerank) → `kng.ask_text(**query_param_kwargs)` → RAGAnything forwards `**kwargs` to `QueryParam`

**Completions subprocess flow**: Server extracts QueryParam fields from request → passes as `--completion-top-k`/`--completion-response-type`/`--completion-user-prompt` CLI flags → `kng_scan.py` subprocess builds `QueryParam` in `run_completion()`

### Model config hierarchy

Model parameters use a callback pattern for runtime updates. The server creates `llm_model_func`, `vision_model_func`, `embedding_func` closures that read from CLI args. The `/config/model` endpoint can update these at runtime. Fallback chain: per-model base URL → `KNG_BASE_URL`; per-model API key → `KNG_OPENAI_API_KEY`.

Callbacks return `model`, `api_key`, `base_url` plus `max_tokens` (LLM/VLM) or `max_token_size` (embedding). `GET /config/model` returns masked values for unconfigured params; `user_config_flags` tracks which the user has touched. `POST /config/model/reset` clears these flags.

### Scan config API

`/config/scan` provides a dedicated API for scan configuration, following the same pattern as `/config/model`:

- `GET /config/scan` — Returns current scan config from `_last_scan_config`, falling back to `default_scan_config` (captured from `kng_instance` CLI arg attributes at API creation time) if no scan has been run. No masking (no sensitive values).
- `POST /config/scan` — Partial update: merges provided fields into `_last_scan_config`, calls `save_status()` for persistence. Returns updated config.
- `POST /config/scan/reset` — Resets to `default_scan_config`, calls `save_status()`. Returns reset config.

Unlike model config, scan config IS persisted to `status.json` via `save_status()`. The `/status` endpoint continues to include `scan_config` for backward compatibility. The `is_force` field in `_last_scan_config` is internal (scan-start-specific) and excluded from the `/config/scan` response.

**Runtime attribute sync**: When `_last_scan_config` is updated (via `start_scan()`, `POST /config/scan`, or `POST /config/scan/reset`), the corresponding `kng_instance` attributes (`parser`, `mineru_api_url`, `docling_api_url`) are also synced. This ensures `_get_env_config()` and the completion subprocess path always reflect the latest config, not just the constructor defaults from server startup.

### Parser architecture

#### MinerU (subprocess + HTTP client)

`MineruParser._run_mineru_command()` runs the `mineru` CLI as a subprocess with `Popen`, reads stdout/stderr for real-time progress (regex on `stage: N% |...|` lines), and stores progress in `MineruParser._progress_updates_store` (class-level dict keyed by file path).

MinerU 3.x internally always talks to a `mineru-api` FastAPI server. Without `--api-url`, it auto-spawns a local one on a free port. With `--api-url <url>`, it connects to a remote server. KnG passes `--api-url` when `mineru_api_url` is configured.

When `api_url` (or `mineru_api_url`) is configured, `MineruParser._convert_via_service()` calls `POST /file_parse` via httpx directly, bypassing the CLI subprocess entirely. The response (`md_content`, `content_list` JSON, base64 images) is saved to the same directory structure as CLI mode.

MinerU device selection: `MINERU_DEVICE_MODE` env var (`cpu`/`cuda`/`mps`). If unset, `torch.cuda.is_available()` auto-detects.

#### MinerU progress starvation fallback

When using a remote MinerU API (`--api-url`), stdout may not produce tqdm progress lines. `poll_progress()` detects starvation: if no real updates arrive for 10 seconds (`STARVE_TIMEOUT`), it starts simulating progress (15%→38%) incrementally.

#### Docling (subprocess or HTTP client)

`DoclingParser` handles Office docs (.doc/.docx/.ppt/.pptx/.xls/.xlsx) and HTML. By default runs `docling` CLI via `subprocess.run` twice per file (JSON + markdown output). When `docling_api_url` is configured, `_convert_via_service()` calls `POST /v1/convert/file` via httpx directly (no `DoclingServiceClient` dependency), saves JSON and markdown to the same output paths as subprocess mode, then reuses `_read_output_files()`.

Docling remote API returns HTTP 200 even on business errors (e.g., `"status": "skipped"`, `"status": "failure"` with `"errors"` array). The `_convert_via_service()` method checks the `status` field and raises `RuntimeError` with the error messages if conversion failed or was skipped. Known limitation: Docling Serve does not support old `.doc` format — returns `"File format not allowed"`.

When the synchronous `POST /v1/convert/file` returns HTTP 404 (task result expired after `max_sync_wait`) or 504 (timeout), `_convert_via_service()` falls back to `_convert_via_service_async()` which uses the async task pattern: `POST /v1/convert/file/async` → poll `GET /v1/status/poll/{task_id}` → fetch `GET /v1/result/{task_id}`. The client timeout for the sync call is 600s; the async poll has a 600s overall timeout with 2s intervals.

#### HybridParser

Routes by file extension: Docling formats (.html/.htm/.doc/.docx/.ppt/.pptx/.xls/.xlsx) → DoclingParser, everything else → MineruParser. Both `api_url` and `docling_api_url` kwargs are passed through `**kwargs` to the appropriate parser.

#### Tabular file handling

CSV/TSV/XLSX/XLS files bypass both parsers entirely. `_parse_tabular_file_to_text_blocks()` converts rows directly into text chunks. For tabular files, `split_by_character` is forced to `"\n"` and `split_by_character_only` to `True`.

#### Docling progress simulation

Docling CLI uses `subprocess.run` with `capture_output=True` — no real-time output. `processor.py` creates a `simulate_docling_progress()` async task that gradually increments from 10% to 35% while parsing runs, then reports 100% on completion. This is also used for HybridParser-routed Docling files (detected via `_is_docling_file` flag).

#### Multimodal content filtering

After `separate_content()` splits parsed content into text + multimodal items, `processor.py` filters multimodal items based on `enable_image_processing`/`enable_table_processing`/`enable_equation_processing` config. Disabled types are converted to text (captions, raw text, or HTML) and appended to the text content. This ensures no LLM calls are made for disabled modalities.

### Scan status persistence

`kng.save_status()` writes scan state to `data-dir/kng_status/status.json` atomically (write to `.tmp` then `os.replace()`). Called at: scan start, every 1 second via `periodic_external_callback()`, scan completion/error.

`kng.load_status()` reads this file on startup, restores `last_scan_start_time`, `last_scan_end_time`, `last_scan_error`, and full `ScanProgress` including per-file `FileProgress` objects. `ScanProcessManager.init_from_saved_status()` copies loaded progress into the scan_manager for the `/status` endpoint.

If saved status shows `scanning: true`, the server auto-resumes the scan 2 seconds after startup (via `scan_manager.start_scan()`). The resume is a normal (non-force) scan that relies on LightRAG's document-ID deduplication to skip already-processed files.

### Storage layout

Data is stored under `--data-dir` (default `./data`):
- `kng_storage/` — LightRAG data (JSON KV stores, NanoVectorDB, NetworkX GraphML)
- `kng_status/` — Scan status persistence (`status.json`)
- `bot_workspace/` — Nanobot agent workspace (with `sessions/` subdirectory created at bot init)

`input/` holds files to scan (git-ignored). `models/` holds local MinerU/PDF-Extract-Kit models (git-ignored). `mineru.json` at the project root configures MinerU's LaTeX delimiters and local model paths (points to `models/OpenDataLab/...`).

### Language detection

RAGAnything auto-detects document language before entity extraction, so KG nodes match the source language. Configured via `AUTO_DETECT_LANGUAGE`, `LANGUAGE_DETECTION_METHOD` (auto/langdetect/simple), `DEFAULT_LANGUAGE`. See `LANGUAGE_DETECTION.md` for details.

### Web UI

React 19 + Vite 7 + Ant Design 5 + Tailwind 4 + Less. Graph visualization uses Sigma.js + graphology. State management via Zustand with `zustand/middleware/persist` (localStorage). API spec in `web/openapi_spec.yaml`. Dev server uses base path `/web/`; production build uses `/api/kng/web/` (set via `--base` in build script). Vite path aliases: `@` → `./src`, `@parent` → `../` (project root). SVGs imported as React components via `vite-plugin-svgr`.

#### UI component structure

- `KnowledgeLayout.tsx` — Main layout with split.js resizable panels, four independent drawers (left: SystemStatus + FileList, right: BotPane + ChatPane), `postMessage` integration for Electron webview file selection. Clicking current file in SystemStatus navigates FileList to the file's directory and selects it via `onFileClick` callback. Wires `onNavigateToEntity` (→ `graphStore.setSelectedNode()` with camera animation) and `onNavigateToFile` (→ `selectedFile` state) callbacks to ChatPane.
- `SystemStatus.tsx` — Standalone left drawer: scan status display, progress bars, action buttons. Panel uses `display: flex; flex-direction: column; height: 100%; box-sizing: border-box` with `.panel-content` having `overflow: hidden` (critical: must be `hidden`, not `auto`, for dynamic maxHeight calculations to stay within browser bounds). Layout from top to bottom: status info → overall progress bar (with completed/failed/remaining counts in the header row) → current file (clickable, always visible during scanning, navigates FileList via `onFileClick`) → detailed progress (Ant Design Collapse with dynamic `maxHeight` via `ResizeObserver` + `getBoundingClientRect()` — auto-sizes when short, scrolls when exceeding available space). Displays scan config and model config inline as compact cards (scan mode, parser, image/table/equation tags; LLM/Vision/Embedding model names). Each card has an Edit button that opens the corresponding modal:
  - `ModelConfig.tsx` — LLM/Vision/Embedding model configuration (model name, API key, base URL, max tokens). Settings saved via `POST /api/config/model`. Fetched on mount from `GET /api/config/model`; re-fetched after modal closes.
  - `ScanConfig.tsx` — Parse options (image/table/equation toggles, parser selector, skip entity extraction) + remote service URLs (MinerU/Docling API URL). Settings saved via `POST /api/config/scan`. Fetched on open from `GET /api/config/scan`; includes Save and Reset to Default buttons. Disabled during scanning.
- `ChatPane.tsx` — RAG query pane with `knowledge_source` selector (kg/web/both), streaming responses. Shows inline collapsible "References" section under each assistant message with clickable entities (navigate graph), relationships (navigate graph), and chunks (navigate file preview + chunk editor). Navigation callbacks (`onNavigateToEntity`, `onNavigateToFile`) wired through `KnowledgeLayout.tsx` to `graphStore.setSelectedNode()` and `selectedFile` state. Backend emits `data: {"context": {...}}` as the first SSE event (before text stream) with entities/relationships/chunks/references from `aquery_llm()`. Two file attachment methods: (1) paperclip button uploads local files → `/completions` (temp KB), (2) folder icon button opens `FileSelectorPopover` listing files from `input_dir` → sends `file_paths` to `/completions` (real data_dir KB). The knowledge source selector is hidden when either attachment type is active. Query mode is always `"hybrid"` — server auto-overrides to `"naive"` when `skip_entity_extraction` is true (chunk-only scan). Advanced options (system prompt, top_k, response_type, user_prompt) are in a Modal opened by a ⚙️ settings icon in the header bar (`zIndex={1100}` to stay above drawer panels). HTTP 409 (scan in progress) shows localized error message. SSE error events (`data: [ERROR] ...`) are parsed and displayed inline in the assistant message. User message action buttons use semi-transparent white background (`rgba(255,255,255,0.2)`) to remain visible on the blue bubble.
- `BotPane.tsx` — Bot chat pane with WebSocket communication, tool call display, auto-compaction notifications. Bot system prompt editor is in a Modal opened by a ⚙️ settings icon in the header bar (`zIndex={1100}` to stay above drawer panels), persisted server-side via `GET/POST /api/bot/system_prompt`, written to `SOUL.md` for nanobot auto-loading. `{{file: path}}` template references in system prompt are resolved by `_resolve_file_refs()` into bot guidance blocks. Modal includes a `FileSelectorPopover` (single-select) for inserting `{{file: path}}` at cursor. Per-message file reference via `FileSelectorPopover` (multi-select, sends `context_files` in WS payload — server injects into `SOUL.md` temporarily via `inject_context_files_to_soul()`/`restore_soul_md()`). New session keys are auto-generated as `sdk:{UUID}` via `crypto.randomUUID()` — no manual input needed. Two file attachment methods per message: (1) paperclip button uploads local files via `POST /api/bot/upload` → `media_paths` in WS payload, (2) folder icon opens `FileSelectorPopover` for `context_files` referencing KnG input_dir files.
- `FileSelectorPopover.tsx` — Shared file selector with tree/list toggle. Tree mode: lazy-loaded Ant Design `Tree` with `loadData` for on-expand directory fetching via `apiService.getFiles()`. List mode: BFS-loaded flat list with search. Search works in both modes (tree auto-expands matching nodes). Two modes: `single` (click to select and close) and `multi` (toggle selection with indicators). Used by ChatPane, BotPane system prompt picker, and BotPane per-message reference.
- `FileList.tsx` / `FilePreview.tsx` — File browser (left drawer) and content preview (text, images, PDFs, Office docs). FileList shows scan progress bars per file via `fileProgressMap` (keys are relative paths without leading slash, matching server's `current_file` format, e.g., `"subdir/file.pdf"`). Selected file highlighted with `.selected` CSS class.
- `ChunkEditor.tsx` — Chunk content editor with enable/disable toggle, add/delete operations
- `KnowledgeGraphViewer.tsx` — Sigma.js graph viewer with `GraphControl.tsx` (layout), `GraphSearch.tsx` (label filtering), `EntityEditDialog.tsx`, `RelationEditDialog.tsx`, `PropertiesView.tsx`

#### State management

- `settingsStore.ts` — Zustand + persist middleware. Stores graph viewer settings and theme only. Scan config fields were removed (now server-side via `/config/scan` API).
- `graphStore.ts` — Zustand (no persist). Graph state: selected/focused nodes/edges, rawGraph, sigmaGraph, search engine, node expand/prune, graphDataVersion, reloadTrigger. `moveToSelectedNode` flag consumed by `GraphControl.tsx` for camera animation on programmatic node selection (e.g., from chat entity click).
- `ScanStatusContext.tsx` — React context: 1s polling for scan status via `GET /api/status`, `fileProgressMap` state, exposes `refreshStatus()` for immediate sync after config saves.

#### i18n

Custom i18n system in `web/src/i18n/` with `zh-CN` (default) and `en-US` locales. Uses `t()` function with template parameter interpolation.

#### Progress display

`SystemStatus.tsx` renders progress bars for each scan stage. The panel uses `display: flex; flex-direction: column; height: 100%; box-sizing: border-box` with `.panel-content` having `flex: 1; min-height: 0; overflow: hidden`. The detailed progress Collapse content uses a dynamic `maxHeight` calculated via `ResizeObserver` + `getBoundingClientRect()` — when the Collapse is expanded, `updateDetailMaxHeight()` computes `panelRect.bottom - headerBottom - 32` (32px buffer) and applies it as `maxHeight` with `overflowY: auto` on the content div. This ensures the Collapse auto-sizes when stages are few but scrolls when stages would exceed the browser bottom. A `ResizeObserver` on the panel root recalculates on panel size changes, and a 300ms `setTimeout` handles the Collapse expand animation.

Layout order: overall progress bar (header row includes completed/failed/remaining counts) → current file block (clickable, between overall progress and Collapse) → detailed progress Collapse. Current file progress bar uses a custom 3-row layout (file name + percentage, progress bar, stage name) with `overflowWrap: 'break-word'` for long filenames. `renderProgressBar()` helper used for other stages (parsing cumulative, text insert, multimodal, entity extraction, entity merge with 3 phases, relation merge).

Progress is also shown during `file_paths` completion mode when unprocessed files need scanning (see "Completion scan progress in SystemStatus" above).

#### Overall progress calculation

`overall_progress` in `kng.py` uses a weighted formula: `completed_base_progress` (60% weight for fully-processed files) + `current_file_extra_progress` (fractional progress within the current file's 60% share) + `multimodal_base_progress` (40% weight, aggregated across all files' `multimodal_completed/multimodal_total`). When `processed_files + failed_files >= total_files`, `overall_progress` is set to 100% directly. On scan completion, the `finally` block sets `overall_progress = 100.0` and `save_status()` persists it.

`kng_server_api.py` has a `_scan_completed` flag on `ScanProcessManager` — set when the "complete" callback arrives, reset on scan start. Subsequent "progress" callbacks are ignored after this flag is set, preventing a race condition where late progress updates overwrite 100% back to ~60%.

#### Chat context (references)

The chat completions endpoint uses `aquery_llm()` (not `aquery()`) which returns both `raw_data` (entities, relationships, chunks, references via `convert_to_user_format()`) and `llm_response` (streaming iterator). The server emits `data: {"context": {...}}` as the first SSE event before text chunks. The frontend `ChatPane` already handled `data.context` but the backend never sent it before — now it does.

## Conventions

- `raganything/` and `lightrag/` are forked libraries with local modifications — changes there should be compatible with upstream structure
- Scan progress tracking uses `FileProgress` objects with stages: parsing, text_insert, multimodal, entity_extraction, entity_merge (3 phases), relation_merge
- Force scan (`is_force=True`) resets all LightRAG storage and re-initializes from scratch
- The server binds a socket before creating the app (for the Go service's port allocation pattern)
- Chat completions endpoint is OpenAI-compatible (streaming SSE) for integration with the Desktop app; accepts `knowledge_source` param (kg/web/both)
- `create_api()` returns `(FastAPI, ScanProcessManager)` — not just the app
- `current_file` and `file_progress` keys from the server are relative paths without leading slash (e.g., `"subdir/file.pdf"`, `"file.pdf"`), set by `kng.py`'s `progress_callback` via `Path.relative_to(input_dir_path)`. The web UI must account for this when matching against `file.path` from `apiService.getFiles()` (which has a leading slash, e.g., `"/subdir/file.pdf"`).
- `DocStatus` enum values in `lightrag/base.py` are lowercase (`"processed"`, `"pending"`, etc.) — always compare against lowercase strings, not `"PROCESSED"`
- Scan config values use inverted CLI flags (`--no-image`, `--no-table`, `--no-equation`) — only appended when the feature is disabled
- Node version for web: 20
