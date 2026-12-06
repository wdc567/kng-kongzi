from types import SimpleNamespace
import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lightrag.base import QueryParam
from lightrag.kg.json_doc_status_impl import JsonDocStatusStorage
from lightrag.kg import shared_storage
from lightrag.lightrag import _resolve_document_chunk_ids
from lightrag.operate import web_query
from lightrag.prompt import PROMPTS
from lightrag.utils import (
    compute_chunk_id,
    deduplicate_and_diversify_chunks,
    process_chunks_unified,
)
from kng import ScanProgress
from query_rewrite import QueryRewriteResult
from kng_scan import (
    _find_exact_completion_chunks,
    _fuse_completion_chunks,
    _parse_completion_expanded_queries,
)
from kng_server_api import (
    ScanProcessManager,
    _get_internal_callback_base_url,
    _infer_indicator_code_maps,
    _merge_expanded_query_data,
    _parse_expanded_queries,
    _preserve_baseline_chunks,
    _route_chat_retrieval,
    _strip_model_thinking,
    _strip_thinking_from_messages,
    create_api,
)
from raganything.batch import (
    BatchMixin,
    _deduplicate_files_by_name,
    _is_document_storage_healthy,
)
from raganything.processor import ProcessorMixin
from retrieval_utils import (
    attach_chunk_references,
    filter_retrieval_data_by_school_scope,
    infer_school_scopes_from_question,
    is_retrieval_free_chat,
    parse_retrieval_route,
    sanitize_retrieval_data,
    select_exact_chunks,
)


@pytest.mark.parametrize(
    "message",
    [
        "你好",
        "你是谁？",
        "你叫什么名字",
        "请介绍一下你自己",
        "你能做什么？",
        "这个系统支持哪些功能",
        "How do I use you?",
        "谢谢",
    ],
)
def test_retrieval_free_chat_accepts_only_obvious_conversation(message):
    assert is_retrieval_free_chat(message)


@pytest.mark.parametrize(
    "message",
    [
        "你好，请介绍学校的内部治理制度",
        "你能做什么来改善师资培训？",
        "报告中的系统功能是什么？",
        "谁是项目负责人？",
        "内部治理体系日益健全",
    ],
)
def test_retrieval_free_chat_keeps_knowledge_questions_on_retrieval_path(message):
    assert not is_retrieval_free_chat(message)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ('{"route":"direct"}', "direct"),
        ('```json\n{"route":"retrieve"}\n```', "retrieve"),
        ("DIRECT", "direct"),
        ("I think direct is appropriate", "retrieve"),
        ("", "retrieve"),
    ],
)
def test_parse_retrieval_route_is_conservative(response, expected):
    assert parse_retrieval_route(response) == expected


@pytest.mark.asyncio
async def test_retrieval_router_retrieves_everything_outside_small_talk_allowlist():
    model = AsyncMock(return_value='{"route":"direct"}')

    route = await _route_chat_retrieval(
        "请帮我把这句话翻译成英文",
        knowledge_source="both",
        retrieval_mode="expanded",
        model_func=model,
    )

    assert route == "retrieve"
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_retrieval_router_skips_only_obvious_small_talk():
    model = AsyncMock()

    route = await _route_chat_retrieval(
        "你好",
        knowledge_source="kg",
        retrieval_mode="semantic",
        model_func=model,
    )

    assert route == "direct"
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_retrieval_router_does_not_call_model_for_knowledge_question():
    model = AsyncMock(side_effect=RuntimeError("router unavailable"))

    route = await _route_chat_retrieval(
        "总结学校内部治理制度",
        knowledge_source="kg",
        retrieval_mode="semantic",
        model_func=model,
    )

    assert route == "retrieve"
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_retrieval_router_is_stable_for_same_request():
    model = AsyncMock(side_effect=['{"route":"retrieve"}', '{"route":"direct"}'])

    first = await _route_chat_retrieval(
        "米兰国立大学孔子学院",
        knowledge_source="kg",
        retrieval_mode="semantic",
        model_func=model,
    )
    second = await _route_chat_retrieval(
        "  米兰国立大学孔子学院  ",
        knowledge_source="kg",
        retrieval_mode="semantic",
        model_func=model,
    )

    assert first == second == "retrieve"
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_query_returns_structured_references_without_local_stores():
    captured = {}

    async def fake_model(
        prompt,
        system_prompt=None,
        history_messages=None,
        stream=False,
        **kwargs,
    ):
        captured["prompt"] = prompt
        captured["system_prompt"] = system_prompt
        return "联网回答 [1]"

    references = [
        {
            "reference_id": "1",
            "type": "web",
            "title": "示例网页",
            "url": "https://example.com/article",
            "snippet": "网页摘要",
            "source": "Baidu",
        }
    ]
    with patch(
        "lightrag.operate.web_search_with_references",
        return_value=("[Network Source 1]\nTitle: 示例网页", references),
    ):
        result = await web_query(
            "联网问题",
            QueryParam(
                mode="naive",
                knowledge_source="web",
                stream=False,
            ),
            {"llm_model_func": fake_model},
        )

    assert result.content == "联网回答 [1]"
    assert result.raw_data["data"]["entities"] == []
    assert result.raw_data["data"]["chunks"] == []
    assert result.raw_data["data"]["references"] == references
    assert "Network Source 1" in captured["system_prompt"]
    assert "exclusively from the web search results" in captured["system_prompt"]


@pytest.mark.asyncio
async def test_failed_status_update_preserves_chunk_ownership():
    with TemporaryDirectory() as temp_dir:
        storage = JsonDocStatusStorage(
            namespace="doc_status",
            workspace="",
            global_config={"working_dir": temp_dir},
            embedding_func=None,
        )
        storage._storage_lock = asyncio.Lock()
        storage._data = {
            "doc-1": {
                "status": "processing",
                "chunks_list": ["chunk-1", "chunk-2"],
                "chunks_count": 2,
            }
        }
        storage.index_done_callback = AsyncMock()

        with patch(
            "lightrag.kg.json_doc_status_impl.set_all_update_flags",
            new=AsyncMock(),
        ):
            await storage.upsert(
                {"doc-1": {"status": "failed", "error_msg": "temporary error"}}
            )

        assert storage._data["doc-1"]["chunks_list"] == ["chunk-1", "chunk-2"]
        assert storage._data["doc-1"]["chunks_count"] == 2


def test_chunk_cleanup_recovers_empty_status_list_from_actual_stores():
    owned, skipped = _resolve_document_chunk_ids(
        "doc-1",
        {"chunk-reassigned", "chunk-missing"},
        {
            "chunk-kv": {"full_doc_id": "doc-1"},
            "chunk-reassigned": {"full_doc_id": "doc-2"},
        },
        [
            {"__id__": "chunk-vdb", "full_doc_id": "doc-1"},
            {"__id__": "chunk-reassigned", "full_doc_id": "doc-2"},
        ],
    )

    assert owned == {"chunk-kv", "chunk-vdb", "chunk-missing"}
    assert skipped == {"chunk-reassigned"}


def test_incremental_integrity_detects_unlisted_owned_chunks():
    healthy, reason = _is_document_storage_healthy(
        "doc-1",
        {
            "status": "processed",
            "chunks_count": 1,
            "chunks_list": ["chunk-current"],
        },
        {"doc-1": {"content": "document"}},
        {
            "chunk-current": {
                "full_doc_id": "doc-1",
                "chunk_order_index": 0,
            },
            "chunk-old": {
                "full_doc_id": "doc-1",
                "chunk_order_index": 0,
            },
        },
        [
            {"__id__": "chunk-current", "full_doc_id": "doc-1"},
            {"__id__": "chunk-old", "full_doc_id": "doc-1"},
        ],
    )

    assert healthy is False
    assert reason == "unlisted chunks are still owned by the document"


def test_document_scoped_chunk_ids_do_not_collide_across_files():
    assert compute_chunk_id("相同的公共标题", "doc-a") != compute_chunk_id(
        "相同的公共标题", "doc-b"
    )
    assert compute_chunk_id("相同的公共标题", "doc-a") == compute_chunk_id(
        "相同的公共标题", "doc-a"
    )


def test_file_scoped_document_ids_keep_distinct_names_independent():
    content_id = "doc-content"

    report_a = ProcessorMixin._scope_doc_id_to_file_name(
        content_id, "folder-a/Report.docx"
    )
    report_b = ProcessorMixin._scope_doc_id_to_file_name(
        content_id, "folder-b/report.DOCX"
    )
    appendix = ProcessorMixin._scope_doc_id_to_file_name(
        content_id, "folder-b/Appendix.docx"
    )

    assert report_a == report_b
    assert report_a != appendix


def test_parse_cache_key_changes_when_content_changes_with_same_mtime(tmp_path):
    source = tmp_path / "report.docx"
    source.write_bytes(b"first version")
    fixed_time = 1_700_000_000
    os.utime(source, (fixed_time, fixed_time))

    harness = ProcessorMixin()
    harness.config = SimpleNamespace(parser="hybrid", parse_method="auto")
    first_key = harness._generate_cache_key(source)

    source.write_bytes(b"other version")
    os.utime(source, (fixed_time, fixed_time))
    second_key = harness._generate_cache_key(source)

    assert first_key != second_key


def test_incremental_integrity_rejects_reassigned_listed_chunk():
    healthy, reason = _is_document_storage_healthy(
        "doc-1",
        {
            "status": "processed",
            "chunks_count": 1,
            "chunks_list": ["chunk-1"],
        },
        {"doc-1": {"content": "document"}},
        {
            "chunk-1": {
                "full_doc_id": "doc-other",
                "chunk_order_index": 0,
            }
        },
        [{"__id__": "chunk-1", "full_doc_id": "doc-other"}],
    )

    assert healthy is False
    assert reason == "listed chunks are owned by another document"


@pytest.mark.asyncio
async def test_storage_reload_reset_forgets_memory_but_keeps_files(tmp_path):
    storage_file = tmp_path / "kv_store_text_chunks.json"
    storage_file.write_text('{"fresh": {}}', encoding="utf-8")
    stale_flag = SimpleNamespace(value=True)

    with (
        patch.object(
            shared_storage,
            "_shared_dicts",
            {"text_chunks": {"stale": {}}},
        ),
        patch.object(
            shared_storage,
            "_init_flags",
            {"text_chunks": True},
        ),
        patch.object(
            shared_storage,
            "_update_flags",
            {"text_chunks": [stale_flag]},
        ),
        patch.object(shared_storage, "_internal_lock", asyncio.Lock()),
        patch.object(shared_storage, "_is_multiprocess", False),
        patch.object(shared_storage, "_async_locks", {}),
    ):
        await shared_storage.reset_storage_namespaces_for_reload(
            ["text_chunks"], workspace=""
        )

        assert "text_chunks" not in shared_storage._shared_dicts
        assert "text_chunks" not in shared_storage._init_flags
        assert "text_chunks" not in shared_storage._update_flags
        assert stale_flag.value is False
        assert storage_file.read_text(encoding="utf-8") == '{"fresh": {}}'


@pytest.mark.asyncio
async def test_server_reinitialize_clears_shared_memory_before_init():
    events = []

    class DelayedWriteLock:
        def __init__(self):
            self.attempts = 0
            self.released = False

        def acquire(self, blocking=True):
            assert blocking is False
            self.attempts += 1
            return self.attempts >= 2

        def release(self):
            self.released = True

    write_lock = DelayedWriteLock()

    async def clear_memory():
        assert fake_kng.rag is None
        events.append("clear")

    async def initialize(is_lock=True):
        assert is_lock is False
        events.append("init")

    fake_kng = SimpleNamespace(
        rag=object(),
        rwlocker=SimpleNamespace(gen_wlock=lambda: write_lock),
        _clear_lightrag_memory_for_reload=clear_memory,
        init=initialize,
    )
    manager = ScanProcessManager(fake_kng)

    result = await manager._reinitialize_kng_instance()

    assert result is True
    assert events == ["clear", "init"]
    assert write_lock.attempts == 2
    assert write_lock.released is True


@pytest.mark.asyncio
async def test_scan_complete_callback_keeps_process_until_reader_waits():
    fake_kng = SimpleNamespace(scanning=True)
    manager = ScanProcessManager(fake_kng)
    process = object()
    task = object()
    manager.scan_process = process
    manager.scan_task = task
    manager.is_scanning = True

    await manager._on_scan_complete({"processed_files": 1})

    assert manager._scan_completed is True
    assert manager.scan_process is process
    assert manager.scan_task is task
    assert manager.is_scanning is True
    assert fake_kng.scanning is True


@pytest.mark.asyncio
async def test_incremental_preflight_skips_healthy_file_before_parsing():
    class IncrementalHarness(ProcessorMixin, BatchMixin):
        pass

    with TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        source = root / "nested" / "Report.docx"
        source.parent.mkdir()
        source.write_bytes(b"stable document")

        harness = IncrementalHarness()
        harness.logger = SimpleNamespace(
            info=lambda *args, **kwargs: None,
            error=lambda *args, **kwargs: None,
        )
        harness.config = SimpleNamespace(
            parser="hybrid",
            parse_method="auto",
            enable_image_processing=True,
            enable_table_processing=True,
            enable_equation_processing=True,
        )
        fingerprint = harness._build_source_file_fingerprint(source)
        fingerprint["relative_path"] = "nested/Report.docx"
        harness.lightrag = SimpleNamespace(
            chunk_token_size=1000,
            chunk_overlap_token_size=100,
            skip_entity_extraction=False,
        )
        config_signature = harness._build_ingestion_config_signature(
            "auto", None, False, source
        )
        status_data = {
            "doc-1": {
                "status": "processed",
                "chunks_count": 1,
                "chunks_list": ["chunk-1"],
                "file_path": "nested/Report.docx",
                "metadata": {
                    "source_file": fingerprint,
                    "ingestion_config": config_signature,
                },
            }
        }
        harness.lightrag = SimpleNamespace(
            chunk_token_size=1000,
            chunk_overlap_token_size=100,
            skip_entity_extraction=False,
            full_docs=SimpleNamespace(
                get_all=AsyncMock(
                    return_value={"doc-1": {"content": "stable document"}}
                )
            ),
            text_chunks=SimpleNamespace(
                get_all=AsyncMock(
                    return_value={
                        "chunk-1": {
                            "full_doc_id": "doc-1",
                            "chunk_order_index": 0,
                        }
                    }
                )
            ),
            chunks_vdb=SimpleNamespace(
                get_all=AsyncMock(
                    return_value=[
                        {"__id__": "chunk-1", "full_doc_id": "doc-1"}
                    ]
                )
            ),
            doc_status=SimpleNamespace(
                _storage_lock=asyncio.Lock(),
                _data=status_data,
            ),
            adelete_by_doc_id=AsyncMock(),
        )

        to_parse, skipped = await harness._prepare_incremental_files(
            root,
            [source],
            "auto",
            None,
            False,
        )

        assert to_parse == []
        assert skipped == [source]
        harness.lightrag.adelete_by_doc_id.assert_not_awaited()


def test_ingestion_deduplicates_same_filename_across_directories():
    root = Path("../input")
    kept, duplicates = _deduplicate_files_by_name(
        [
            root / "deep" / "folder" / "Report.DOCX",
            root / "b" / "report.docx",
            root / "a" / "other.pdf",
            root / "a" / "REPORT.docx",
        ],
        root,
    )

    assert kept == [root / "a" / "other.pdf", root / "a" / "REPORT.docx"]
    assert duplicates == [
        root / "b" / "report.docx",
        root / "deep" / "folder" / "Report.DOCX",
    ]


def test_virtual_directory_preserves_missing_primary_indicator_number():
    rows = [
        {"文件名": "fusion.docx", "一级指标": "融合发展", "二级指标": "内部融合", "三级指标": "教学支持"},
        {"文件名": "brand.docx", "一级指标": "品牌传播", "二级指标": "品牌建设", "三级指标": "品牌项目"},
    ]
    first, second, third = _infer_indicator_code_maps(
        rows,
        {
            "fusion.docx": {(4, 1, 1, 4)},
            "brand.docx": {(5, 1, 1, 1)},
        },
    )

    assert first == {"融合发展": "4", "品牌传播": "5"}
    assert second[("融合发展", "内部融合")] == "4.1"
    assert third[("品牌传播", "品牌建设", "品牌项目")] == "5.1.1"


def test_virtual_directory_uses_standard_code_when_one_file_has_multiple_codes(monkeypatch):
    monkeypatch.setattr(
        "kng_server_api._standard_indicator_codes",
        lambda: (
                {"顶层设计": "1"},
                {("顶层设计", "发展定位"): "1"},
            {
                    ("顶层设计", "发展定位", "办学地位"): "1.1.1",
                    ("顶层设计", "发展定位", "发展规划"): "1.1.2",
            },
        ),
    )
    shared_file = "1.2022党发5号发展规划通知.docx"
    rows = [
        {
            "文件名": shared_file,
            "一级指标": "顶层设计",
            "二级指标": "发展定位",
            "三级指标": "办学地位",
        },
        {
            "文件名": shared_file,
            "一级指标": "顶层设计",
            "二级指标": "发展定位",
            "三级指标": "发展规划",
        },
    ]

    _, _, third = _infer_indicator_code_maps(
        rows,
        {shared_file: {(1, 1, 1, 1), (1, 1, 2, 1)}},
    )

    assert third[("顶层设计", "发展定位", "办学地位")] == "1.1.1"
    assert third[("顶层设计", "发展定位", "发展规划")] == "1.1.2"


def test_retrieval_filters_excluded_path_before_content_deduplication():
    duplicate_content = "完全相同的历史入库 chunk"
    data = sanitize_retrieval_data(
        {
            "chunks": [
                {
                    "chunk_id": "excluded",
                    "content": duplicate_content,
                    "file_path": "school/8.1.1.1-自评报告/report.pdf",
                },
                {
                    "chunk_id": "allowed",
                    "content": duplicate_content,
                    "file_path": "school/materials/report.pdf",
                },
                {
                    "chunk_id": "allowed-copy",
                    "content": "  完全相同的历史入库   chunk  ",
                    "file_path": "school/other/report.pdf",
                },
            ],
            "references": [],
        },
        excluded_keywords=["自评报告"],
    )

    assert [chunk["chunk_id"] for chunk in data["chunks"]] == ["allowed"]
    assert data["references"] == [
        {"reference_id": "1", "file_path": "school/materials/report.pdf"}
    ]


def test_infer_school_scope_from_question_uses_indexed_directory_names():
    chunks = [
        {
            "chunk_id": "target",
            "content": "材料",
            "file_path": "四川外国语大学/4.2.2/报告.pdf",
        },
        {
            "chunk_id": "other",
            "content": "材料",
            "file_path": "重庆大学/4.2.2/报告.pdf",
        },
    ]

    scopes = infer_school_scopes_from_question(
        "请检索四川外国语大学关于合作交流平台的材料",
        chunks,
    )

    assert scopes == ["四川外国语大学"]


def test_school_scope_filter_keeps_only_requested_school_chunks_and_rebuilds_refs():
    scoped, scopes = filter_retrieval_data_by_school_scope(
        {
            "entities": [{"entity_name": "无路径实体"}],
            "relationships": [{"description": "无路径关系"}],
            "chunks": [
                {
                    "chunk_id": "target",
                    "content": "四川外国语大学材料",
                    "file_path": "四川外国语大学/4.2.2/报告.pdf",
                },
                {
                    "chunk_id": "other",
                    "content": "重庆大学材料",
                    "file_path": "重庆大学/4.2.2/报告.pdf",
                },
            ],
            "references": [{"reference_id": "99", "file_path": "重庆大学/4.2.2/报告.pdf"}],
        },
        "请只检索四川外国语大学的合作交流材料",
    )

    assert scopes == ["四川外国语大学"]
    assert [chunk["chunk_id"] for chunk in scoped["chunks"]] == ["target"]
    assert scoped["chunks"][0]["reference_id"] == "1"
    assert scoped["references"] == [
        {"reference_id": "1", "file_path": "四川外国语大学/4.2.2/报告.pdf"}
    ]
    assert scoped["entities"] == []
    assert scoped["relationships"] == []


def test_school_scope_filter_is_noop_when_question_has_no_indexed_school_name():
    original = {
        "entities": [{"entity_name": "实体"}],
        "relationships": [{"description": "关系"}],
        "chunks": [
            {
                "chunk_id": "target",
                "content": "四川外国语大学材料",
                "file_path": "四川外国语大学/4.2.2/报告.pdf",
            },
            {
                "chunk_id": "other",
                "content": "重庆大学材料",
                "file_path": "重庆大学/4.2.2/报告.pdf",
            },
        ],
        "references": [],
    }

    scoped, scopes = filter_retrieval_data_by_school_scope(
        original,
        "请检索合作交流平台材料",
    )

    assert scopes == []
    assert scoped is original


def test_all_retrieval_modes_deduplicate_file_copies_and_limit_file_dominance():
    chunks = [
        {
            "chunk_id": f"primary-{index}",
            "content": f"同一文件中的不同内容 {index}",
            "file_path": "school/a/report.docx",
        }
        for index in range(5)
    ]
    chunks.extend(
        [
            {
                "chunk_id": "duplicate-copy",
                "content": "副本路径中的其他分块",
                "file_path": "school/b/report.docx",
            },
            {
                "chunk_id": "other-file",
                "content": "另一个文件中的相关内容",
                "file_path": "school/c/personnel.pdf",
            },
        ]
    )

    selected = deduplicate_and_diversify_chunks(
        chunks, max_chunks_per_file=3
    )

    assert [chunk["chunk_id"] for chunk in selected] == [
        "primary-0",
        "primary-1",
        "primary-2",
        "other-file",
    ]


def test_temporary_file_exact_retrieval_uses_complete_input():
    chunks = [
        {"__id__": "match", "content": "材料包含完整的师资培训计划"},
        {"__id__": "partial", "content": "材料只包含师资培训"},
    ]

    matches = _find_exact_completion_chunks(
        chunks,
        "完整的师资培训计划",
        20,
    )

    assert [chunk["chunk_id"] for chunk in matches] == ["match"]


def test_exact_retrieval_accepts_a_typo_above_similarity_threshold():
    chunks = [
        {
            "__id__": "fuzzy-match",
            "content": "学校内部治理体系日益健全，制度运行规范。",
            "file_path": "school/report.docx",
        },
        {
            "__id__": "unrelated",
            "content": "国际中文教育课程设置方案已经发布。",
            "file_path": "school/plan.docx",
        },
    ]

    selected = select_exact_chunks(
        chunks,
        "内部治理体细日益健全",
        20,
        match_threshold=0.9,
    )

    assert [chunk["chunk_id"] for chunk in selected] == ["fuzzy-match"]
    assert selected[0]["match_score"] >= 0.9
    assert selected[0]["match_type"] == "fuzzy"


def test_exact_retrieval_rejects_candidate_below_similarity_threshold():
    chunks = [
        {
            "__id__": "unrelated",
            "content": "国际中文教育课程设置方案已经发布。",
            "file_path": "school/plan.docx",
        }
    ]

    assert (
        select_exact_chunks(
            chunks,
            "内部治理体系日益健全",
            20,
            match_threshold=0.9,
        )
        == []
    )


def test_exact_retrieval_ranks_literal_match_before_fuzzy_match():
    phrase = "内部治理体系日益健全"
    chunks = [
        {
            "__id__": "fuzzy",
            "content": "内部治理体细日益健全。",
            "file_path": "school/fuzzy.docx",
        },
        {
            "__id__": "literal",
            "content": phrase + "。",
            "file_path": "school/literal.docx",
        },
    ]

    selected = select_exact_chunks(chunks, phrase, 20, match_threshold=0.9)

    assert [chunk["chunk_id"] for chunk in selected] == ["literal", "fuzzy"]
    assert selected[0]["match_score"] == 1.0
    assert selected[0]["match_type"] == "exact"


def test_exact_retrieval_accepts_multiple_typos_when_similarity_is_at_least_90_percent():
    phrase = "学校内部治理体系和管理制度建设水平持续稳步提升"
    chunks = [
        {
            "__id__": "multiple-typos",
            "content": "材料显示，学校内部治理体细和管理制渡建设水平持续稳步提升。",
            "file_path": "school/report.docx",
        }
    ]

    selected = select_exact_chunks(chunks, phrase, 20, match_threshold=0.9)

    assert [chunk["chunk_id"] for chunk in selected] == ["multiple-typos"]
    assert selected[0]["match_score"] >= 0.9
    assert selected[0]["match_type"] == "fuzzy"


def test_exact_retrieval_ranks_focuses_deduplicates_and_adds_references():
    phrase = "内部治理体系日益健全"
    chunks = [
        {
            "__id__": "late",
            "content": ("无关内容" * 150) + phrase + "。命中后的说明。",
            "file_path": "copies/report.docx",
        },
        {
            "__id__": "best",
            "content": "导语。" + phrase + "。命中后的说明。",
            "file_path": "original/report.docx",
        },
        {
            "__id__": "overlap",
            "content": "另一段导语。" + phrase + "。命中后的说明。",
            "file_path": "original/report.docx",
        },
    ]

    selected = select_exact_chunks(chunks, phrase, 20)
    references, selected = attach_chunk_references(selected)

    assert selected[0]["chunk_id"] == "best"
    assert len(selected) == 1
    assert phrase in selected[0]["content"]
    assert len(selected[0]["content"]) < len(chunks[0]["content"])
    assert selected[0]["reference_id"] == "1"
    assert references == [
        {"reference_id": "1", "file_path": "original/report.docx"}
    ]


@pytest.mark.asyncio
async def test_rerank_threshold_keeps_best_evidence_chunk():
    reranked = [
        {"chunk_id": "best", "content": "最相关材料", "rerank_score": 0.42},
        {"chunk_id": "other", "content": "次相关材料", "rerank_score": 0.18},
    ]
    with patch(
        "lightrag.utils.apply_rerank_if_enabled",
        new=AsyncMock(return_value=reranked),
    ):
        chunks = await process_chunks_unified(
            "内部治理体系日益健全",
            [{"chunk_id": "candidate", "content": "候选材料"}],
            QueryParam(enable_rerank=True, chunk_top_k=5),
            {"min_rerank_score": 0.5},
        )

    assert [chunk["chunk_id"] for chunk in chunks] == ["best"]


def test_temporary_file_expanded_queries_are_fused_and_deduplicated():
    queries = _parse_completion_expanded_queries(
        '{"queries":["教师培养","师资培训","教师发展"]}',
        "师资培训",
    )
    assert queries == ["师资培训", "教师培养", "教师发展"]

    fused = _fuse_completion_chunks(
        [
            {"data": {"chunks": [
                {"chunk_id": "shared", "content": "共同结果"},
                {"chunk_id": "original", "content": "原查询结果"},
            ]}},
            {"data": {"chunks": [
                {"chunk_id": "shared", "content": "共同结果"},
                {"chunk_id": "expanded", "content": "扩展结果"},
            ]}},
        ],
        limit=3,
    )
    assert [chunk["chunk_id"] for chunk in fused] == [
        "shared",
        "original",
        "expanded",
    ]


def test_parse_expanded_queries_preserves_original_and_deduplicates():
    queries = _parse_expanded_queries(
        """```json
        {"queries": ["师资培训", "教师培养", "师资培训", "本土教师发展"]}
        ```""",
        "孔院教师培养情况",
        max_queries=4,
    )
    assert queries == [
        "孔院教师培养情况",
        "师资培训",
        "教师培养",
        "本土教师发展",
    ]
    assert _parse_expanded_queries("not-json", "原始问题") == ["原始问题"]


def test_merge_expanded_query_data_deduplicates_and_limits():
    results = [
        {
            "data": {
                "entities": [{"entity_name": "孔子学院"}],
                "relationships": [],
                "chunks": [
                    {"chunk_id": "shared", "content": "原始命中"},
                    {"chunk_id": "original-only", "content": "原始结果"},
                ],
                "references": [],
            }
        },
        {
            "data": {
                "entities": [
                    {"entity_name": "孔子学院"},
                    {"entity_name": "师资培训"},
                ],
                "relationships": [],
                "chunks": [
                    {"chunk_id": "shared", "content": "扩展重复命中"},
                    {"chunk_id": "expanded-only", "content": "扩展结果"},
                ],
                "references": [],
            }
        },
    ]
    merged = _merge_expanded_query_data(results, top_k=2, chunk_top_k=2)
    assert [item["entity_name"] for item in merged["entities"]] == [
        "孔子学院",
        "师资培训",
    ]
    assert [item["chunk_id"] for item in merged["chunks"]] == [
        "shared",
        "original-only",
    ]


def test_semantic_route_weights_fuse_vector_and_bm25_with_graph_supplemental():
    merged = _merge_expanded_query_data(
        [
            {"data": {"chunks": [
                {"chunk_id": "vector", "content": "向量材料"},
                {"chunk_id": "shared", "content": "共同材料"},
            ]}},
            {"data": {"chunks": [
                {"chunk_id": "keyword", "content": "关键词材料"},
                {"chunk_id": "shared-copy", "content": "共同材料"},
            ]}},
            {"data": {"chunks": [
                {"chunk_id": "graph", "content": "图谱补充材料"},
            ]}},
        ],
        top_k=5,
        chunk_top_k=5,
        route_weights=[1.0, 1.0, 0.35],
    )

    assert [chunk["chunk_id"] for chunk in merged["chunks"]] == [
        "shared",
        "vector",
        "keyword",
        "graph",
    ]


def test_expanded_chunks_preserve_baseline_and_append_up_to_double_limit():
    baseline = [
        {"chunk_id": f"base-{index}", "content": f"基础{index}"}
        for index in range(10)
    ]
    ranked = [
        baseline[3],
        *[
            {"chunk_id": f"extra-{index}", "content": f"扩展{index}"}
            for index in range(20)
        ],
    ]

    selected = _preserve_baseline_chunks(baseline, ranked, limit=20)

    assert len(selected) == 20
    assert [chunk["chunk_id"] for chunk in selected[:10]] == [
        f"base-{index}" for index in range(10)
    ]
    assert [chunk["chunk_id"] for chunk in selected[10:]] == [
        f"extra-{index}" for index in range(10)
    ]


class _ExpandedAuthDatabase:
    session_days = 7

    def user_for_session(self, token):
        if token == "valid-token":
            return {
                "id": "user-1",
                "username": "tester",
                "display_name": "Tester",
                "role": "user",
                "show_other_annotations": True,
                "created_at": None,
            }
        return None


class _ExpandedLightRag:
    rerank_model_func = None

    def __init__(self):
        self.queries = []
        self.llm_queries = []
        self.llm_params = []
        self.query_modes = []
        self.query_rerank_flags = []
        self.answer_prompts = []
        self.include_excluded_chunk = False
        self.route_to_graph = False
        self.active_queries = 0
        self.max_active_queries = 0

    async def llm_model_func(
        self,
        prompt,
        system_prompt=None,
        history_messages=None,
        stream=False,
        **kwargs,
    ):
        if self.route_to_graph and "need_graph" in prompt:
            return '{"query":"甲机构由哪个部门负责","need_graph":true}'
        if "生成用于知识库检索的扩展查询" in prompt:
            return '{"queries":["师资培训","教师专业发展"]}'
        self.answer_prompts.append(prompt)
        return "扩展检索回答"

    async def aquery_data(self, query, param):
        self.queries.append(query)
        self.query_modes.append(param.mode)
        self.query_rerank_flags.append(param.enable_rerank)
        query_number = len(self.queries)
        self.active_queries += 1
        self.max_active_queries = max(
            self.max_active_queries, self.active_queries
        )
        try:
            await asyncio.sleep(0.01)
            chunks = [
                {
                    "chunk_id": f"chunk-{query_number}",
                    "content": f"{query}相关材料",
                    "file_path": "材料.pdf",
                }
            ]
            entities = []
            relationships = []
            if param.mode == "hybrid":
                chunks = [
                    {
                        "chunk_id": "graph-chunk",
                        "content": "图谱关系对应的原始材料",
                        "file_path": "关系材料.pdf",
                    }
                ]
                entities = [
                    {
                        "entity_name": "甲机构",
                        "entity_type": "组织",
                        "description": "图谱实体",
                    }
                ]
                relationships = [
                    {
                        "src_id": "甲机构",
                        "tgt_id": "主管部门",
                        "description": "负责关系",
                    }
                ]
            if self.include_excluded_chunk:
                chunks.insert(
                    0,
                    {
                        "chunk_id": f"self-report-{query_number}",
                        "content": f"{query}自评报告材料",
                        "file_path": "学校/8.1.1.1-自评报告/自评报告.pdf",
                    },
                )
            return {
                "status": "success",
                "data": {
                    "entities": entities,
                    "relationships": relationships,
                    "chunks": chunks,
                    "references": [],
                },
            }
        finally:
            self.active_queries -= 1

    async def aquery_llm(self, query, param, system_prompt=None):
        self.llm_queries.append(query)
        self.llm_params.append(param)
        chunk = {
            "chunk_id": "semantic-chunk",
            "content": f"{query}对应的相关材料",
            "file_path": "相关材料.pdf",
        }
        return {
            "status": "success",
            "data": {
                "entities": [],
                "relationships": [],
                "chunks": [chunk],
                "references": [
                    {"reference_id": "1", "file_path": "相关材料.pdf"}
                ],
            },
            "llm_response": {
                "content": "相关检索回答",
                "response_iterator": None,
                "is_streaming": False,
            },
        }


class _ExpandedKng:
    def __init__(self, root):
        self.scan_progress = ScanProgress()
        self.enable_image = True
        self.enable_table = True
        self.enable_equation = True
        self.parser = "hybrid"
        self.mineru_api_url = ""
        self.docling_api_url = ""
        self.input_dir = root
        self.data_dir = root
        self._last_scan_config = {}
        self.light = _ExpandedLightRag()
        self.rag = SimpleNamespace(lightrag=self.light)

    def _get_llm_model_params(self):
        return {}

    def _get_vision_model_params(self):
        return {}

    def _get_embedding_params(self):
        return {}

    def get_ignored_xlsx_file_paths(self):
        return []

    async def start_bot(self):
        pass


def test_internal_callback_base_url_defaults_to_loopback(monkeypatch):
    monkeypatch.delenv("KNG_INTERNAL_CALLBACK_URL", raising=False)
    assert _get_internal_callback_base_url() == "http://127.0.0.1:50000"


def test_internal_callback_base_url_supports_server_override(monkeypatch):
    monkeypatch.setenv(
        "KNG_INTERNAL_CALLBACK_URL", "http://127.0.0.1:51000/"
    )
    assert _get_internal_callback_base_url() == "http://127.0.0.1:51000"


def test_scan_start_never_uses_public_request_host_for_callback(monkeypatch):
    monkeypatch.delenv("KNG_INTERNAL_CALLBACK_URL", raising=False)
    admin_db = SimpleNamespace(
        session_days=7,
        user_for_session=lambda token: {
            "id": "admin-1",
            "username": "admin",
            "display_name": "Admin",
            "role": "admin",
            "show_other_annotations": True,
            "created_at": None,
        } if token == "valid-token" else None,
    )
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=admin_db
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng.scanning = False
        api, scan_manager = create_api(fake_kng)
        scan_manager.start_scan = AsyncMock()
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/scan/start",
                json={"is_force": False},
                headers={"host": "47.94.0.250"},
            )

    assert response.status_code == 200
    assert scan_manager.start_scan.await_args.kwargs["callback_url"] == (
        "http://127.0.0.1:50000/api/scan/progress/callback"
    )


class _WebOnlyLightRag:
    def __init__(self):
        self.params = []
        self.answer_prompts = []

    async def llm_model_func(
        self,
        prompt,
        system_prompt=None,
        history_messages=None,
        stream=False,
        **kwargs,
    ):
        if "生成用于知识库检索的扩展查询" in prompt:
            return '{"queries":["联网扩展一","联网扩展二"]}'
        self.answer_prompts.append(prompt)
        return "扩展联网回答 [1]"

    async def aquery_llm(self, query, param, system_prompt=None):
        self.params.append(param)
        return {
            "status": "success",
            "data": {
                "entities": [{"entity_name": "内部实体"}],
                "relationships": [{"description": "内部关系"}],
                "chunks": [{"content": "内部材料", "file_path": "内部.pdf"}],
                "references": [
                    {
                        "reference_id": "0",
                        "file_path": "内部.pdf",
                    },
                    {
                        "reference_id": "1",
                        "type": "web",
                        "title": "示例网页",
                        "url": "https://example.com/article",
                        "snippet": "网页摘要",
                        "source": "Baidu",
                    }
                ],
            },
            "llm_response": {
                "content": "纯联网回答 [1]",
                "response_iterator": None,
                "is_streaming": False,
            },
        }


class _WebOnlyKng(_ExpandedKng):
    def __init__(self, root):
        super().__init__(root)
        self.light = _WebOnlyLightRag()
        self.rag = SimpleNamespace(lightrag=self.light)


def test_web_source_returns_clickable_references():
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _WebOnlyKng(root)
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "联网问题"}],
                    "stream": False,
                    "retrieval_mode": "semantic",
                    "knowledge_source": "web",
                    "mode": "hybrid",
                },
            )

    assert response.status_code == 200
    assert fake_kng.light.params[0].knowledge_source == "web"
    assert fake_kng.light.params[0].mode == "naive"
    context = response.json()["context"]
    assert context["entities"] == []
    assert context["relationships"] == []
    assert context["chunks"] == []
    assert context["references"] == [{
        "reference_id": "1",
        "type": "web",
        "title": "示例网页",
        "url": "https://example.com/article",
        "snippet": "网页摘要",
        "source": "Baidu",
    }]


def test_expanded_web_source_never_calls_local_retrieval():
    auth_db = _ExpandedAuthDatabase()

    def fake_web_search(query, start_reference_id=1):
        slug = {
            "联网问题": "original",
            "联网扩展一": "expanded-1",
            "联网扩展二": "expanded-2",
        }[query]
        reference = {
            "reference_id": str(start_reference_id),
            "type": "web",
            "title": query,
            "url": f"https://example.com/{slug}",
            "snippet": f"{query}摘要",
            "source": "Baidu",
        }
        return f"[Network Source {start_reference_id}]", [reference]

    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ), patch(
        "kng_server_api.web_search_with_references",
        side_effect=fake_web_search,
    ) as search_mock:
        fake_kng = _WebOnlyKng(root)
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "联网问题"}],
                    "stream": False,
                    "retrieval_mode": "expanded",
                    "knowledge_source": "web",
                    "mode": "hybrid",
                },
            )

    assert response.status_code == 200
    assert search_mock.call_count == 3
    context = response.json()["context"]
    assert context["chunks"] == []
    assert [ref["reference_id"] for ref in context["references"]] == [
        "1",
        "2",
        "3",
    ]
    assert all(ref["type"] == "web" for ref in context["references"])


class _ScopedChunksVdb:
    def __init__(self):
        self.queries = []
        self.chunks = [
            {
                "__id__": "outside",
                "content": "师资培训发生在未选择的材料中",
                "file_path": "other/selected.pdf",
            },
            {
                "__id__": "selected-original",
                "content": "所选材料提到了师资培训",
                "file_path": "selected.pdf",
            },
            {
                "__id__": "selected-expanded",
                "content": "所选材料还提到了教师专业发展",
                "file_path": "selected.pdf",
            },
        ]

    async def get_all(self):
        return list(self.chunks)

    async def query(self, query, top_k, query_embedding=None):
        self.queries.append((query, top_k))
        if query == "教师专业发展":
            return [self.chunks[0], self.chunks[2]]
        return [self.chunks[0], self.chunks[1]]


class _ScopedTextChunks:
    async def get_by_id(self, chunk_id):
        return None


class _ScopedLightRag(_ExpandedLightRag):
    def __init__(self):
        super().__init__()
        self.chunks_vdb = _ScopedChunksVdb()
        self.text_chunks = _ScopedTextChunks()

    async def llm_model_func(
        self,
        prompt,
        system_prompt=None,
        history_messages=None,
        stream=False,
        **kwargs,
    ):
        if "生成用于知识库检索的扩展查询" in prompt:
            return '{"queries":["师资培训","教师专业发展"]}'
        self.answer_prompts.append(prompt)
        return "指定文件检索回答"


class _ScopedKng(_ExpandedKng):
    def __init__(self, root):
        super().__init__(root)
        self.light = _ScopedLightRag()
        self.rag = SimpleNamespace(lightrag=self.light)


def _post_scoped_query(retrieval_mode, **extra_payload):
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _ScopedKng(root)
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            payload = {
                "messages": [{"role": "user", "content": "师资培训"}],
                "stream": False,
                "retrieval_mode": retrieval_mode,
                "knowledge_source": "kg",
                "mode": "hybrid",
                "file_paths": ["/selected.pdf"],
                "enable_rerank": False,
            }
            payload.update(extra_payload)
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json=payload,
            )
    return response, fake_kng


def test_semantic_retrieval_is_limited_to_selected_files():
    response, fake_kng = _post_scoped_query("semantic")

    assert response.status_code == 200
    chunks = response.json()["context"]["chunks"]
    assert [chunk["chunk_id"] for chunk in chunks] == ["selected-original"]
    assert {chunk["file_path"] for chunk in chunks} == {"selected.pdf"}
    assert fake_kng.light.chunks_vdb.queries[0][0] == "师资培训"
    assert fake_kng.light.chunks_vdb.queries[0][1] >= len(
        fake_kng.light.chunks_vdb.chunks
    )


def test_exact_retrieval_is_limited_to_selected_files():
    response, fake_kng = _post_scoped_query("exact")

    assert response.status_code == 200
    chunks = response.json()["context"]["chunks"]
    assert [chunk["chunk_id"] for chunk in chunks] == ["selected-original"]
    assert {chunk["file_path"] for chunk in chunks} == {"selected.pdf"}
    assert fake_kng.light.chunks_vdb.queries == [("师资培训", 40)]


def test_exact_retrieval_uses_bm25_before_vector_fallback():
    bm25_search = AsyncMock(
        return_value=[
            {
                "chunk_id": "selected-bm25",
                "content": "师资培训管理办法",
                "file_path": "selected.pdf",
            }
        ]
    )
    with patch("kng_server_api.search_bm25_chunks", new=bm25_search):
        response, fake_kng = _post_scoped_query("exact")

    assert response.status_code == 200
    assert [
        chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]
    ] == ["selected-bm25"]
    assert fake_kng.light.chunks_vdb.queries == []
    bm25_search.assert_awaited_once()
    assert bm25_search.await_args.kwargs["top_k"] == 40


def test_exact_retrieval_api_never_calls_query_rewrite():
    rewrite = AsyncMock()
    with patch("kng_server_api.rewrite_query_with_route", new=rewrite):
        response, fake_kng = _post_scoped_query("exact")

    assert response.status_code == 200
    rewrite.assert_not_awaited()
    assert fake_kng.light.chunks_vdb.queries == [("师资培训", 40)]
    assert [
        chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]
    ] == ["selected-original"]


def test_exact_retrieval_forces_local_source():
    response, fake_kng = _post_scoped_query("exact", knowledge_source="web")

    assert response.status_code == 200
    assert response.json()["context"]["chunks"]
    assert response.json()["context"]["references"]
    assert fake_kng.light.chunks_vdb.queries == [("师资培训", 40)]


def test_exact_retrieval_uses_four_times_top_k_for_vector_candidates():
    response, fake_kng = _post_scoped_query(
        "exact",
        top_k=7,
        chunk_top_k=7,
        enable_rerank=True,
    )

    assert response.status_code == 200
    assert fake_kng.light.chunks_vdb.queries == [("师资培训", 28)]
    assert [
        chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]
    ] == ["selected-original"]


def test_expanded_retrieval_is_limited_to_selected_files():
    response, fake_kng = _post_scoped_query("expanded")

    assert response.status_code == 200
    chunks = response.json()["context"]["chunks"]
    assert [chunk["chunk_id"] for chunk in chunks] == [
        "selected-original",
        "selected-expanded",
    ]
    assert {chunk["file_path"] for chunk in chunks} == {"selected.pdf"}
    assert [query for query, _ in fake_kng.light.chunks_vdb.queries] == [
        "师资培训",
        "教师专业发展",
    ]


def test_scoped_expanded_retrieval_fuses_one_bm25_route():
    async def scoped_bm25(_lightrag, _query, *, top_k, candidate_predicate=None):
        chunks = [
            {
                "chunk_id": "selected-bm25",
                "content": "BM25 keyword evidence",
                "file_path": "selected.pdf",
            },
            {
                "chunk_id": "outside-bm25",
                "content": "outside keyword evidence",
                "file_path": "outside.pdf",
            },
        ]
        return [
            chunk
            for chunk in chunks[:top_k]
            if candidate_predicate is None or candidate_predicate(chunk)
        ]

    bm25_search = AsyncMock(side_effect=scoped_bm25)
    with patch("kng_server_api.search_bm25_chunks", new=bm25_search):
        response, _ = _post_scoped_query("expanded")

    assert response.status_code == 200
    chunk_ids = {
        chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]
    }
    assert "selected-bm25" in chunk_ids
    assert "outside-bm25" not in chunk_ids
    bm25_search.assert_awaited_once()


def test_analysis_can_explicitly_read_all_selected_file_chunks():
    response, fake_kng = _post_scoped_query(
        "semantic",
        use_all_file_chunks=True,
    )

    assert response.status_code == 200
    chunks = response.json()["context"]["chunks"]
    assert [chunk["chunk_id"] for chunk in chunks] == [
        "selected-original",
        "selected-expanded",
    ]
    assert {chunk["file_path"] for chunk in chunks} == {"selected.pdf"}
    assert fake_kng.light.chunks_vdb.queries == []


def test_analysis_type_uses_backend_risk_prompt():
    response, fake_kng = _post_scoped_query(
        "semantic",
        use_all_file_chunks=True,
        analysis_type="risk",
    )

    assert response.status_code == 200
    answer_prompt = fake_kng.light.answer_prompts[0]
    assert "内容错漏" in answer_prompt
    assert "涉密泄密" in answer_prompt
    assert "【本次材料对应的评估依据】" in answer_prompt


def test_expanded_retrieval_api_runs_multiple_queries_and_answers_original():
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng.light.rerank_model_func = AsyncMock(
            return_value=[
                {"index": index, "relevance_score": 0.9 - rank * 0.1}
                for rank, index in enumerate((2, 1, 0))
            ]
        )
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [
                        {"role": "user", "content": "孔院教师培养情况"}
                    ],
                    "stream": False,
                    "retrieval_mode": "expanded",
                    "knowledge_source": "kg",
                    "mode": "hybrid",
                },
            )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "扩展检索回答"
    assert fake_kng.light.queries == [
        "孔院教师培养情况",
        "师资培训",
        "教师专业发展",
    ]
    assert fake_kng.light.max_active_queries == 3
    assert len(response.json()["context"]["chunks"]) == 3
    assert [
        chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]
    ] == ["chunk-3", "chunk-2", "chunk-1"]
    assert response.json()["context"]["references"] == [
        {"reference_id": "1", "file_path": "材料.pdf"}
    ]
    assert fake_kng.light.query_modes == ["naive", "naive", "naive"]
    assert fake_kng.light.query_rerank_flags == [False, False, False]
    assert fake_kng.light.rerank_model_func.await_count == 1
    answer_prompt = fake_kng.light.answer_prompts[-1]
    assert "检索结果集合不为空" in answer_prompt
    assert "不得把“无法完整回答”表述为“未检索到材料”" in answer_prompt


def test_semantic_api_uses_rewritten_query_but_preserves_original_question():
    auth_db = _ExpandedAuthDatabase()
    rewrite = AsyncMock(
        return_value=QueryRewriteResult(
            query="甲机构的主管部门",
            need_graph=False,
        )
    )
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ), patch("kng_server_api.rewrite_query_with_route", new=rewrite), patch(
        "kng_server_api._retrieve_graph_route", new=AsyncMock()
    ) as graph_retrieval:
        fake_kng = _ExpandedKng(root)
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [
                        {"role": "user", "content": "它由哪个部门管理？"}
                    ],
                    "stream": False,
                    "retrieval_mode": "semantic",
                    "knowledge_source": "kg",
                },
            )

    assert response.status_code == 200
    rewrite.assert_awaited_once()
    assert fake_kng.light.queries == ["甲机构的主管部门"]
    assert "用户原始问题：它由哪个部门管理？" in fake_kng.light.answer_prompts[-1]
    graph_retrieval.assert_not_awaited()


def test_semantic_retrieval_fuses_vector_and_bm25_routes():
    auth_db = _ExpandedAuthDatabase()
    bm25_retrieval = AsyncMock(
        return_value={
            "status": "success",
            "data": {
                "entities": [],
                "relationships": [],
                "chunks": [{
                    "chunk_id": "bm25-chunk",
                    "content": "师资培训关键词材料",
                    "file_path": "关键词材料.pdf",
                }],
                "references": [],
            },
        }
    )
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ), patch("kng_server_api._retrieve_bm25_route", new=bm25_retrieval):
        fake_kng = _ExpandedKng(root)
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "师资培训"}],
                    "stream": False,
                    "retrieval_mode": "semantic",
                    "knowledge_source": "kg",
                    "enable_rerank": False,
                },
            )

    assert response.status_code == 200
    assert {chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]} == {
        "chunk-1",
        "bm25-chunk",
    }
    bm25_retrieval.assert_awaited_once()


@pytest.mark.parametrize(
    "prompt_name",
    ["rag_response", "web_response", "rag_web_response", "naive_rag_response"],
)
def test_evidence_present_prompts_forbid_false_no_material_claims(prompt_name):
    prompt = PROMPTS[prompt_name]
    assert "检索结果集合不为空" in prompt
    assert "不得把“无法完整回答”表述为“未检索到材料”" in prompt


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("<think>内部推理</think>最终回答", "最终回答"),
        ("<thought>内部推理</thought>\n最终回答", "最终回答"),
        ("<think>仍在生成的内部推理", ""),
        ("正常回答", "正常回答"),
    ],
)
def test_strip_model_thinking(content, expected):
    assert _strip_model_thinking(content) == expected


def test_strip_thinking_from_conversation_history():
    messages = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "<think>内部推理</think>回答"},
    ]
    assert _strip_thinking_from_messages(messages) == [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "回答"},
    ]
    assert messages[1]["content"].startswith("<think>")


def test_expanded_retrieval_with_zero_results_returns_no_evidence_directly():
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng.light.aquery_data = AsyncMock(
            return_value={
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [],
                    "references": [],
                },
            }
        )
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "完全不存在的事项"}],
                    "stream": False,
                    "retrieval_mode": "expanded",
                    "knowledge_source": "kg",
                },
            )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == (
        "知识库中没有检索到与该问题相关的材料。"
    )
    assert "context" not in response.json()
    assert not any(
        "请仅依据下列检索材料" in prompt
        for prompt in fake_kng.light.answer_prompts
    )


def test_semantic_graph_route_fuses_vector_and_graph_then_reranks_once():
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng.light.route_to_graph = True
        fake_kng.light.rerank_model_func = AsyncMock(
            return_value=[
                {"index": 0, "relevance_score": 0.95},
                {"index": 1, "relevance_score": 0.85},
            ]
        )
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [
                        {"role": "user", "content": "谁负责甲机构？"}
                    ],
                    "stream": False,
                    "retrieval_mode": "semantic",
                    "knowledge_source": "kg",
                    "mode": "naive",
                    "top_k": 10,
                    "chunk_top_k": 10,
                },
            )

    assert response.status_code == 200
    context = response.json()["context"]
    assert {chunk["chunk_id"] for chunk in context["chunks"]} == {
        "chunk-1",
        "graph-chunk",
    }
    assert [entity["entity_name"] for entity in context["entities"]] == [
        "甲机构"
    ]
    assert set(fake_kng.light.query_modes) == {"naive", "hybrid"}
    assert fake_kng.light.query_rerank_flags == [False, False]
    assert fake_kng.light.rerank_model_func.await_count == 1


def test_semantic_need_graph_false_never_runs_graph_retrieval():
    auth_db = _ExpandedAuthDatabase()
    rewrite = AsyncMock(
        return_value=QueryRewriteResult(query="普通事实查询", need_graph=False)
    )
    graph_retrieval = AsyncMock()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ), patch("kng_server_api.rewrite_query_with_route", new=rewrite), patch(
        "kng_server_api._retrieve_graph_route", new=graph_retrieval
    ):
        fake_kng = _ExpandedKng(root)
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "普通事实是什么？"}],
                    "stream": False,
                    "retrieval_mode": "semantic",
                    "knowledge_source": "kg",
                },
            )

    assert response.status_code == 200
    graph_retrieval.assert_not_awaited()
    assert fake_kng.light.queries == ["普通事实查询"]
    assert fake_kng.light.query_modes == ["naive"]


def test_chunk_only_mode_suppresses_graph_route_even_when_rewrite_requests_it():
    auth_db = _ExpandedAuthDatabase()
    rewrite = AsyncMock(
        return_value=QueryRewriteResult(query="甲机构主管关系", need_graph=True)
    )
    graph_retrieval = AsyncMock()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ), patch("kng_server_api.rewrite_query_with_route", new=rewrite), patch(
        "kng_server_api._retrieve_graph_route", new=graph_retrieval
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng._last_scan_config = {"skip_entity_extraction": True}
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "谁主管甲机构？"}],
                    "stream": False,
                    "retrieval_mode": "semantic",
                    "knowledge_source": "kg",
                },
            )

    assert response.status_code == 200
    graph_retrieval.assert_not_awaited()
    assert fake_kng.light.queries == ["甲机构主管关系"]


def test_expanded_graph_route_adds_one_graph_recall_to_vector_expansions():
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng.light.route_to_graph = True
        fake_kng.light.rerank_model_func = AsyncMock(
            side_effect=lambda query, documents, top_n=None: [
                {"index": index, "relevance_score": 1.0 - index * 0.05}
                for index in range(len(documents))
            ]
        )
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [
                        {"role": "user", "content": "谁负责甲机构？"}
                    ],
                    "stream": False,
                    "retrieval_mode": "expanded",
                    "knowledge_source": "kg",
                    "mode": "naive",
                    "top_k": 10,
                    "chunk_top_k": 10,
                },
            )

    assert response.status_code == 200
    assert fake_kng.light.query_modes.count("naive") == 3
    assert fake_kng.light.query_modes.count("hybrid") == 1
    assert fake_kng.light.query_rerank_flags == [False, False, False, False]
    assert fake_kng.light.rerank_model_func.await_count == 1
    assert "graph-chunk" in {
        chunk["chunk_id"] for chunk in response.json()["context"]["chunks"]
    }


def test_expanded_retrieval_excludes_self_assessment_before_answering():
    auth_db = _ExpandedAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_server_api.get_auth_db", return_value=auth_db
    ):
        fake_kng = _ExpandedKng(root)
        fake_kng.light.include_excluded_chunk = True
        api, _ = create_api(fake_kng)
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            client.cookies.set("kng_session", "valid-token")
            response = client.post(
                "/api/v1/chats_openai/test/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "人事管理"}],
                    "stream": False,
                    "retrieval_mode": "expanded",
                    "knowledge_source": "kg",
                    "mode": "naive",
                    "include_self_assessment_reports": False,
                },
            )

    assert response.status_code == 200
    context = response.json()["context"]
    assert context["chunks"]
    assert all("自评报告" not in chunk["file_path"] for chunk in context["chunks"])
    assert all("自评报告" not in ref["file_path"] for ref in context["references"])
    assert "自评报告材料" not in fake_kng.light.answer_prompts[0]
