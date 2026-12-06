"""Build decision-support and risk-warning prompts with evaluation criteria.

The material-to-indicator mapping comes from each school's evaluation Excel
file. Detailed requirements come from the project-root ``evaluation_rules.json``.
This module is deliberately independent from the retrieval pipeline so ordinary
chat requests remain unchanged.
"""

from __future__ import annotations

import math
import os
import re
import unicodedata
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from lightrag.utils import logger
from .office_file_converter import canonical_material_filename


_DECISION_PROMPT = """请对以下材料进行决策辅助分析，从以下五个维度进行评估：

1. **完整性**：各项指标是否都有对应材料支撑，是否存在缺失项
2. **规范性**：格式、签章、日期是否符合要求，是否符合标准模板
3. **准确性**：数据是否前后一致，计算是否正确
4. **真实性**：是否存在明显不合理之处，数据是否符合常理
5. **可溯源性**：关键数据能否追溯到原始凭证，引用是否清晰

请逐项分析并给出具体点评，指出优点和需要改进的地方。"""

_RISK_PROMPT = """请对以下材料进行风险预警分析，重点检查以下四个方面：

1. **内容错漏**：是否存在缺失关键信息、必填项为空、重要内容遗漏的情况
2. **前后矛盾**：同一指标在不同材料中的数据是否一致，是否存在逻辑冲突
3. **涉密泄密**：是否包含不应公开的敏感信息（如个人隐私、商业秘密、内部数据等）
4. **弄虚作假**：数据是否存在异常（如过于完美、不符合统计规律），逻辑是否通顺

请详细列出发现的所有风险点，并说明风险等级（高/中/低）和建议处理方式。"""


@dataclass(frozen=True)
class EvaluationPointRule:
    point_code: str
    point_index: int
    first_name: str
    second_name: str
    third_code: str
    third_name: str
    requirement: str
    is_key: bool
    note: str


@dataclass(frozen=True)
class MatchedEvaluationPoint:
    file_name: str
    point_name: str
    rule: EvaluationPointRule


def _normalize_label(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", text).casefold()


def load_evaluation_rules_json(json_path: str | Path) -> tuple[EvaluationPointRule, ...]:
    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    points = payload.get("points", [])
    return tuple(EvaluationPointRule(**point) for point in points)


def find_evaluation_rules_json(project_root: str | Path) -> Path | None:
    configured = os.environ.get("KNG_EVALUATION_RULES_JSON", "").strip()
    if configured:
        configured_path = Path(configured).expanduser()
        if not configured_path.is_absolute():
            configured_path = Path(project_root) / configured_path
        if configured_path.is_file():
            return configured_path.resolve()
        logger.warning(
            "Configured KNG_EVALUATION_RULES_JSON does not exist: %s",
            configured_path,
        )

    default_path = Path(project_root) / "evaluation_rules.json"
    if default_path.is_file():
        return default_path.resolve()

    return None


def _is_evaluation_point_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, float) and math.isnan(value):
        return False
    text = str(value).strip()
    if not text or text.casefold() == "nan":
        return False
    # Existing school workbooks use 28 as the empty placeholder.
    return text != "28"


def _select_school_excel_files(
    excel_files: Iterable[str | Path],
    file_path: str,
) -> list[Path]:
    normalized_path = file_path.replace("\\", "/").lstrip("/")
    school_name = normalized_path.split("/", 1)[0] if normalized_path else ""
    paths = [Path(path) for path in excel_files]
    school_paths = [path for path in paths if path.parent.name == school_name]
    return school_paths or paths


def match_evaluation_points(
    file_path: str,
    excel_files: Iterable[str | Path],
    rules: Iterable[EvaluationPointRule],
) -> list[MatchedEvaluationPoint]:
    import pandas as pd

    requested_name = Path(file_path.replace("\\", "/")).name
    requested_key = canonical_material_filename(requested_name)
    rules_by_third_and_index = {
        (_normalize_label(rule.third_name), rule.point_index): rule
        for rule in rules
    }
    matched: list[MatchedEvaluationPoint] = []
    seen: set[tuple[str, str]] = set()

    for excel_file in _select_school_excel_files(excel_files, file_path):
        try:
            dataframe = pd.read_excel(excel_file)
        except Exception as error:
            logger.warning(
                "Failed to read evaluation mapping workbook %s: %s",
                excel_file,
                error,
            )
            continue

        for _, row in dataframe.iterrows():
            source_name = row.get("文件名")
            if source_name is None or (
                isinstance(source_name, float) and math.isnan(source_name)
            ):
                continue
            if canonical_material_filename(str(source_name)) != requested_key:
                continue

            third_name = str(row.get("三级指标") or "").strip()
            for point_index in range(1, 10):
                point_name = row.get(f"评估点{point_index}")
                if not _is_evaluation_point_value(point_name):
                    continue
                rule = rules_by_third_and_index.get(
                    (_normalize_label(third_name), point_index)
                )
                if rule is None:
                    logger.warning(
                        "No detailed evaluation rule for file=%s, "
                        "third_indicator=%s, point_index=%s",
                        file_path,
                        third_name,
                        point_index,
                    )
                    continue
                deduplication_key = (rule.point_code, _normalize_label(point_name))
                if deduplication_key in seen:
                    continue
                seen.add(deduplication_key)
                matched.append(
                    MatchedEvaluationPoint(
                        file_name=requested_name,
                        point_name=str(point_name).strip(),
                        rule=rule,
                    )
                )

    return sorted(
        matched,
        key=lambda item: tuple(
            int(part) for part in item.rule.point_code.split(".")
        ),
    )


def _format_evaluation_context(
    file_paths: Iterable[str],
    excel_files: Iterable[str | Path],
    rules: tuple[EvaluationPointRule, ...],
) -> str:
    sections: list[str] = []
    excel_paths = tuple(excel_files)
    for file_path in file_paths:
        matches = match_evaluation_points(file_path, excel_paths, rules)
        file_name = Path(file_path.replace("\\", "/")).name
        if not matches:
            sections.append(
                f"材料：{file_name}\n"
                "未找到该材料对应的具体评估点。请仅按通用分析要求进行判断，"
                "不要推断未提供的指标要求。"
            )
            continue

        lines = [f"材料：{file_name}"]
        for index, match in enumerate(matches, start=1):
            rule = match.rule
            lines.extend(
                [
                    f"{index}. 评估点代码：{rule.point_code}",
                    (
                        f"   指标层级：{rule.first_name} > {rule.second_name} > "
                        f"{rule.third_code} {rule.third_name}"
                    ),
                    f"   评估点：{match.point_name}",
                    f"   基本要求：{rule.requirement}",
                    f"   重要评估点：{'是（★）' if rule.is_key else '否'}",
                ]
            )
            if rule.note:
                lines.append(f"   备注：{rule.note}")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def build_analysis_prompt(
    analysis_type: str,
    file_paths: Iterable[str],
    excel_files: Iterable[str | Path],
    project_root: str | Path,
    *,
    rules_path: str | Path | None = None,
) -> str:
    """Return the original analysis template plus relevant detailed criteria."""
    if analysis_type == "decision":
        base_prompt = _DECISION_PROMPT
    elif analysis_type == "risk":
        base_prompt = _RISK_PROMPT
    else:
        raise ValueError(f"Unsupported analysis type: {analysis_type}")

    source_path = (
        Path(rules_path)
        if rules_path is not None
        else find_evaluation_rules_json(project_root)
    )
    if source_path is None:
        evaluation_context = (
            "未找到评估规则 JSON 文件。请仅按通用分析要求进行判断，"
            "不要推断具体评估点要求。"
        )
    else:
        try:
            rules = load_evaluation_rules_json(source_path)
            evaluation_context = _format_evaluation_context(
                file_paths,
                excel_files,
                rules,
            )
        except Exception as error:
            logger.warning("Failed to build dynamic evaluation context: %s", error)
            evaluation_context = (
                "评估点详细信息加载失败。请仅按通用分析要求进行判断，"
                "不要推断具体评估点要求。"
            )

    framework_name = (
        "完整性、规范性、准确性、真实性、可溯源性五个维度"
        if analysis_type == "decision"
        else "内容错漏、前后矛盾、涉密泄密、弄虚作假四个方面"
    )
    closing_requirement = (
        "最后给出综合判断、主要优点、待改进事项及行动优先级。"
        if analysis_type == "decision"
        else "最后汇总高/中/低风险，给出总体风险判断和处置优先级。"
    )

    return f"""{base_prompt}

【分析层级与输出结构（必须遵守）】
1. 上述“{framework_name}”是回答的主体框架，必须按原顺序逐项展开，不得省略、合并或改成以评估点为章节的结构；
2. 每个维度/方面都要结合材料给出事实证据、判断理由和可执行建议，不能只复述评估要求或做关键词对照；
3. 评估点只用于帮助识别重点、校准判断和补充依据，不是回答的主导框架。即使只匹配到一个评估点，也必须独立审视材料全貌，不得把整篇回答写成单一评估点的达标审核；
4. 某个评估点若只与部分维度相关，只在相关维度中自然引用；不得为了覆盖评估点而牵强套用到所有维度；
5. {closing_requirement}

【本次材料对应的评估依据】（辅助参考，非回答结构）
{evaluation_context}

【评估参考的使用边界】
1. 仅在确有关系时引用评估点代码、名称或基本要求，并说明它如何影响当前维度的判断；
2. 需要判断支撑程度时，可使用“充分支撑、部分支撑、不支撑、证据不足”，但不要逐个评估点机械生成独立报告；
3. 未在当前材料中发现证据，不等于学校不存在相应制度或工作；
4. 所有结论必须引用当前材料中的具体内容，不得编造事实，也不得把评估要求本身当作材料已经做到的事实；
5. 一个材料对应多个评估点时，应综合运用这些参考，但仍须保持原五维/四维主体结构。"""
