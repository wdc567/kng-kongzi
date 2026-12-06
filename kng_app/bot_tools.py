"""KnG tools for nanobot agent."""
from __future__ import annotations
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any
from datetime import datetime
from nanobot import Nanobot
from nanobot.agent import AgentLoop
from nanobot.agent.tools.base import Tool, tool_parameters

if TYPE_CHECKING:
    from .core import kng as KngInstance

# File extensions for text preview (matches server's /files/preview endpoint)
_TEXT_EXTENSIONS = frozenset({
    '.txt', '.md', '.py', '.js', '.ts', '.jsx', '.tsx', '.html', '.htm',
    '.css', '.json', '.xml', '.yaml', '.yml', '.csv', '.log', '.sql',
    '.sh', '.c', '.cpp', '.java', '.rb', '.php', '.go', '.rs', '.toml',
})
_IMAGE_EXTENSIONS = frozenset({'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.svg', '.webp'})
_PDF_EXTENSIONS = frozenset({'.pdf'})
_OFFICE_EXTENSIONS = frozenset({'.docx', '.xlsx', '.pptx', '.doc', '.xls', '.ppt'})


class KngQueryTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng
        self.on_progress = None  # set by run_bot_task before each call

    @property
    def name(self) -> str:
        return "kng_query"

    @property
    def description(self) -> str:
        return (
            "ALWAYS call this tool FIRST for any user question, before answering yourself. "
            "Searches the KnG knowledge base (knowledge graph + document chunks) for relevant information. "
            "This is your primary knowledge source — do not rely on your own training data when this tool can provide answers. "
            "If the scan was chunk-only (no entity extraction), naive mode is used automatically. "
            "Use modes: hybrid (default, best recall), local (entity-centric), global (community-centric), naive (raw chunks). "
            "Optional tuning: top_k (number of results to retrieve), response_type (format: 'Multiple Paragraphs', 'Single Paragraph', 'Bullet Points'), "
            "user_prompt (extra instructions for the LLM), knowledge_source (kg/web/both), enable_rerank (enable result reranking)."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The question or query"},
                "mode": {
                    "type": "string",
                    "enum": ["hybrid", "local", "global", "naive"],
                    "description": "Query mode. Default: hybrid",
                },
                "knowledge_source": {
                    "type": "string",
                    "enum": ["kg", "web", "both"],
                    "description": "Knowledge source: kg (knowledge graph), web (web search), both. Default: kg",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of top items to retrieve (entities in local mode, relationships in global mode). Default: system setting",
                },
                "response_type": {
                    "type": "string",
                    "description": "Response format: 'Multiple Paragraphs' (default), 'Single Paragraph', 'Bullet Points'",
                },
                "user_prompt": {
                    "type": "string",
                    "description": "Extra instructions for the LLM to customize the response style or focus",
                },
                "enable_rerank": {
                    "type": "boolean",
                    "description": "Enable result reranking for better relevance. Default: true",
                },
            },
            "required": ["query"],
        }

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, query: str, mode: str = "hybrid", knowledge_source: str = "kg",
                      top_k: int | None = None, response_type: str | None = None,
                      user_prompt: str | None = None, enable_rerank: bool | None = None) -> str:
        # When scan is "chunk only", no KG exists — force naive (chunk retrieval) mode
        skip_entity = self._kng._last_scan_config.get("skip_entity_extraction", False)
        if skip_entity and mode != "naive":
            mode = "naive"
        # Build query_param_kwargs from non-None optional params
        qp_kwargs: dict[str, Any] = {"knowledge_source": knowledge_source}
        if top_k is not None:
            qp_kwargs["top_k"] = top_k
        if response_type is not None:
            qp_kwargs["response_type"] = response_type
        if user_prompt is not None:
            qp_kwargs["user_prompt"] = user_prompt
        if enable_rerank is not None:
            qp_kwargs["enable_rerank"] = enable_rerank
        result = ""
        async for chunk in self._kng.ask_text(query, mode=mode, **qp_kwargs):
            if chunk:
                result += chunk
                if self.on_progress:
                    await self.on_progress(chunk, tool_hint="kng_stream")
        return result or "No results found."


class KngListFilesTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_list_files"

    @property
    def description(self) -> str:
        return "List files in the KnG input directory."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Subdirectory path (default: root)"},
            },
        }

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, path: str = "/") -> str:
        files = await self._kng.list_files(file_path=path)
        if not files:
            return "No files found."
        return "\n".join(
            f"{'[DIR]' if f.get('type') == 'directory' else '[FILE]'} {f.get('name', '')} ({f.get('path', '')})"
            for f in files
        )


class KngListDocumentsTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_list_documents"

    @property
    def description(self) -> str:
        return "List indexed documents in the knowledge base with their status."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["pending", "processing", "processed", "failed", "preprocessed"],
                    "description": "Filter by status (optional)",
                },
            },
        }

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, status: str | None = None) -> str:
        from lightrag.base import DocStatus
        s = DocStatus(status) if status else None
        docs = await self._kng.get_documents(status=s)
        if not docs:
            return "No documents found."
        lines = []
        for doc_id, doc in docs.items():
            lines.append(f"- {doc.file_path or doc_id} [{doc.status}]")
        return "\n".join(lines)


class KngScanTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_scan"

    @property
    def description(self) -> str:
        return "Trigger a scan to index new or updated files into the knowledge base."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "force": {"type": "boolean", "description": "Force re-index all files"},
            },
        }

    async def execute(self, force: bool = False) -> str:
        if self._kng.scanning:
            return "A scan is already in progress."
        self._kng.scanning = True
        import asyncio
        asyncio.create_task(self._kng.scan(is_force=force))
        return "Scan started in background."


class KngEntityTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_entity"

    @property
    def description(self) -> str:
        return "Create, update, or delete an entity in the knowledge graph."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "update", "delete"]},
                "entity_name": {"type": "string"},
                "entity_type": {"type": "string", "description": "Entity type (for create/update)"},
                "description": {"type": "string", "description": "Entity description (for create/update)"},
            },
            "required": ["action", "entity_name"],
        }

    async def execute(self, action: str, entity_name: str, entity_type: str = "concept", description: str = "") -> str:
        if self._kng.scanning:
            return "Knowledge base changes are disabled while a scan is in progress."
        rag = self._kng.rag.lightrag
        if action == "create":
            await rag.acreate_entity(entity_name, {"entity_type": entity_type, "description": description})
            return f"Entity '{entity_name}' created."
        elif action == "update":
            await rag.aedit_entity(entity_name, {"entity_type": entity_type, "description": description})
            return f"Entity '{entity_name}' updated."
        elif action == "delete":
            await rag.adelete_by_entity(entity_name)
            return f"Entity '{entity_name}' deleted."
        return f"Unknown action: {action}"


class KngRelationTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_relation"

    @property
    def description(self) -> str:
        return "Create, update, or delete a relation between two entities in the knowledge graph."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "update", "delete"]},
                "source": {"type": "string"},
                "target": {"type": "string"},
                "description": {"type": "string"},
                "keywords": {"type": "string"},
                "weight": {"type": "number"},
            },
            "required": ["action", "source", "target"],
        }

    async def execute(self, action: str, source: str, target: str,
                      description: str = "", keywords: str = "", weight: float = 1.0) -> str:
        if self._kng.scanning:
            return "Knowledge base changes are disabled while a scan is in progress."
        rag = self._kng.rag.lightrag
        if action == "create":
            await rag.acreate_relation(source, target, {"description": description, "keywords": keywords, "weight": weight})
            return f"Relation '{source}' -> '{target}' created."
        elif action == "update":
            await rag.aedit_relation(source, target, {"description": description, "keywords": keywords, "weight": weight})
            return f"Relation '{source}' -> '{target}' updated."
        elif action == "delete":
            await rag.adelete_by_relation(source, target)
            return f"Relation '{source}' -> '{target}' deleted."
        return f"Unknown action: {action}"


# ==================== New Tools ====================


class KngStatusTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_status"

    @property
    def description(self) -> str:
        return "Get the current system status and scan progress. Use this to check if a scan is running or the system is ready."

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self) -> str:
        sp = self._kng.scan_progress
        status = "Scanning" if self._kng.scanning else "Idle"
        lines = [f"Status: {status}"]
        if sp.total_files > 0:
            lines.append(f"Progress: {sp.processed_files}/{sp.total_files} files ({sp.overall_progress:.0f}%)")
            if sp.failed_files:
                lines.append(f"Failed: {sp.failed_files}")
            if sp.current_file:
                lines.append(f"Current file: {sp.current_file} ({sp.current_file_stage or 'unknown stage'})")
        if self._kng.last_scan_start_time:
            lines.append(f"Last scan start: {datetime.fromtimestamp(self._kng.last_scan_start_time).strftime('%Y-%m-%d %H:%M:%S')}")
        if self._kng.last_scan_end_time:
            lines.append(f"Last scan end: {datetime.fromtimestamp(self._kng.last_scan_end_time).strftime('%Y-%m-%d %H:%M:%S')}")
        if self._kng.last_scan_error:
            lines.append(f"Last error: {self._kng.last_scan_error}")
        return "\n".join(lines)


class KngScanCancelTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_scan_cancel"

    @property
    def description(self) -> str:
        return "Cancel a running scan."

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    @property
    def read_only(self) -> bool:
        return False

    async def execute(self) -> str:
        if not self._kng.scanning:
            return "No scan is in progress."
        await self._kng.cancel_scan()
        return "Scan cancelled."


class KngFilePreviewTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_file_preview"

    @property
    def description(self) -> str:
        return (
            "Preview a file's content from the KnG input directory. "
            "For text files, returns the content. For binary files (images, PDFs, office docs), returns metadata since they cannot be viewed as text. "
            "Use kng_query or kng_query_file to search indexed content of binary files."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path relative to input directory (e.g., 'docs/report.pdf')",
                },
            },
            "required": ["path"],
        }

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, path: str) -> str:
        full_path = Path(self._kng.input_dir) / path.lstrip("/")
        if not full_path.exists():
            return f"File not found: {path}"
        if full_path.is_dir():
            return f"Path is a directory, not a file: {path}"

        ext = full_path.suffix.lower()
        size = full_path.stat().st_size

        if ext in _TEXT_EXTENSIONS:
            try:
                content = full_path.read_text(encoding="utf-8", errors="replace")
                if len(content) > 10000:
                    content = content[:10000] + f"\n... [truncated, {size} bytes total]"
                return f"[TEXT] {path}\n\n{content}"
            except Exception as e:
                return f"[TEXT] {path}\nError reading file: {e}"
        elif ext in _IMAGE_EXTENSIONS:
            return f"[IMAGE] {path}\nSize: {size} bytes\nThis is an image file. Use kng_query to search its indexed content."
        elif ext in _PDF_EXTENSIONS:
            return f"[PDF] {path}\nSize: {size} bytes\nThis is a PDF document. Use kng_query or kng_query_file to search within it."
        elif ext in _OFFICE_EXTENSIONS:
            return f"[OFFICE] {path}\nSize: {size} bytes\nThis is an office document. Use kng_query or kng_query_file to search within it."
        else:
            return f"[FILE] {path}\nSize: {size} bytes\nUnknown file type '{ext}'. Cannot preview content."


class KngFileManageTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_file_manage"

    @property
    def description(self) -> str:
        return (
            "Manage files in the KnG input directory. "
            "Actions: delete (remove file/directory), mkdir (create directory), "
            "move (move file/directory to destination), copy (copy file/directory), rename (rename file/directory)."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["delete", "mkdir", "move", "copy", "rename"],
                    "description": "File operation to perform",
                },
                "path": {
                    "type": "string",
                    "description": "Target path relative to input directory (for delete, mkdir, rename) or source path (for move, copy)",
                },
                "destination": {
                    "type": "string",
                    "description": "Destination path (for move, copy), relative to input directory",
                },
                "new_name": {
                    "type": "string",
                    "description": "New name for rename operation (just the filename, not the full path)",
                },
            },
            "required": ["action", "path"],
        }

    @property
    def read_only(self) -> bool:
        return False

    def _resolve(self, path: str) -> Path:
        """Resolve a path relative to input_dir, preventing path traversal."""
        resolved = (Path(self._kng.input_dir) / path.lstrip("/")).resolve()
        base = Path(self._kng.input_dir).resolve()
        if not str(resolved).startswith(str(base)):
            raise ValueError(f"Path traversal not allowed: {path}")
        return resolved

    async def execute(self, action: str, path: str,
                      destination: str = "", new_name: str = "") -> str:
        if self._kng.scanning:
            return "File changes are disabled while a scan is in progress."
        try:
            target = self._resolve(path)
        except ValueError as e:
            return str(e)

        if action == "delete":
            if not target.exists():
                return f"Path not found: {path}"
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            return f"Deleted: {path}"

        elif action == "mkdir":
            target.mkdir(parents=True, exist_ok=True)
            return f"Directory created: {path}"

        elif action == "move":
            if not target.exists():
                return f"Source not found: {path}"
            if not destination:
                return "Destination path required for move operation."
            try:
                dst = self._resolve(destination)
            except ValueError as e:
                return str(e)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(target), str(dst))
            return f"Moved: {path} -> {destination}"

        elif action == "copy":
            if not target.exists():
                return f"Source not found: {path}"
            if not destination:
                return "Destination path required for copy operation."
            try:
                dst = self._resolve(destination)
            except ValueError as e:
                return str(e)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if target.is_dir():
                shutil.copytree(str(target), str(dst))
            else:
                shutil.copy2(str(target), str(dst))
            return f"Copied: {path} -> {destination}"

        elif action == "rename":
            if not target.exists():
                return f"Path not found: {path}"
            if not new_name:
                return "New name required for rename operation."
            new_path = target.parent / new_name
            target.rename(new_path)
            return f"Renamed: {path} -> {new_name}"

        return f"Unknown action: {action}"


class KngChunksTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_chunks"

    @property
    def description(self) -> str:
        return (
            "Operate on text chunks in the knowledge base. "
            "Actions: list_file (list chunks for a file), list_entity (list source chunks for an entity), "
            "update (modify chunk content or enabled state), add (create a new chunk), delete (remove a chunk)."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_file", "list_entity", "update", "add", "delete"],
                    "description": "Chunk operation",
                },
                "file_path": {
                    "type": "string",
                    "description": "File path for list_file action (relative to input_dir)",
                },
                "entity_id": {
                    "type": "string",
                    "description": "Entity name for list_entity action",
                },
                "chunk_id": {
                    "type": "string",
                    "description": "Chunk ID for update/delete actions",
                },
                "content": {
                    "type": "string",
                    "description": "Chunk content for update/add actions",
                },
                "enabled": {
                    "type": "boolean",
                    "description": "Enable/disable flag for update action",
                },
            },
            "required": ["action"],
        }

    @property
    def read_only(self) -> bool:
        return False

    async def execute(self, action: str, file_path: str = "",
                      entity_id: str = "", chunk_id: str = "",
                      content: str = "", enabled: bool | None = None) -> str:
        if self._kng.scanning and action in {"update", "add", "delete"}:
            return "Knowledge base changes are disabled while a scan is in progress."
        rag = self._kng.rag.lightrag

        if action == "list_file":
            if not file_path:
                return "file_path is required for list_file action."
            normalized = os.path.normpath(file_path.lstrip("/"))
            chunks_data = rag.text_chunks
            # Read from disk if scan is in progress
            if self._kng.scanning:
                storage_path = os.path.join(rag.working_dir, "kv_store_text_chunks.json")
                if os.path.exists(storage_path):
                    import json
                    with open(storage_path, "r", encoding="utf-8") as f:
                        all_chunks = json.load(f)
                else:
                    all_chunks = {}
            else:
                all_chunks = chunks_data._data if hasattr(chunks_data, '_data') else {}

            results = []
            for cid, chunk in all_chunks.items():
                cp = chunk.get("file_path", "") if isinstance(chunk, dict) else getattr(chunk, "file_path", "")
                if os.path.normpath(cp.lstrip("/")) == normalized:
                    cc = chunk.get("content", "") if isinstance(chunk, dict) else getattr(chunk, "content", "")
                    ce = chunk.get("enabled", True) if isinstance(chunk, dict) else getattr(chunk, "enabled", True)
                    results.append(f"- [{cid[:8]}] {cc[:200]}{'...' if len(cc) > 200 else ''} [enabled={ce}]")
                    if len(results) >= 50:
                        results.append("... (truncated, more chunks available)")
                        break
            if not results:
                return f"No chunks found for file: {file_path}"
            return f"Chunks for {file_path} ({len(results)} shown):\n" + "\n".join(results)

        elif action == "list_entity":
            if not entity_id:
                return "entity_id is required for list_entity action."
            # Find edges connected to this entity, then trace to source chunks
            try:
                graph = rag.chunk_entity_relation_graph
                G = graph._graph if hasattr(graph, '_graph') else None
                if G is None:
                    return "Knowledge graph not available."
                chunk_ids = set()
                for _, _, data in G.edges(entity_id, data=True):
                    source_id = data.get("source_id", "")
                    for sid in source_id.split("<SEP>"):
                        if sid.strip():
                            chunk_ids.add(sid.strip())
                for _, _, data in G.in_edges(entity_id, data=True):
                    source_id = data.get("source_id", "")
                    for sid in source_id.split("<SEP>"):
                        if sid.strip():
                            chunk_ids.add(sid.strip())
                if not chunk_ids:
                    return f"No source chunks found for entity: {entity_id}"
                lines = [f"Source chunks for entity '{entity_id}':"]
                for cid in list(chunk_ids)[:20]:
                    chunk = rag.text_chunks.get_by_id(cid)
                    if chunk:
                        cc = chunk.get("content", "") if isinstance(chunk, dict) else getattr(chunk, "content", "")
                        lines.append(f"- [{cid[:8]}] {cc[:200]}")
                return "\n".join(lines)
            except Exception as e:
                return f"Error listing entity chunks: {e}"

        elif action == "update":
            if not chunk_id:
                return "chunk_id is required for update action."
            chunk = rag.text_chunks.get_by_id(chunk_id)
            if not chunk:
                return f"Chunk not found: {chunk_id}"
            if isinstance(chunk, dict):
                if content:
                    chunk["content"] = content
                if enabled is not None:
                    chunk["enabled"] = enabled
                chunk["updated_at"] = int(datetime.now().timestamp())
                rag.text_chunks.upsert({chunk_id: chunk})
            else:
                if content:
                    chunk.content = content
                if enabled is not None:
                    chunk.enabled = enabled
                rag.text_chunks.upsert({chunk_id: chunk.__dict__ if hasattr(chunk, '__dict__') else chunk})
            await rag._index_done_callback()
            return f"Chunk {chunk_id[:8]} updated."

        elif action == "add":
            if not content:
                return "content is required for add action."
            from lightrag.utils import compute_mdhash_id
            new_id = compute_mdhash_id(content.strip(), prefix="chunk-")
            chunk_data = {
                "content": content,
                "file_path": file_path or "",
                "enabled": True,
                "created_at": int(datetime.now().timestamp()),
            }
            rag.text_chunks.upsert({new_id: chunk_data})
            await rag._index_done_callback()
            return f"Chunk added: {new_id[:8]}"

        elif action == "delete":
            if not chunk_id:
                return "chunk_id is required for delete action."
            rag.text_chunks.delete([chunk_id])
            await rag._index_done_callback()
            return f"Chunk deleted: {chunk_id[:8]}"

        return f"Unknown action: {action}"


class KngGraphTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_graph"

    @property
    def description(self) -> str:
        return (
            "View knowledge graph nodes and edges, optionally filtered by a specific file path. "
            "Use this to explore the structure of the knowledge graph, find connected entities, or understand relationships."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Filter graph by file path (optional, returns full graph if omitted)",
                },
                "label": {
                    "type": "string",
                    "description": "Filter by entity type label (default: '*' for all)",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Max traversal depth (default: 3, max: 10)",
                },
                "max_nodes": {
                    "type": "integer",
                    "description": "Max nodes to return (default: 100, max: 1000)",
                },
            },
        }

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, file_path: str = "", label: str = "*",
                      max_depth: int = 3, max_nodes: int = 100) -> str:
        try:
            result = self._kng.rag.lightrag.chunk_entity_relation_graph.get_knowledge_graph(
                node_label=label,
                max_depth=min(max_depth, 10),
                max_nodes=min(max_nodes, 1000),
                file_path_filter=file_path or None,
            )
        except Exception as e:
            return f"Error retrieving knowledge graph: {e}"

        nodes = result.get("nodes", [])
        edges = result.get("edges", [])
        is_truncated = result.get("is_truncated", False)

        lines = [f"Knowledge Graph ({len(nodes)} nodes, {len(edges)} edges"
                 + (", truncated" if is_truncated else "") + ")"]
        if file_path:
            lines[0] += f" [filtered by: {file_path}]"

        # Nodes
        lines.append("\nNodes:")
        for n in nodes[:50]:
            props = n.get("properties", {})
            desc = str(props.get("description", ""))[:100]
            labels = n.get("labels", [])
            label_str = ",".join(labels) if labels else ""
            lines.append(f"- {n.get('id', '?')} [{label_str}] {desc}")

        # Edges
        lines.append("\nEdges:")
        for e in edges[:50]:
            props = e.get("properties", {})
            desc = str(props.get("description", ""))[:80]
            lines.append(f"- {e.get('source', '?')} -> {e.get('target', '?')} [{e.get('type', '')}] {desc}")

        return "\n".join(lines)


class KngConfigTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_config"

    @property
    def description(self) -> str:
        return (
            "View and update KnG configuration. "
            "Actions: get_model (view model config), get_scan (view scan config), "
            "update_model (change model settings), update_scan (change scan settings), "
            "reset_model (reset model config to defaults), reset_scan (reset scan config to defaults)."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get_model", "get_scan", "update_model", "update_scan", "reset_model", "reset_scan"],
                    "description": "Config operation",
                },
                "model_type": {
                    "type": "string",
                    "enum": ["llm", "vision", "embedding"],
                    "description": "Model type for model config operations",
                },
                "updates": {
                    "type": "object",
                    "description": "Fields to update (for update_model/update_scan). Keys depend on type.",
                },
            },
            "required": ["action"],
        }

    @property
    def read_only(self) -> bool:
        return False

    def _mask_key(self, key: str | None) -> str:
        if not key:
            return "(not set)"
        if len(key) <= 8:
            return key[:2] + "****"
        return key[:4] + "****" + key[-4:]

    async def execute(self, action: str, model_type: str = "",
                      updates: dict | None = None) -> str:
        if action == "get_model":
            llm = self._kng._get_llm_model_params()
            vision = self._kng._get_vision_model_params()
            embed = self._kng._get_embedding_params()
            lines = ["Model Configuration:"]
            lines.append(f"  LLM: model={llm.get('model')}, base_url={llm.get('base_url')}, api_key={self._mask_key(llm.get('api_key'))}, max_tokens={llm.get('max_tokens')}")
            lines.append(f"  Vision: model={vision.get('model')}, base_url={vision.get('base_url')}, api_key={self._mask_key(vision.get('api_key'))}, max_tokens={vision.get('max_tokens')}")
            lines.append(f"  Embedding: model={embed.get('model')}, base_url={embed.get('base_url')}, api_key={self._mask_key(embed.get('api_key'))}, max_token_size={embed.get('max_token_size')}")
            return "\n".join(lines)

        elif action == "get_scan":
            cfg = self._kng._last_scan_config
            if not cfg:
                return "No scan config found (use defaults)."
            lines = ["Scan Configuration:"]
            lines.append(f"  enable_image: {cfg.get('enable_image', True)}")
            lines.append(f"  enable_table: {cfg.get('enable_table', True)}")
            lines.append(f"  enable_equation: {cfg.get('enable_equation', True)}")
            lines.append(f"  parser: {cfg.get('parser', 'hybrid')}")
            lines.append(f"  skip_entity_extraction: {cfg.get('skip_entity_extraction', False)}")
            lines.append(f"  mineru_api_url: {cfg.get('mineru_api_url', '(not set)')}")
            lines.append(f"  docling_api_url: {cfg.get('docling_api_url', '(not set)')}")
            return "\n".join(lines)

        elif action == "update_model":
            if not updates:
                return "updates dict is required for update_model action."
            # Apply model updates through the server API mechanism
            # The actual model config is managed via callback functions set during server init
            return "Model config updates should be done through the web UI /config/model endpoint for safety. Use get_model to view current config."

        elif action == "update_scan":
            if not updates:
                return "updates dict is required for update_scan action."
            cfg = self._kng._last_scan_config
            for key, value in updates.items():
                if key in ("enable_image", "enable_table", "enable_equation", "parser",
                           "skip_entity_extraction", "mineru_api_url", "docling_api_url"):
                    cfg[key] = value
            self._kng.save_status()
            return f"Scan config updated: {updates}"

        elif action == "reset_model":
            return "Model config reset should be done through the web UI /config/model/reset endpoint for safety."

        elif action == "reset_scan":
            self._kng._last_scan_config = {}
            self._kng.save_status()
            return "Scan config reset to defaults."

        return f"Unknown action: {action}"


class KngQueryFileTool(Tool):
    def __init__(self, kng: KngInstance):
        self._kng = kng

    @property
    def name(self) -> str:
        return "kng_query_file"

    @property
    def description(self) -> str:
        return (
            "Search the knowledge base scoped to a specific file. "
            "Returns indexed chunks and entities from that file only. "
            "Use this when the user asks about a specific document or references a particular file. "
            "If the file has not been indexed yet, it will be automatically processed first. "
            "Optional tuning: top_k, response_type, user_prompt, enable_rerank."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The question or query"},
                "file_path": {
                    "type": "string",
                    "description": "File path to scope the query to (relative to input_dir)",
                },
                "mode": {
                    "type": "string",
                    "enum": ["hybrid", "local", "global", "naive"],
                    "description": "Query mode. Default: hybrid",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of top items to retrieve. Default: system setting",
                },
                "response_type": {
                    "type": "string",
                    "description": "Response format: 'Multiple Paragraphs' (default), 'Single Paragraph', 'Bullet Points'",
                },
                "user_prompt": {
                    "type": "string",
                    "description": "Extra instructions for the LLM to customize the response style",
                },
                "enable_rerank": {
                    "type": "boolean",
                    "description": "Enable result reranking. Default: true",
                },
            },
            "required": ["query", "file_path"],
        }

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, query: str, file_path: str, mode: str = "hybrid",
                      top_k: int | None = None, response_type: str | None = None,
                      user_prompt: str | None = None, enable_rerank: bool | None = None) -> str:
        # When scan is "chunk only", force naive mode
        skip_entity = self._kng._last_scan_config.get("skip_entity_extraction", False)
        if skip_entity and mode != "naive":
            mode = "naive"

        # Check if the file has been processed; if not, process it first
        normalized = os.path.normpath(file_path.lstrip("/"))
        needs_processing = False
        try:
            if self._kng.rag and self._kng.rag.lightrag.doc_status:
                doc = await self._kng.rag.lightrag.doc_status.get_doc_by_file_path(normalized)
                if doc is None or doc.get("status") != "processed":
                    needs_processing = True
        except Exception:
            # If doc_status check fails, proceed to query anyway
            pass

        if needs_processing:
            if self._kng.scanning:
                return f"File '{file_path}' has not been indexed yet. A scan is currently in progress — please wait for it to finish and try again."
            full_path = Path(self._kng.input_dir) / normalized
            if not full_path.exists():
                return f"File not found: {file_path}"
            try:
                await self._kng.rag.process_document_complete_lightrag_api(str(full_path))
            except Exception as e:
                return f"Error processing file '{file_path}': {e}"

        try:
            from lightrag import QueryParam
            qp_kwargs: dict[str, Any] = {"mode": mode}
            if top_k is not None:
                qp_kwargs["top_k"] = top_k
            if response_type is not None:
                qp_kwargs["response_type"] = response_type
            if user_prompt is not None:
                qp_kwargs["user_prompt"] = user_prompt
            if enable_rerank is not None:
                qp_kwargs["enable_rerank"] = enable_rerank
            qp_kwargs["excluded_file_paths"] = self._kng.get_ignored_xlsx_file_paths()
            param = QueryParam(**qp_kwargs)
            retrieval_query = await self._kng.rewrite_query(query)
            if retrieval_query != query.strip():
                param.original_query = query
            result = await self._kng.rag.lightrag.aquery_data(
                retrieval_query, param=param
            )
        except Exception as e:
            return f"Error querying knowledge base: {e}"

        if result.get("status") != "success":
            return "No results found."

        data = result.get("data", {})

        # Filter chunks by file_path
        filtered_chunks = []
        for c in data.get("chunks", []):
            cp = c.get("file_path", "")
            if os.path.normpath(cp.lstrip("/")) == normalized:
                filtered_chunks.append(c)

        # Filter entities by file_path
        filtered_entities = []
        for e in data.get("entities", []):
            ep = e.get("file_path", "")
            # Entity file_path may contain <SEP> for multiple files
            paths = [os.path.normpath(p.strip().lstrip("/")) for p in ep.split("<SEP>") if p.strip()]
            if normalized in paths:
                filtered_entities.append(e)

        if not filtered_chunks and not filtered_entities:
            return f"No results found for file '{file_path}'."

        parts = []
        if filtered_entities:
            parts.append(f"Entities ({len(filtered_entities)}):")
            for e in filtered_entities[:20]:
                desc = (e.get("description") or "")[:100]
                parts.append(f"- {e.get('entity_name', '?')} ({e.get('entity_type', '')}): {desc}")
        if filtered_chunks:
            parts.append(f"Chunks ({len(filtered_chunks)}):")
            for c in filtered_chunks[:20]:
                cc = (c.get("content") or "")[:300]
                parts.append(f"- {cc}")

        return "\n".join(parts)


def register_kng_tools(loop: AgentLoop, kng: KngInstance) -> None:
    """Register all KnG tools into the AgentLoop."""
    # Original 6 tools
    loop.tools.register(KngQueryTool(kng))
    loop.tools.register(KngListFilesTool(kng))
    loop.tools.register(KngListDocumentsTool(kng))
    loop.tools.register(KngScanTool(kng))
    loop.tools.register(KngEntityTool(kng))
    loop.tools.register(KngRelationTool(kng))
    # New 8 tools
    loop.tools.register(KngStatusTool(kng))
    loop.tools.register(KngScanCancelTool(kng))
    loop.tools.register(KngFilePreviewTool(kng))
    loop.tools.register(KngFileManageTool(kng))
    loop.tools.register(KngChunksTool(kng))
    loop.tools.register(KngGraphTool(kng))
    loop.tools.register(KngConfigTool(kng))
    loop.tools.register(KngQueryFileTool(kng))
