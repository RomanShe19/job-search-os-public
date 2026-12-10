import json

import pytest

from resume_adaptation.errors import SourceSnapshotError
from resume_adaptation.hashing import stable_hash
from resume_adaptation.input_json import load_json_object, master_from_json


def test_load_json_object_rejects_oversized_input(tmp_path) -> None:
    path = tmp_path / "input.json"
    path.write_bytes(b"{" + b" " * 32 + b"}")
    with pytest.raises(ValueError, match="INPUT_SIZE_INVALID"):
        load_json_object(path, max_bytes=8)


def test_load_json_object_rejects_non_object_root(tmp_path) -> None:
    path = tmp_path / "input.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(ValueError, match="INPUT_ROOT_MUST_BE_OBJECT"):
        load_json_object(path)


def test_load_json_object_rejects_duplicate_keys() -> None:
    from pathlib import Path
    import tempfile

    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "input.json"
        path.write_text('{"master": {}, "master": {}}', encoding="utf-8")
        with pytest.raises(ValueError, match="INPUT_JSON_DUPLICATE_KEY:master"):
            load_json_object(path)


def test_load_json_object_rejects_nonfinite_values() -> None:
    from pathlib import Path
    import tempfile

    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "input.json"
        path.write_text('{"value": NaN}', encoding="utf-8")
        with pytest.raises(ValueError, match="INPUT_JSON_NONFINITE_VALUE"):
            load_json_object(path)


def test_master_from_json_preserves_section_identity() -> None:
    master = master_from_json(
        {
            "master_doc_id": "doc-1",
            "master_revision_id": "rev-1",
            "master_content_hash": "sha256:master",
            "facts": [
                {
                    "fact_id": "EXP-1",
                    "text": "Delivered B2B IT implementations.",
                    "source_locator": "master:experience:1",
                    "source_revision": "rev-1",
                    "section_id": "EXPERIENCE",
                }
            ],
        }
    )
    assert master.facts["EXP-1"].section_id == "EXPERIENCE"


def test_master_from_json_rejects_duplicate_fact_ids() -> None:
    fact = {
        "fact_id": "EXP-1",
        "text": "Delivered B2B IT implementations.",
        "source_locator": "master:experience:1",
        "source_revision": "rev-1",
        "section_id": "EXPERIENCE",
    }
    with pytest.raises(ValueError, match="MASTER_FACT_ID_INVALID_OR_DUPLICATE"):
        master_from_json(
            {
                "master_doc_id": "doc-1",
                "master_revision_id": "rev-1",
                "master_content_hash": "sha256:master",
                "facts": [fact, fact],
            }
        )


def test_master_from_json_rejects_null_required_fact_instead_of_stringifying() -> None:
    with pytest.raises(ValueError, match="REQUIRED_TEXT_INVALID:fact_id"):
        master_from_json(
            {
                "master_doc_id": "doc-1",
                "master_revision_id": "rev-1",
                "master_content_hash": "sha256:master",
                "facts": [
                    {
                        "fact_id": None,
                        "text": "Delivered B2B IT implementations.",
                        "source_locator": "master:experience:1",
                        "source_revision": "rev-1",
                    }
                ],
            }
        )


def test_master_from_json_rejects_string_instead_of_protected_term_array() -> None:
    with pytest.raises(ValueError, match="STRING_LIST_INVALID:technologies"):
        master_from_json(
            {
                "master_doc_id": "doc-1",
                "master_revision_id": "rev-1",
                "master_content_hash": "sha256:master",
                "facts": [
                    {
                        "fact_id": "EXP-1",
                        "text": "Delivered B2B IT implementations.",
                        "source_locator": "master:experience:1",
                        "source_revision": "rev-1",
                        "technologies": "Docker",
                    }
                ],
            }
        )


def test_master_paragraph_indices_reject_bool_coercion() -> None:
    with pytest.raises(ValueError, match="MASTER_PARAGRAPH_INDEX_INVALID"):
        master_from_json(
            {
                "documentId": "doc-1",
                "revisionId": "rev-1",
                "paragraphs": [
                    {
                        "text": "Delivery Manager",
                        "startIndex": True,
                        "endIndex": 20,
                    }
                ],
            }
        )


def test_master_paragraph_snapshot_is_bound_to_expected_content_hash() -> None:
    paragraphs = [
        {"text": "Delivery Manager", "startIndex": 1, "endIndex": 17, "tabId": "t.0"}
    ]
    normalized = [
        {"tab_id": "t.0", "start": 1, "end": 17, "text": "Delivery Manager"}
    ]
    expected = "sha256:" + stable_hash({"document_id": "doc-1", "paragraphs": normalized})
    snapshot = master_from_json(
        {"documentId": "doc-1", "revisionId": "rev-1", "paragraphs": paragraphs},
        expected_document_id="doc-1",
        expected_revision_id="rev-1",
        expected_content_hash=expected,
        require_paragraphs=True,
    )
    assert "sha256:" + snapshot.master_content_hash == expected


def test_master_paragraph_snapshot_rejects_tampered_text_under_same_revision() -> None:
    normalized = [
        {"tab_id": "t.0", "start": 1, "end": 17, "text": "Delivery Manager"}
    ]
    expected = "sha256:" + stable_hash({"document_id": "doc-1", "paragraphs": normalized})
    with pytest.raises(SourceSnapshotError, match="accepted pinned snapshot"):
        master_from_json(
            {
                "documentId": "doc-1",
                "revisionId": "rev-1",
                "paragraphs": [
                    {
                        "text": "Senior Delivery Manager",
                        "startIndex": 1,
                        "endIndex": 24,
                        "tabId": "t.0",
                    }
                ],
            },
            expected_document_id="doc-1",
            expected_revision_id="rev-1",
            expected_content_hash=expected,
            require_paragraphs=True,
        )
