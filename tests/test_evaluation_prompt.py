import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from kng_app.evaluation_prompt import build_analysis_prompt


def _write_rules(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "points": [
                    {
                        "point_code": "1.1.1.1",
                        "point_index": 1,
                        "first_name": "一、顶层设计",
                        "second_name": "1.1发展定位",
                        "third_code": "1.1.1",
                        "third_name": "办学地位",
                        "requirement": "学校坚持党的全面领导，守住办学底线。",
                        "is_key": True,
                        "note": "需要文件、制度和落实举措支撑。",
                    },
                    {
                        "point_code": "2.1.1.2",
                        "point_index": 2,
                        "first_name": "二、队伍建设",
                        "second_name": "2.1管理队伍",
                        "third_code": "2.1.1",
                        "third_name": "中方院长选派及保障",
                        "requirement": "每所孔院应有足够的院长人才储备。",
                        "is_key": True,
                        "note": "",
                    },
                ],
                "special_sections": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_decision_prompt_injects_all_mapped_points_and_ignores_placeholder(
    tmp_path,
):
    rules_path = tmp_path / "evaluation_rules.json"
    _write_rules(rules_path)
    excel_path = tmp_path / "School A" / "mapping.xlsx"
    dataframe = pd.DataFrame(
        [
            {
                "文件名": "report.doc",
                "三级指标": "办学地位",
                "评估点1": "坚持守住底线",
                "评估点2": 28,
            },
            {
                "文件名": "report.docx",
                "三级指标": "中方院长选派及保障",
                "评估点1": 28,
                "评估点2": "院长人才储备",
            },
        ]
    )

    with patch("pandas.read_excel", return_value=dataframe):
        prompt = build_analysis_prompt(
            "decision",
            ["/School A/1.1.1.1-坚持守住底线/report.docx"],
            [excel_path],
            tmp_path,
            rules_path=rules_path,
        )

    assert "完整性" in prompt
    assert "1.1.1.1" in prompt
    assert "学校坚持党的全面领导，守住办学底线。" in prompt
    assert "2.1.1.2" in prompt
    assert "每所孔院应有足够的院长人才储备。" in prompt
    assert "评估点：28" not in prompt
    assert "五个维度”是回答的主体框架" in prompt
    assert "不得把整篇回答写成单一评估点的达标审核" in prompt
    assert "评估依据】（辅助参考，非回答结构）" in prompt


def test_risk_prompt_keeps_backend_template_and_dynamic_criteria(tmp_path):
    rules_path = tmp_path / "evaluation_rules.json"
    _write_rules(rules_path)
    excel_path = tmp_path / "School A" / "mapping.xlsx"
    dataframe = pd.DataFrame(
        [
            {
                "文件名": "report.docx",
                "三级指标": "办学地位",
                "评估点1": "坚持守住底线",
            }
        ]
    )

    with patch("pandas.read_excel", return_value=dataframe):
        prompt = build_analysis_prompt(
            "risk",
            ["/School A/1.1.1.1-坚持守住底线/report.docx"],
            [excel_path],
            tmp_path,
            rules_path=rules_path,
        )

    assert "内容错漏" in prompt
    assert "涉密泄密" in prompt
    assert "评估点：坚持守住底线" in prompt
    assert "重要评估点：是（★）" in prompt
    assert "四个方面”是回答的主体框架" in prompt
    assert "最后汇总高/中/低风险" in prompt


def test_prompt_falls_back_safely_when_file_has_no_mapping(tmp_path):
    rules_path = tmp_path / "evaluation_rules.json"
    _write_rules(rules_path)
    excel_path = tmp_path / "School A" / "mapping.xlsx"

    with patch("pandas.read_excel", return_value=pd.DataFrame()):
        prompt = build_analysis_prompt(
            "decision",
            ["/School A/unmapped.docx"],
            [excel_path],
            tmp_path,
            rules_path=rules_path,
        )

    assert "未找到该材料对应的具体评估点" in prompt
    assert "不要推断未提供的指标要求" in prompt
