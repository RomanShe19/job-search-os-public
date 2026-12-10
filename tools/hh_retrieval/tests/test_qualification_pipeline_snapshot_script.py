from __future__ import annotations

import base64
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_pipeline_snapshot_script_keeps_only_narrow_history_fields() -> None:
    path = ROOT / "scripts" / "mvpb-export-pipeline-snapshot.ps1"
    raw = path.read_bytes()
    text = raw.decode("ascii")

    encoded_headers = re.findall(r"ConvertFrom-Utf8Base64 '([^']+)'", text)
    decoded_headers = {
        base64.b64decode(value).decode("utf-8") for value in encoded_headers
    }
    required = {
        "ID пакета",
        "Компания",
        "Вакансия",
        "Ссылка на вакансию",
        "Готовность",
        "Этап",
        "Дата отклика",
        "Opportunity ID",
    }

    assert raw.isascii()
    assert decoded_headers == required
    assert "Import-Csv -LiteralPath $source -Encoding UTF8" in text
    assert "Google" not in text
    assert "OAuth" not in text
