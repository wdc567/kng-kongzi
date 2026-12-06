import base64
import json
import zlib

import numpy as np
import pytest
from qdrant_client import QdrantClient

from scripts.migrate_nano_to_qdrant import (
    migrate_namespace,
    point_id,
)


def _compressed_vector(values: list[float]) -> str:
    raw = np.asarray(values, dtype=np.float16).tobytes()
    return base64.b64encode(zlib.compress(raw)).decode("ascii")


def test_migration_reuses_vectors_and_is_idempotent(tmp_path):
    source = tmp_path / "vdb_chunks.json"
    source.write_text(
        json.dumps(
            {
                "embedding_dim": 3,
                "metric": "cosine",
                "data": [
                    {
                        "__id__": "chunk-1",
                        "__created_at__": 123,
                        "content": "original content",
                        "file_path": "source.pdf",
                        "full_doc_id": "doc-1",
                        "vector": _compressed_vector([0.25, 0.5, 0.75]),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    client = QdrantClient(":memory:")

    first = migrate_namespace(
        client=client,
        source=source,
        namespace="chunks",
        workspace="migration-test",
        batch_size=1,
        dry_run=False,
        clear_target_workspace=False,
    )
    second = migrate_namespace(
        client=client,
        source=source,
        namespace="chunks",
        workspace="migration-test",
        batch_size=1,
        dry_run=False,
        clear_target_workspace=False,
    )
    assert first == (1, 1)
    assert second == (1, 1)

    points = client.retrieve(
        "lightrag_vdb_chunks",
        ids=[point_id("chunk-1", "migration-test")],
        with_payload=True,
        with_vectors=True,
    )
    assert points[0].payload["id"] == "chunk-1"
    assert points[0].payload["file_path"] == "source.pdf"
    # Qdrant normalizes vectors stored in a COSINE collection. Their direction,
    # and therefore cosine-search semantics, must remain unchanged.
    expected = np.asarray([0.25, 0.5, 0.75], dtype=np.float32)
    expected /= np.linalg.norm(expected)
    assert points[0].vector == pytest.approx(expected.tolist())


def test_migration_dry_run_does_not_require_qdrant(tmp_path):
    source = tmp_path / "vdb_entities.json"
    source.write_text(
        json.dumps(
            {
                "embedding_dim": 2,
                "data": [
                    {
                        "__id__": "ent-1",
                        "content": "entity",
                        "__vector__": [1.0, 0.0],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert migrate_namespace(
        client=None,
        source=source,
        namespace="entities",
        workspace="_",
        batch_size=128,
        dry_run=True,
        clear_target_workspace=False,
    ) == (1, None)
