from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, final

import numpy as np

from lightrag.base import BaseVectorStorage
from lightrag.kg.shared_storage import get_data_init_lock
from lightrag.utils import compute_mdhash_id, logger

try:
    from qdrant_client import QdrantClient, models
except ImportError as exc:  # pragma: no cover - exercised during deployment setup
    raise ImportError(
        "QdrantVectorDBStorage requires qdrant-client. Run `uv sync` first."
    ) from exc


DEFAULT_WORKSPACE = "_"
WORKSPACE_ID_FIELD = "workspace_id"
ID_FIELD = "id"
CREATED_AT_FIELD = "created_at"
ENTITY_PREFIX = "ent-"

# Embedded Qdrant locks its storage directory, so the three LightRAG vector
# namespaces must share one client inside a process. Server-mode clients do not
# need this registry.
_LOCAL_CLIENTS: dict[str, QdrantClient] = {}
_LOCAL_CLIENT_REFS: dict[str, int] = {}


def qdrant_point_id(original_id: str, workspace: str = DEFAULT_WORKSPACE) -> str:
    """Return the deterministic UUID used by both runtime writes and migration."""
    if not original_id:
        raise ValueError("Vector ID must not be empty")
    digest = hashlib.sha256(f"{workspace}{original_id}".encode("utf-8")).digest()
    return uuid.UUID(bytes=digest[:16], version=4).hex


def workspace_filter(workspace: str) -> models.Filter:
    return models.Filter(
        must=[
            models.FieldCondition(
                key=WORKSPACE_ID_FIELD,
                match=models.MatchValue(value=workspace),
            )
        ]
    )


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@final
@dataclass
class QdrantVectorDBStorage(BaseVectorStorage):
    """Qdrant-backed vector storage compatible with this fork's admin APIs.

    Three shared collections are used (entities, relationships, chunks), while
    ``workspace_id`` provides tenant isolation. Original LightRAG IDs remain in
    payloads and deterministic UUIDs are used only as Qdrant point IDs.
    """

    def __post_init__(self) -> None:
        self._validate_embedding_func()
        configured_workspace = os.getenv("QDRANT_WORKSPACE", "").strip()
        self.effective_workspace = (
            configured_workspace or self.workspace or DEFAULT_WORKSPACE
        )
        self.final_namespace = f"lightrag_vdb_{self.namespace}"

        kwargs = self.global_config.get("vector_db_storage_cls_kwargs", {})
        threshold = kwargs.get("cosine_better_than_threshold")
        if threshold is None:
            raise ValueError(
                "cosine_better_than_threshold must be specified in "
                "vector_db_storage_cls_kwargs"
            )
        self.cosine_better_than_threshold = float(threshold)
        self._embedding_batch_size = int(
            self.global_config.get("embedding_batch_num", 32)
        )
        self._upsert_batch_size = max(
            1, int(os.getenv("QDRANT_UPSERT_BATCH_SIZE", "128"))
        )
        self._scroll_batch_size = max(
            1, int(os.getenv("QDRANT_SCROLL_BATCH_SIZE", "1000"))
        )
        self._client: QdrantClient | None = None
        self._local_client_key: str | None = None
        self._initialized = False

    def _require_client(self) -> QdrantClient:
        if self._client is None or not self._initialized:
            raise RuntimeError(
                f"Qdrant storage {self.final_namespace} has not been initialized"
            )
        return self._client

    async def initialize(self) -> None:
        async with get_data_init_lock():
            if self._initialized:
                return

            local_path = os.getenv("QDRANT_PATH", "").strip()
            url = os.getenv("QDRANT_URL", "").strip()
            if not local_path and not url:
                raise ValueError(
                    "QDRANT_URL or QDRANT_PATH is required when "
                    "KNG_VECTOR_STORAGE=QdrantVectorDBStorage"
                )
            if local_path:
                key = os.path.abspath(os.path.expanduser(local_path))
                self._local_client_key = key
                if key not in _LOCAL_CLIENTS:
                    _LOCAL_CLIENTS[key] = QdrantClient(path=key)
                    _LOCAL_CLIENT_REFS[key] = 0
                _LOCAL_CLIENT_REFS[key] += 1
                self._client = _LOCAL_CLIENTS[key]
                logger.warning(
                    "Using embedded Qdrant at %s; this mode is for local "
                    "migration and compatibility testing only",
                    key,
                )
            else:
                self._client = QdrantClient(
                    url=url,
                    api_key=os.getenv("QDRANT_API_KEY") or None,
                    timeout=float(os.getenv("QDRANT_TIMEOUT", "30")),
                )

            client = self._client
            if not client.collection_exists(self.final_namespace):
                client.create_collection(
                    collection_name=self.final_namespace,
                    vectors_config=models.VectorParams(
                        size=self.embedding_func.embedding_dim,
                        distance=models.Distance.COSINE,
                    ),
                )
                logger.info(
                    "Created Qdrant collection %s (dimension=%s, distance=COSINE)",
                    self.final_namespace,
                    self.embedding_func.embedding_dim,
                )
            else:
                self._validate_collection_dimension(client)

            self._ensure_workspace_index(client)
            self._initialized = True
            logger.info(
                "[%s] Qdrant vector storage initialized: %s",
                self.effective_workspace,
                self.final_namespace,
            )

    def _validate_collection_dimension(self, client: QdrantClient) -> None:
        info = client.get_collection(self.final_namespace)
        vectors = info.config.params.vectors
        actual = getattr(vectors, "size", None)
        if actual is None and isinstance(vectors, dict):
            default_vector = vectors.get("") or next(iter(vectors.values()), None)
            actual = getattr(default_vector, "size", None)
        expected = self.embedding_func.embedding_dim
        if actual is not None and int(actual) != int(expected):
            raise ValueError(
                f"Qdrant collection {self.final_namespace} has dimension {actual}, "
                f"but the configured embedding model uses {expected}. "
                "Do not reuse a collection across embedding dimensions."
            )

    def _ensure_workspace_index(self, client: QdrantClient) -> None:
        info = client.get_collection(self.final_namespace)
        if WORKSPACE_ID_FIELD in (info.payload_schema or {}):
            return
        client.create_payload_index(
            collection_name=self.final_namespace,
            field_name=WORKSPACE_ID_FIELD,
            field_schema=models.KeywordIndexParams(
                type=models.KeywordIndexType.KEYWORD,
                is_tenant=True,
            ),
            wait=True,
        )

    async def upsert(self, data: dict[str, dict[str, Any]]) -> None:
        if not data:
            return
        client = self._require_client()
        items = list(data.items())
        contents = [value["content"] for _, value in items]
        embedding_batches = [
            contents[i : i + self._embedding_batch_size]
            for i in range(0, len(contents), self._embedding_batch_size)
        ]
        embeddings = np.concatenate(
            await asyncio.gather(
                *(self.embedding_func(batch) for batch in embedding_batches)
            )
        )
        if len(embeddings) != len(items):
            raise RuntimeError(
                f"Embedding count mismatch: {len(embeddings)} != {len(items)}"
            )

        now = int(time.time())
        for start in range(0, len(items), self._upsert_batch_size):
            points = []
            for index, (original_id, value) in enumerate(
                items[start : start + self._upsert_batch_size], start=start
            ):
                payload = {
                    ID_FIELD: original_id,
                    WORKSPACE_ID_FIELD: self.effective_workspace,
                    CREATED_AT_FIELD: now,
                    **{
                        key: val
                        for key, val in value.items()
                        if key in self.meta_fields
                    },
                }
                points.append(
                    models.PointStruct(
                        id=qdrant_point_id(
                            original_id, workspace=self.effective_workspace
                        ),
                        vector=np.asarray(embeddings[index], dtype=np.float32).tolist(),
                        payload=payload,
                    )
                )
            client.upsert(
                collection_name=self.final_namespace,
                points=points,
                wait=True,
            )

    async def query(
        self,
        query: str,
        top_k: int,
        query_embedding: list[float] | None = None,
    ) -> list[dict[str, Any]]:
        client = self._require_client()
        if query_embedding is None:
            query_embedding = (await self.embedding_func([query], _priority=5))[0]
        search_params = models.SearchParams(
            hnsw_ef=max(1, int(os.getenv("QDRANT_HNSW_EF", "128"))),
            exact=_env_bool("QDRANT_EXACT_SEARCH"),
        )
        response = client.query_points(
            collection_name=self.final_namespace,
            query=np.asarray(query_embedding, dtype=np.float32).tolist(),
            query_filter=workspace_filter(self.effective_workspace),
            limit=top_k,
            score_threshold=self.cosine_better_than_threshold,
            search_params=search_params,
            with_payload=True,
            with_vectors=False,
        )
        return [
            {
                **self._payload_record(point.payload or {}),
                "distance": point.score,
            }
            for point in response.points
        ]

    async def index_done_callback(self) -> bool:
        # Qdrant persists each wait=True upsert before returning.
        return True

    async def delete(self, ids: list[str]) -> None:
        if not ids:
            return
        client = self._require_client()
        client.delete(
            collection_name=self.final_namespace,
            points_selector=models.PointIdsList(
                points=[qdrant_point_id(item, self.effective_workspace) for item in ids]
            ),
            wait=True,
        )

    async def delete_entity(self, entity_name: str) -> None:
        await self.delete([compute_mdhash_id(entity_name, prefix=ENTITY_PREFIX)])

    async def delete_entity_relation(self, entity_name: str) -> None:
        client = self._require_client()
        condition = workspace_filter(self.effective_workspace)
        condition.should = [
            models.FieldCondition(
                key="src_id", match=models.MatchValue(value=entity_name)
            ),
            models.FieldCondition(
                key="tgt_id", match=models.MatchValue(value=entity_name)
            ),
        ]
        offset = None
        while True:
            points, offset = client.scroll(
                collection_name=self.final_namespace,
                scroll_filter=condition,
                limit=self._scroll_batch_size,
                offset=offset,
                with_payload=False,
                with_vectors=False,
            )
            if points:
                client.delete(
                    collection_name=self.final_namespace,
                    points_selector=models.PointIdsList(
                        points=[point.id for point in points]
                    ),
                    wait=True,
                )
            if offset is None:
                break

    def _payload_record(self, payload: dict[str, Any]) -> dict[str, Any]:
        record = dict(payload)
        original_id = record.get(ID_FIELD)
        created_at = record.get(CREATED_AT_FIELD)
        record["__id__"] = original_id
        record["__created_at__"] = created_at
        record["id"] = original_id
        record["created_at"] = created_at
        return record

    async def get_by_id(self, id: str) -> dict[str, Any] | None:
        results = await self.get_by_ids([id])
        return results[0] if results and results[0] is not None else None

    async def get_by_ids(self, ids: list[str]) -> list[dict[str, Any] | None]:
        if not ids:
            return []
        client = self._require_client()
        points = client.retrieve(
            collection_name=self.final_namespace,
            ids=[qdrant_point_id(item, self.effective_workspace) for item in ids],
            with_payload=True,
            with_vectors=False,
        )
        by_id = {
            str(point.payload.get(ID_FIELD)): self._payload_record(point.payload)
            for point in points
            if point.payload
            and point.payload.get(WORKSPACE_ID_FIELD) == self.effective_workspace
            and point.payload.get(ID_FIELD)
        }
        return [by_id.get(str(item)) for item in ids]

    async def get_vectors_by_ids(self, ids: list[str]) -> dict[str, list[float]]:
        if not ids:
            return {}
        client = self._require_client()
        points = client.retrieve(
            collection_name=self.final_namespace,
            ids=[qdrant_point_id(item, self.effective_workspace) for item in ids],
            with_payload=True,
            with_vectors=True,
        )
        return {
            str(point.payload[ID_FIELD]): list(point.vector)
            for point in points
            if point.payload
            and point.payload.get(WORKSPACE_ID_FIELD) == self.effective_workspace
            and point.payload.get(ID_FIELD)
            and isinstance(point.vector, list)
        }

    async def get_all(self) -> list[dict[str, Any]]:
        client = self._require_client()
        records: list[dict[str, Any]] = []
        offset = None
        while True:
            points, offset = client.scroll(
                collection_name=self.final_namespace,
                scroll_filter=workspace_filter(self.effective_workspace),
                limit=self._scroll_batch_size,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            records.extend(
                self._payload_record(point.payload or {}) for point in points
            )
            if offset is None:
                break
        return records

    async def drop(self) -> dict[str, str]:
        try:
            client = self._require_client()
            client.delete(
                collection_name=self.final_namespace,
                points_selector=models.FilterSelector(
                    filter=workspace_filter(self.effective_workspace)
                ),
                wait=True,
            )
            return {"status": "success", "message": "workspace data dropped"}
        except Exception as exc:
            logger.error(
                "[%s] Failed to drop Qdrant workspace data from %s: %s",
                self.effective_workspace,
                self.final_namespace,
                exc,
            )
            return {"status": "error", "message": str(exc)}

    async def finalize(self) -> None:
        if self._local_client_key is not None:
            key = self._local_client_key
            remaining = _LOCAL_CLIENT_REFS.get(key, 1) - 1
            if remaining <= 0:
                client = _LOCAL_CLIENTS.pop(key, None)
                _LOCAL_CLIENT_REFS.pop(key, None)
                if client is not None:
                    client.close()
            else:
                _LOCAL_CLIENT_REFS[key] = remaining
        elif self._client is not None:
            self._client.close()
        self._client = None
        self._local_client_key = None
        self._initialized = False
