import json
from pathlib import Path

import pytest

from kng_app.bm25_index import (
    BM25ChunkIndex,
    ensure_bm25_index,
    rebuild_bm25_index,
    search_bm25_chunks,
    tokenize_bm25,
)


class _TextChunks:
    def __init__(self, file_name: Path, chunks: dict[str, dict]):
        self._file_name = str(file_name)
        self.chunks = chunks
        self.get_all_calls = 0

    async def get_all(self):
        self.get_all_calls += 1
        return dict(self.chunks)

    async def get_by_ids(self, ids):
        return [dict(self.chunks[chunk_id]) for chunk_id in ids]


class _LightRag:
    def __init__(
        self, working_dir: Path, chunks: dict[str, dict], *, write_storage: bool = True
    ):
        self.working_dir = str(working_dir)
        storage_file = working_dir / "kv_store_text_chunks.json"
        if write_storage:
            storage_file.write_text(
                json.dumps(chunks, ensure_ascii=False), encoding="utf-8"
            )
        self.text_chunks = _TextChunks(storage_file, chunks)


def test_chinese_bigrams_and_identifiers_are_tokenized_without_word_dictionary():
    tokens = tokenize_bm25("人事管理办法 KNG-2026/03")

    assert "人事" in tokens
    assert "事管" in tokens
    assert "管理" in tokens
    assert "kng-2026/03" in tokens


def test_bm25_ranks_rare_keyword_material_before_unrelated_chunks():
    index = BM25ChunkIndex.build(
        {
            "personnel": {
                "content": "学校人事管理办法规定了人员聘用与岗位调整流程",
                "file_path": "制度/人事管理办法.pdf",
            },
            "finance": {
                "content": "学校财务管理办法规定了预算和报销流程",
                "file_path": "制度/财务管理办法.pdf",
            },
            "disabled": {
                "content": "人事管理旧制度",
                "file_path": "旧制度.pdf",
                "enabled": False,
            },
        }
    )

    results = index.search_ids("人事管理文件", top_k=10)

    assert results[0][0] == "personnel"
    assert "disabled" not in {chunk_id for chunk_id, _ in results}


def test_bm25_candidate_filter_is_applied_before_top_k():
    index = BM25ChunkIndex.build(
        {
            "outside": {
                "content": "人事管理人事管理人事管理",
                "file_path": "其他/outside.pdf",
            },
            "inside": {
                "content": "人事管理制度",
                "file_path": "选中/inside.pdf",
            },
        }
    )

    results = index.search_ids(
        "人事管理",
        top_k=1,
        candidate_predicate=lambda chunk: chunk["file_path"].startswith("选中/"),
    )

    assert [chunk_id for chunk_id, _ in results] == ["inside"]


@pytest.mark.asyncio
async def test_persisted_index_is_reused_and_returns_full_chunks(tmp_path):
    chunks = {
        "personnel": {
            "content": "人事管理制度和岗位聘用要求",
            "file_path": "人事制度.pdf",
            "enabled": True,
        }
    }
    first = _LightRag(tmp_path, chunks)
    await rebuild_bm25_index(first)
    assert (tmp_path / "bm25_chunks_index.json").exists()

    second = _LightRag(tmp_path, chunks, write_storage=False)
    results = await search_bm25_chunks(second, "岗位聘用", top_k=5)

    assert second.text_chunks.get_all_calls == 0
    assert results[0]["chunk_id"] == "personnel"
    assert results[0]["content"] == chunks["personnel"]["content"]
    assert results[0]["bm25_score"] > 0


@pytest.mark.asyncio
async def test_changed_chunk_storage_rebuilds_stale_index(tmp_path):
    light = _LightRag(
        tmp_path,
        {"old": {"content": "旧的人事规定", "file_path": "old.pdf"}},
    )
    await rebuild_bm25_index(light)

    light.text_chunks.chunks = {
        "new": {"content": "最新招聘管理规定", "file_path": "new.pdf"}
    }
    Path(light.text_chunks._file_name).write_text(
        json.dumps(light.text_chunks.chunks, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    light._kng_bm25_index_cache = None
    refreshed = await ensure_bm25_index(light)

    assert light.text_chunks.get_all_calls == 2
    assert "new" in refreshed.document_lengths
    assert "old" not in refreshed.document_lengths
