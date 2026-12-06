import numpy as np
import pytest
from lightrag.kg import qdrant_impl
from lightrag.kg.shared_storage import finalize_share_data, initialize_share_data
from lightrag.utils import EmbeddingFunc


async def _embed(texts: list[str], **_kwargs):
    vectors = []
    for text in texts:
        lowered = text.lower()
        if "apple" in lowered:
            vectors.append([1.0, 0.0, 0.0])
        elif "banana" in lowered:
            vectors.append([0.0, 1.0, 0.0])
        else:
            vectors.append([0.0, 0.0, 1.0])
    return np.asarray(vectors, dtype=np.float32)


@pytest.mark.asyncio
async def test_qdrant_storage_crud_query_and_compatibility(monkeypatch, tmp_path):
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.setenv("QDRANT_PATH", str(tmp_path / "qdrant"))
    monkeypatch.setenv("QDRANT_WORKSPACE", "test-workspace")
    monkeypatch.setenv("QDRANT_EXACT_SEARCH", "true")

    initialize_share_data(workers=1)
    storage = qdrant_impl.QdrantVectorDBStorage(
        namespace="chunks",
        workspace="",
        global_config={
            "embedding_batch_num": 2,
            "vector_db_storage_cls_kwargs": {"cosine_better_than_threshold": 0.1},
        },
        embedding_func=EmbeddingFunc(embedding_dim=3, func=_embed),
        meta_fields={"content", "file_path", "full_doc_id"},
    )
    try:
        await storage.initialize()
        await storage.upsert(
            {
                "chunk-apple": {
                    "content": "apple evidence",
                    "file_path": "a.pdf",
                    "full_doc_id": "doc-a",
                },
                "chunk-banana": {
                    "content": "banana evidence",
                    "file_path": "b.pdf",
                    "full_doc_id": "doc-b",
                },
            }
        )

        result = await storage.query("apple", top_k=1)
        assert result[0]["id"] == "chunk-apple"
        assert result[0]["__id__"] == "chunk-apple"
        assert result[0]["file_path"] == "a.pdf"

        ordered = await storage.get_by_ids(["chunk-banana", "missing", "chunk-apple"])
        assert [item and item["id"] for item in ordered] == [
            "chunk-banana",
            None,
            "chunk-apple",
        ]

        all_records = await storage.get_all()
        assert {record["__id__"] for record in all_records} == {
            "chunk-apple",
            "chunk-banana",
        }
        vectors = await storage.get_vectors_by_ids(["chunk-apple"])
        assert vectors["chunk-apple"] == pytest.approx([1.0, 0.0, 0.0])

        await storage.delete(["chunk-banana"])
        assert await storage.get_by_id("chunk-banana") is None

        relation_storage = qdrant_impl.QdrantVectorDBStorage(
            namespace="relationships",
            workspace="",
            global_config={
                "embedding_batch_num": 2,
                "vector_db_storage_cls_kwargs": {"cosine_better_than_threshold": 0.1},
            },
            embedding_func=EmbeddingFunc(embedding_dim=3, func=_embed),
            meta_fields={"content", "src_id", "tgt_id", "file_path"},
        )
        await relation_storage.initialize()
        await relation_storage.upsert(
            {
                "rel-1": {
                    "content": "apple relation",
                    "src_id": "APPLE",
                    "tgt_id": "FRUIT",
                    "file_path": "a.pdf",
                },
                "rel-2": {
                    "content": "banana relation",
                    "src_id": "BANANA",
                    "tgt_id": "FRUIT",
                    "file_path": "b.pdf",
                },
            }
        )
        await relation_storage.delete_entity_relation("APPLE")
        assert await relation_storage.get_by_id("rel-1") is None
        assert await relation_storage.get_by_id("rel-2") is not None

        dropped = await storage.drop()
        assert dropped["status"] == "success"
        assert await storage.get_all() == []
        await relation_storage.finalize()
    finally:
        await storage.finalize()
        finalize_share_data()
