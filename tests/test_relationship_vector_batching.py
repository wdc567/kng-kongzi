from contextlib import asynccontextmanager

import numpy as np
import pytest

from lightrag import operate
from lightrag.kg.nano_vector_db_impl import NanoVectorDBStorage
from lightrag.kg.shared_storage import finalize_share_data, initialize_share_data
from lightrag.utils import EmbeddingFunc


def _relationship_records(count: int) -> dict[str, dict]:
    records = {}
    for index in range(count):
        src_id = f"entity-{index:04d}-a"
        tgt_id = f"entity-{index:04d}-b"
        record_id, record = operate._build_relationship_vector_record(
            src_id=src_id,
            tgt_id=tgt_id,
            source_id=f"chunk-{index}",
            keywords="keyword",
            description=f"relation {index}",
            weight=1.0,
            file_path="sample.pdf",
        )
        records[record_id] = record
    return records


def _entity_records(count: int) -> dict[str, dict]:
    records = {}
    for index in range(count):
        entity_name = f"entity-{index:04d}"
        record_id, record = operate._build_entity_vector_record(
            entity_name=entity_name,
            entity_type="TEST",
            source_id=f"chunk-{index}",
            description=f"entity description {index}",
            file_path="sample.pdf",
        )
        records[record_id] = record
    return records


class RecordingRelationshipVDB:
    def __init__(self, fail_multi=False, fail_all=False):
        self.fail_multi = fail_multi
        self.fail_all = fail_all
        self.upsert_calls: list[dict] = []
        self.delete_calls: list[list[str]] = []
        self.stored: dict[str, dict] = {}

    async def delete(self, ids: list[str]):
        self.delete_calls.append(list(ids))
        for record_id in ids:
            self.stored.pop(record_id, None)

    async def upsert(self, data: dict[str, dict]):
        self.upsert_calls.append(dict(data))
        if self.fail_all or (self.fail_multi and len(data) > 1):
            raise RuntimeError("simulated vector write failure")
        self.stored.update(data)


class CurrentGraph:
    async def get_node(self, entity_name):
        return {
            "entity_type": "LATEST",
            "source_id": "latest-chunk",
            "description": f"latest entity {entity_name}",
            "file_path": "latest.pdf",
        }

    async def get_edge(self, src_id, tgt_id):
        return {
            "source_id": "latest-chunk",
            "keywords": "latest-keyword",
            "description": f"latest relation {src_id}-{tgt_id}",
            "weight": 2.0,
            "file_path": "latest.pdf",
        }


@pytest.mark.asyncio
async def test_entity_vectors_are_upserted_in_bounded_batches():
    records = _entity_records(205)
    storage = RecordingRelationshipVDB()

    await operate._upsert_entity_vectors_in_batches(
        storage,
        records,
        batch_size=100,
        retry_delay=0,
    )

    assert [len(call) for call in storage.upsert_calls] == [100, 100, 5]
    assert storage.delete_calls == []
    assert storage.stored == records


@pytest.mark.asyncio
async def test_entity_vector_batch_failure_splits_without_losing_records():
    records = _entity_records(7)
    storage = RecordingRelationshipVDB(fail_multi=True)

    await operate._upsert_entity_vectors_in_batches(
        storage,
        records,
        batch_size=7,
        retry_delay=0,
    )

    assert storage.stored == records
    assert any(len(call) > 1 for call in storage.upsert_calls)
    assert sum(len(call) == 1 for call in storage.upsert_calls) == len(records)


@pytest.mark.asyncio
async def test_relationship_vectors_are_deleted_and_upserted_in_bounded_batches():
    records = _relationship_records(205)
    storage = RecordingRelationshipVDB()

    await operate._upsert_relationship_vectors_in_batches(
        storage,
        records,
        batch_size=100,
        retry_delay=0,
    )

    assert [len(call) for call in storage.upsert_calls] == [100, 100, 5]
    assert [len(call) for call in storage.delete_calls] == [200, 200, 10]
    assert storage.stored == records


@pytest.mark.asyncio
async def test_relationship_vector_batch_failure_splits_without_losing_records():
    records = _relationship_records(7)
    storage = RecordingRelationshipVDB(fail_multi=True)

    await operate._upsert_relationship_vectors_in_batches(
        storage,
        records,
        batch_size=7,
        retry_delay=0,
    )

    assert storage.stored == records
    assert any(len(call) > 1 for call in storage.upsert_calls)
    assert sum(len(call) == 1 for call in storage.upsert_calls) == len(records)


@pytest.mark.asyncio
async def test_relationship_vector_single_record_failure_is_not_hidden():
    records = _relationship_records(1)
    storage = RecordingRelationshipVDB(fail_all=True)

    with pytest.raises(Exception, match="relationship_upsert"):
        await operate._upsert_relationship_vectors_in_batches(
            storage,
            records,
            batch_size=100,
            retry_delay=0,
        )


@pytest.mark.asyncio
async def test_nano_vector_db_receives_one_bulk_upsert_and_uses_embedding_batches(
    tmp_path,
):
    embedding_call_sizes: list[int] = []

    async def embed(texts: list[str], **_kwargs):
        embedding_call_sizes.append(len(texts))
        return np.ones((len(texts), 3), dtype=np.float32)

    initialize_share_data(workers=1)
    storage = NanoVectorDBStorage(
        namespace="relationships",
        workspace="",
        global_config={
            "working_dir": str(tmp_path),
            "embedding_batch_num": 10,
            "vector_db_storage_cls_kwargs": {"cosine_better_than_threshold": 0.1},
        },
        embedding_func=EmbeddingFunc(embedding_dim=3, func=embed),
        meta_fields={
            "content",
            "src_id",
            "tgt_id",
            "source_id",
            "file_path",
        },
    )
    try:
        await storage.initialize()
        records = _relationship_records(25)
        await operate._upsert_relationship_vectors_in_batches(
            storage,
            records,
            batch_size=100,
            retry_delay=0,
        )

        assert sorted(embedding_call_sizes) == [5, 10, 10]
        assert len(await storage.get_all()) == 25
    finally:
        finalize_share_data()


@pytest.mark.asyncio
async def test_merge_flow_flushes_relationship_vectors_after_relation_processing(
    monkeypatch,
):
    storage = RecordingRelationshipVDB()
    entity_storage = RecordingRelationshipVDB()
    events: list[str] = []

    async def fake_merge_node(
        entity_name,
        _entities,
        _graph,
        _entity_vdb,
        _global_config,
        _pipeline_status,
        _pipeline_status_lock,
        _llm_response_cache,
        _entity_chunks_storage,
        entity_vector_data,
    ):
        record_id, record = operate._build_entity_vector_record(
            entity_name=entity_name,
            entity_type="TEST",
            source_id="chunk",
            description="description",
            file_path="sample.pdf",
        )
        entity_vector_data[record_id] = record
        return {"entity_name": entity_name}

    async def fake_merge_edge(
        src_id,
        tgt_id,
        _edges,
        _graph,
        _relationships_vdb,
        _entity_vdb,
        _global_config,
        _pipeline_status,
        _pipeline_status_lock,
        _llm_response_cache,
        _added_entities,
        _relation_chunks_storage,
        _entity_chunks_storage,
        relationship_vector_data,
        entity_vector_data,
    ):
        events.append(f"merged:{src_id}-{tgt_id}")
        record_id, record = operate._build_relationship_vector_record(
            src_id=src_id,
            tgt_id=tgt_id,
            source_id="chunk",
            keywords="keyword",
            description="description",
            weight=1.0,
            file_path="sample.pdf",
        )
        relationship_vector_data[record_id] = record
        entity_record_id, entity_record = operate._build_entity_vector_record(
            entity_name=src_id,
            entity_type="TEST",
            source_id="chunk",
            description="description",
            file_path="sample.pdf",
        )
        entity_vector_data[entity_record_id] = entity_record
        return {"src_id": src_id, "tgt_id": tgt_id}

    @asynccontextmanager
    async def unlocked(*_args, **_kwargs):
        yield

    monkeypatch.setattr(operate, "_merge_nodes_then_upsert", fake_merge_node)
    monkeypatch.setattr(operate, "_merge_edges_then_upsert", fake_merge_edge)
    monkeypatch.setattr(operate, "get_storage_keyed_lock", unlocked)

    original_upsert = storage.upsert

    async def recording_upsert(data):
        assert len(events) == 3
        await original_upsert(data)

    storage.upsert = recording_upsert

    chunk_results = [
        (
            {"seed": [{"source_id": "chunk"}]},
            {
                ("a", "b"): [{}],
                ("c", "d"): [{}],
                ("e", "f"): [{}],
            },
        )
    ]
    status = {"history_messages": []}

    await operate.merge_nodes_and_edges(
        chunk_results=chunk_results,
        knowledge_graph_inst=CurrentGraph(),
        entity_vdb=entity_storage,
        relationships_vdb=storage,
        global_config={
            "llm_model_max_async": 2,
            "entity_vdb_batch_size": 2,
            "relationship_vdb_batch_size": 2,
        },
        pipeline_status=status,
        pipeline_status_lock=__import__("asyncio").Lock(),
    )

    assert [len(call) for call in storage.upsert_calls] == [2, 1]
    assert len(storage.stored) == 3
    assert [len(call) for call in entity_storage.upsert_calls] == [1, 2, 1]
    assert len(entity_storage.stored) == 4
    assert all(
        record["description"].startswith("latest relation")
        for record in storage.stored.values()
    )
    assert all(
        record["content"].splitlines()[1].startswith("latest entity")
        for record in entity_storage.stored.values()
    )
