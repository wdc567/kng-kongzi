#!/usr/bin/env python3
"""Migrate LightRAG NanoVectorDB JSON files to Qdrant without re-embedding.

The operation is idempotent: point IDs are deterministic, so rerunning the
script overwrites the same points. Source JSON files are opened read-only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import sys
import uuid
import zlib
from pathlib import Path
from typing import Any, Iterator

import ijson
import numpy as np
from qdrant_client import QdrantClient, models


NAMESPACES = ("entities", "relationships", "chunks")
DEFAULT_WORKSPACE = "_"
WORKSPACE_ID_FIELD = "workspace_id"


def point_id(original_id: str, workspace: str) -> str:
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


def read_embedding_dim(source: Path) -> int:
    with source.open("rb") as handle:
        value = next(ijson.items(handle, "embedding_dim"), None)
    if value is None:
        raise ValueError(f"Missing embedding_dim in {source}")
    return int(value)


def iter_records(source: Path) -> Iterator[dict[str, Any]]:
    with source.open("rb") as handle:
        yield from ijson.items(handle, "data.item")


def decode_vector(record: dict[str, Any], expected_dim: int) -> list[float]:
    encoded = record.get("vector")
    if isinstance(encoded, str) and encoded:
        raw = zlib.decompress(base64.b64decode(encoded))
        vector = np.frombuffer(raw, dtype=np.float16).astype(np.float32)
    else:
        stored = record.get("__vector__")
        if not isinstance(stored, list):
            raise ValueError("record has neither compressed vector nor __vector__ list")
        vector = np.asarray(stored, dtype=np.float32)

    if vector.ndim != 1 or len(vector) != expected_dim:
        raise ValueError(
            f"vector dimension mismatch: expected {expected_dim}, got {vector.shape}"
        )
    if not np.isfinite(vector).all():
        raise ValueError("vector contains NaN or infinity")
    return vector.tolist()


def payload_from_nano(record: dict[str, Any], workspace: str) -> dict[str, Any]:
    original_id = record.get("__id__") or record.get("id")
    if not original_id:
        raise ValueError("record is missing __id__")
    created_at = record.get("__created_at__", record.get("created_at"))
    payload = {
        key: value
        for key, value in record.items()
        if key not in {"__id__", "__created_at__", "__vector__", "vector"}
        and not key.startswith("__")
    }
    payload.update(
        {
            "id": str(original_id),
            WORKSPACE_ID_FIELD: workspace,
            "created_at": created_at,
        }
    )
    return payload


def ensure_collection(
    client: QdrantClient, collection: str, embedding_dim: int
) -> None:
    if not client.collection_exists(collection):
        client.create_collection(
            collection_name=collection,
            vectors_config=models.VectorParams(
                size=embedding_dim, distance=models.Distance.COSINE
            ),
        )
        print(f"CREATE {collection}: dimension={embedding_dim}, distance=COSINE")
    else:
        info = client.get_collection(collection)
        vectors = info.config.params.vectors
        existing_dim = getattr(vectors, "size", None)
        if existing_dim is None or int(existing_dim) != embedding_dim:
            raise RuntimeError(
                f"{collection} dimension is {existing_dim}, expected {embedding_dim}"
            )

    info = client.get_collection(collection)
    if WORKSPACE_ID_FIELD not in (info.payload_schema or {}):
        client.create_payload_index(
            collection_name=collection,
            field_name=WORKSPACE_ID_FIELD,
            field_schema=models.KeywordIndexParams(
                type=models.KeywordIndexType.KEYWORD,
                is_tenant=True,
            ),
            wait=True,
        )


def flush_batch(
    client: QdrantClient,
    collection: str,
    records: list[dict[str, Any]],
    vectors: list[list[float]],
    workspace: str,
) -> None:
    client.upsert(
        collection_name=collection,
        points=[
            models.PointStruct(
                id=point_id(record["id"], workspace),
                vector=vector,
                payload=record,
            )
            for record, vector in zip(records, vectors, strict=True)
        ],
        wait=True,
    )


def migrate_namespace(
    client: QdrantClient | None,
    source: Path,
    namespace: str,
    workspace: str,
    batch_size: int,
    dry_run: bool,
    clear_target_workspace: bool,
) -> tuple[int, int | None]:
    embedding_dim = read_embedding_dim(source)
    collection = f"lightrag_vdb_{namespace}"
    if not dry_run:
        assert client is not None
        ensure_collection(client, collection, embedding_dim)
        if clear_target_workspace:
            client.delete(
                collection_name=collection,
                points_selector=models.FilterSelector(
                    filter=workspace_filter(workspace)
                ),
                wait=True,
            )
            print(f"CLEAR  {collection}: workspace={workspace}")

    payload_batch: list[dict[str, Any]] = []
    vector_batch: list[list[float]] = []
    source_count = 0
    for record in iter_records(source):
        try:
            vector = decode_vector(record, embedding_dim)
            payload = payload_from_nano(record, workspace)
        except Exception as exc:
            raise RuntimeError(
                f"Invalid record #{source_count + 1} in {source}: {exc}"
            ) from exc

        source_count += 1
        if not dry_run:
            payload_batch.append(payload)
            vector_batch.append(vector)
            if len(payload_batch) >= batch_size:
                flush_batch(
                    client,
                    collection,
                    payload_batch,
                    vector_batch,
                    workspace,
                )
                payload_batch.clear()
                vector_batch.clear()
                print(f"WRITE  {collection}: {source_count} records", flush=True)

    if not dry_run and payload_batch:
        flush_batch(
            client, collection, payload_batch, vector_batch, workspace  # type: ignore[arg-type]
        )

    target_count = None
    if not dry_run:
        assert client is not None
        target_count = client.count(
            collection_name=collection,
            count_filter=workspace_filter(workspace),
            exact=True,
        ).count
    return source_count, target_count


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Migrate NanoVectorDB vectors into Qdrant without re-embedding"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        required=True,
        help="KnG data directory (the directory containing kng_storage)",
    )
    parser.add_argument(
        "--qdrant-url", default=os.getenv("QDRANT_URL", "http://127.0.0.1:6333")
    )
    parser.add_argument(
        "--qdrant-path",
        type=Path,
        default=Path(os.environ["QDRANT_PATH"]) if os.getenv("QDRANT_PATH") else None,
        help="Embedded local Qdrant directory; takes precedence over --qdrant-url",
    )
    parser.add_argument("--api-key", default=os.getenv("QDRANT_API_KEY") or None)
    parser.add_argument(
        "--workspace", default=os.getenv("QDRANT_WORKSPACE", DEFAULT_WORKSPACE)
    )
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read and validate all source vectors without writing to Qdrant",
    )
    parser.add_argument(
        "--clear-target-workspace",
        action="store_true",
        help="Delete this workspace's existing Qdrant points before migration",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.batch_size < 1:
        raise SystemExit("--batch-size must be at least 1")
    if not args.workspace.strip():
        raise SystemExit("--workspace must not be empty")

    storage_dir = args.data_dir.resolve() / "kng_storage"
    sources = {
        namespace: storage_dir / f"vdb_{namespace}.json" for namespace in NAMESPACES
    }
    missing = [str(path) for path in sources.values() if not path.is_file()]
    if missing:
        raise SystemExit("Missing source files:\n  " + "\n  ".join(missing))

    print(f"SOURCE {storage_dir}")
    target = (
        str(args.qdrant_path.resolve())
        if args.qdrant_path is not None
        else args.qdrant_url
    )
    target_mode = "embedded path" if args.qdrant_path is not None else "server URL"
    print(f"TARGET {target} ({target_mode}) workspace={args.workspace}")
    if args.dry_run:
        print("MODE   dry-run (Qdrant will not be modified)")
    elif args.clear_target_workspace:
        print("MODE   clear target workspace, then migrate")
    else:
        print("MODE   idempotent upsert")

    client = None
    if not args.dry_run:
        if args.qdrant_path is not None:
            args.qdrant_path.parent.mkdir(parents=True, exist_ok=True)
            client = QdrantClient(path=str(args.qdrant_path.resolve()))
        else:
            client = QdrantClient(
                url=args.qdrant_url,
                api_key=args.api_key,
                timeout=60,
            )
        client.get_collections()  # Fail before writing if the endpoint is unreachable.

    failed = False
    try:
        for namespace, source in sources.items():
            source_count, target_count = migrate_namespace(
                client=client,
                source=source,
                namespace=namespace,
                workspace=args.workspace,
                batch_size=args.batch_size,
                dry_run=args.dry_run,
                clear_target_workspace=args.clear_target_workspace,
            )
            if args.dry_run:
                print(f"VALID  {namespace}: source={source_count}")
            else:
                matches = source_count == target_count
                status = "OK" if matches else "MISMATCH"
                print(
                    f"{status:8} {namespace}: source={source_count}, "
                    f"qdrant={target_count}"
                )
                failed = failed or not matches
    finally:
        if client is not None:
            client.close()

    if failed:
        print(
            "Verification failed. Keep KNG_VECTOR_STORAGE=NanoVectorDBStorage "
            "and investigate before cutover.",
            file=sys.stderr,
        )
        return 2
    print("Migration verification passed." if not args.dry_run else "Dry-run passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
