"""Persistent BM25 keyword index for LightRAG text chunks.

The index deliberately stores only term postings and document metadata. Chunk
content remains owned by LightRAG's ``text_chunks`` storage and is fetched only
for the winning document IDs.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import Callable


_INDEX_VERSION = 1
_INDEX_FILENAME = "bm25_chunks_index.json"
_TOKEN_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]+(?:[._/-][a-z0-9]+)*",
    re.IGNORECASE,
)


def tokenize_bm25(text: object) -> list[str]:
    """Tokenize Chinese text, Latin words and identifiers without a dictionary.

    Chinese runs use overlapping bigrams so terms such as ``人事管理`` match
    longer prose without depending on whitespace or an external word segmenter.
    A one-character run remains searchable. Latin identifiers and numbers are
    retained as complete normalized tokens.
    """
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(normalized):
        value = match.group(0)
        if "\u3400" <= value[0] <= "\u9fff":
            if len(value) == 1:
                tokens.append(value)
            else:
                tokens.extend(
                    value[index : index + 2] for index in range(len(value) - 1)
                )
        else:
            tokens.append(value)
    return tokens


def _storage_signature(text_chunks_storage) -> str | None:
    file_name = getattr(text_chunks_storage, "_file_name", None)
    if not file_name:
        return None
    try:
        stat = os.stat(file_name)
    except OSError:
        return None
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _index_path(lightrag_instance) -> Path | None:
    working_dir = getattr(lightrag_instance, "working_dir", None)
    if not working_dir:
        return None
    return Path(working_dir) / _INDEX_FILENAME


@dataclass
class BM25ChunkIndex:
    source_signature: str | None
    document_lengths: dict[str, int]
    document_paths: dict[str, str]
    postings: dict[str, list[tuple[str, int]]]
    average_document_length: float

    @classmethod
    def build(
        cls,
        chunks: dict[str, dict],
        *,
        source_signature: str | None = None,
    ) -> "BM25ChunkIndex":
        document_lengths: dict[str, int] = {}
        document_paths: dict[str, str] = {}
        postings: dict[str, list[tuple[str, int]]] = {}

        for chunk_id, chunk in chunks.items():
            if not isinstance(chunk, dict) or chunk.get("enabled", True) is False:
                continue
            tokens = tokenize_bm25(chunk.get("content"))
            if not tokens:
                continue
            normalized_id = str(chunk_id)
            document_lengths[normalized_id] = len(tokens)
            document_paths[normalized_id] = str(chunk.get("file_path") or "")
            for term, frequency in Counter(tokens).items():
                postings.setdefault(term, []).append((normalized_id, frequency))

        average_length = (
            sum(document_lengths.values()) / len(document_lengths)
            if document_lengths
            else 0.0
        )
        return cls(
            source_signature=source_signature,
            document_lengths=document_lengths,
            document_paths=document_paths,
            postings=postings,
            average_document_length=average_length,
        )

    def search_ids(
        self,
        query: object,
        *,
        top_k: int,
        candidate_predicate: Callable[[dict], bool] | None = None,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> list[tuple[str, float]]:
        query_terms = list(dict.fromkeys(tokenize_bm25(query)))
        document_count = len(self.document_lengths)
        if not query_terms or not document_count or self.average_document_length <= 0:
            return []

        scores: dict[str, float] = {}
        for term in query_terms:
            term_postings = self.postings.get(term, [])
            document_frequency = len(term_postings)
            if not document_frequency:
                continue
            inverse_document_frequency = math.log(
                1.0
                + (document_count - document_frequency + 0.5)
                / (document_frequency + 0.5)
            )
            for chunk_id, frequency in term_postings:
                metadata = {
                    "chunk_id": chunk_id,
                    "_id": chunk_id,
                    "id": chunk_id,
                    "file_path": self.document_paths.get(chunk_id, ""),
                }
                if candidate_predicate is not None and not candidate_predicate(
                    metadata
                ):
                    continue
                document_length = self.document_lengths[chunk_id]
                denominator = frequency + k1 * (
                    1.0 - b + b * document_length / self.average_document_length
                )
                scores[chunk_id] = scores.get(chunk_id, 0.0) + (
                    inverse_document_frequency * frequency * (k1 + 1.0) / denominator
                )

        return sorted(scores.items(), key=lambda item: (-item[1], item[0]))[
            : max(1, top_k)
        ]

    def to_dict(self) -> dict:
        return {
            "version": _INDEX_VERSION,
            "source_signature": self.source_signature,
            "document_lengths": self.document_lengths,
            "document_paths": self.document_paths,
            "postings": {
                term: [[chunk_id, frequency] for chunk_id, frequency in values]
                for term, values in self.postings.items()
            },
            "average_document_length": self.average_document_length,
        }

    @classmethod
    def from_dict(cls, value: dict) -> "BM25ChunkIndex":
        if value.get("version") != _INDEX_VERSION:
            raise ValueError("Unsupported BM25 index version")
        return cls(
            source_signature=value.get("source_signature"),
            document_lengths={
                str(chunk_id): int(length)
                for chunk_id, length in value.get("document_lengths", {}).items()
            },
            document_paths={
                str(chunk_id): str(file_path or "")
                for chunk_id, file_path in value.get("document_paths", {}).items()
            },
            postings={
                str(term): [
                    (str(chunk_id), int(frequency)) for chunk_id, frequency in values
                ]
                for term, values in value.get("postings", {}).items()
            },
            average_document_length=float(value.get("average_document_length") or 0.0),
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as file:
                json.dump(
                    self.to_dict(), file, ensure_ascii=False, separators=(",", ":")
                )
            os.replace(temporary_name, path)
        except Exception:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass
            raise

    @classmethod
    def load(cls, path: Path) -> "BM25ChunkIndex":
        with path.open("r", encoding="utf-8") as file:
            return cls.from_dict(json.load(file))


async def rebuild_bm25_index(lightrag_instance) -> BM25ChunkIndex:
    """Rebuild and persist an index from the authoritative text chunk store."""
    text_chunks = getattr(lightrag_instance, "text_chunks", None)
    if text_chunks is None or not hasattr(text_chunks, "get_all"):
        return BM25ChunkIndex.build({})
    chunks = await text_chunks.get_all()
    signature = _storage_signature(text_chunks)
    index = BM25ChunkIndex.build(chunks or {}, source_signature=signature)
    path = _index_path(lightrag_instance)
    if path is not None:
        index.save(path)
    lightrag_instance._kng_bm25_index_cache = index
    return index


async def ensure_bm25_index(lightrag_instance) -> BM25ChunkIndex:
    """Load a fresh persisted index or rebuild it when chunk storage changed."""
    text_chunks = getattr(lightrag_instance, "text_chunks", None)
    if text_chunks is None:
        return BM25ChunkIndex.build({})
    signature = _storage_signature(text_chunks)
    cached = getattr(lightrag_instance, "_kng_bm25_index_cache", None)
    if isinstance(cached, BM25ChunkIndex) and (
        signature is None or cached.source_signature == signature
    ):
        return cached

    lock = getattr(lightrag_instance, "_kng_bm25_index_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        lightrag_instance._kng_bm25_index_lock = lock
    async with lock:
        signature = _storage_signature(text_chunks)
        cached = getattr(lightrag_instance, "_kng_bm25_index_cache", None)
        if isinstance(cached, BM25ChunkIndex) and (
            signature is None or cached.source_signature == signature
        ):
            return cached

        path = _index_path(lightrag_instance)
        if path is not None and path.exists() and signature is not None:
            try:
                persisted = BM25ChunkIndex.load(path)
                if persisted.source_signature == signature:
                    lightrag_instance._kng_bm25_index_cache = persisted
                    return persisted
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        return await rebuild_bm25_index(lightrag_instance)


async def search_bm25_chunks(
    lightrag_instance,
    query: object,
    *,
    top_k: int,
    candidate_predicate: Callable[[dict], bool] | None = None,
) -> list[dict]:
    """Return full chunk records in BM25 rank order."""
    index = await ensure_bm25_index(lightrag_instance)
    ranked_ids = index.search_ids(
        query,
        top_k=max(1, top_k),
        candidate_predicate=candidate_predicate,
    )
    if not ranked_ids:
        return []
    text_chunks = getattr(lightrag_instance, "text_chunks", None)
    if text_chunks is None or not hasattr(text_chunks, "get_by_ids"):
        return []
    chunk_ids = [chunk_id for chunk_id, _ in ranked_ids]
    chunks = await text_chunks.get_by_ids(chunk_ids)
    results: list[dict] = []
    for (chunk_id, score), chunk in zip(ranked_ids, chunks):
        if not isinstance(chunk, dict) or chunk.get("enabled", True) is False:
            continue
        item = dict(chunk)
        item["chunk_id"] = chunk_id
        item["_id"] = chunk_id
        item["id"] = chunk_id
        item["bm25_score"] = score
        results.append(item)
    return results
