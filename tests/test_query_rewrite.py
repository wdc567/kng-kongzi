import pytest

from kng_app.query_rewrite import rewrite_query, rewrite_query_with_route


@pytest.mark.asyncio
async def test_exact_mode_bypasses_query_rewrite():
    calls = 0

    async def model_func(*args, **kwargs):
        nonlocal calls
        calls += 1
        return '{"query":"不应被使用"}'

    result = await rewrite_query(
        "必须逐字匹配的内容",
        model_func=model_func,
        retrieval_mode="exact",
    )

    assert result == "必须逐字匹配的内容"
    assert calls == 0


@pytest.mark.asyncio
async def test_semantic_mode_returns_one_rewritten_query_with_history():
    captured = {}

    async def model_func(prompt, **kwargs):
        captured["prompt"] = prompt
        return '{"query":"孔子学院的年度招生人数是多少"}'

    result = await rewrite_query(
        "它每年招多少人？",
        model_func=model_func,
        conversation_history=[
            {"role": "user", "content": "请介绍孔子学院。"},
            {"role": "assistant", "content": "孔子学院是一所教育机构。"},
        ],
    )

    assert result == "孔子学院的年度招生人数是多少"
    assert "请介绍孔子学院" in captured["prompt"]
    assert "只输出一条查询" in captured["prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model_output",
    [
        '{"queries":["查询一","查询二"]}',
        '["查询一","查询二"]',
        "- 查询一\n- 查询二",
        "这是一段普通回答，不是改写 JSON",
    ],
)
async def test_query_expansion_shaped_output_falls_back(model_output):
    async def model_func(*args, **kwargs):
        return model_output

    original = "查询设备故障原因"
    result = await rewrite_query(original, model_func=model_func)

    assert result == original


@pytest.mark.asyncio
async def test_dropped_protected_literals_fall_back_to_original():
    async def model_func(*args, **kwargs):
        return '{"query":"查询设备在该年度的额定功率"}'

    original = "查询 M-120 设备在 2024 年的 10kW 额定功率"
    result = await rewrite_query(original, model_func=model_func)

    assert result == original


@pytest.mark.asyncio
async def test_model_failure_falls_back_to_original():
    async def model_func(*args, **kwargs):
        raise RuntimeError("temporary model failure")

    original = "查询教师培训要求"
    result = await rewrite_query(original, model_func=model_func)

    assert result == original


@pytest.mark.asyncio
async def test_rewrite_can_select_graph_route_without_expanding_query():
    async def model_func(*args, **kwargs):
        return '{"query":"甲机构由哪个部门负责","need_graph":true}'

    result = await rewrite_query_with_route(
        "谁负责甲机构？",
        model_func=model_func,
    )

    assert result.query == "甲机构由哪个部门负责"
    assert result.need_graph is True
