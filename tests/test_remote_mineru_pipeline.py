import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from raganything.parser import MineruParser


def test_remote_pipeline_auto_result_is_saved_where_reader_can_find_it():
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        source = root / "report.pdf"
        source.write_bytes(b"%PDF-1.4\n%%EOF\n")
        output_dir = root / "output"

        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "backend": "pipeline",
            "results": {
                "report": {
                    "md_content": "Remote pipeline text",
                    "content_list": json.dumps(
                        [
                            {
                                "type": "text",
                                "text": "Remote pipeline text",
                                "page_idx": 0,
                            }
                        ]
                    ),
                }
            },
        }

        with patch("httpx.post", return_value=response) as post:
            MineruParser._convert_via_service(
                input_path=source,
                output_dir=output_dir,
                file_stem="report",
                api_url="http://mineru.example:8000",
                method="auto",
            )

        assert post.call_args.kwargs["data"]["backend"] == "pipeline"
        assert (output_dir / "report" / "auto" / "report.md").is_file()
        assert (output_dir / "report" / "auto" / "report_content_list.json").is_file()

        content_list, markdown = MineruParser()._read_output_files(
            output_dir, "report", method="auto"
        )
        assert markdown == "Remote pipeline text"
        assert content_list == [
            {"type": "text", "text": "Remote pipeline text", "page_idx": 0}
        ]
