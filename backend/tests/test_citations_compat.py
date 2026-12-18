"""Task 7.8: reading stored citations into the shared ``Citation`` shape.

Expected values are written from the stored input by hand: the legacy mapping
is document -> source_file, article -> section, page -> [page], chunk_id ->
chunk_id, index from the stored value or the 1-based position; snippet, score
and language were never stored, so they stay None.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.schemas.chat import Citation
from app.services.chat.citations_compat import citations_from_stored

CURRENT = {
    "index": 1,
    "chunk_id": "cs_bylaws.md#0001",
    "source_file": "cs_bylaws.md",
    "section": "Article 4: Graduation Requirements",
    "page_numbers": [3, 4],
    "snippet": "Students must complete 132 credit hours to graduate from CS.",
    "score": 0.91,
    "language": "en",
}


def test_current_shape_round_trips_unchanged() -> None:
    (citation,) = citations_from_stored([CURRENT])
    assert citation.model_dump(mode="json") == CURRENT


def test_current_shape_from_json_text() -> None:
    (citation,) = citations_from_stored(json.dumps([CURRENT]))
    assert citation.model_dump(mode="json") == CURRENT


def test_legacy_shape_is_mapped_without_inventing_values() -> None:
    stored = [
        {
            "document": "cs_new_bylaws_25.md",
            "article": "Course Prerequisites",
            "page": 27,
            "chunk_id": "cs_new_bylaws_25.md#0012",
        },
        {
            "document": "cs_new_bylaws_25.md",
            "article": "Study Plan",
            "page": 33,
            "chunk_id": "cs_new_bylaws_25.md#0041",
        },
    ]
    assert [c.model_dump(mode="json") for c in citations_from_stored(stored)] == [
        {
            "index": 1,
            "chunk_id": "cs_new_bylaws_25.md#0012",
            "source_file": "cs_new_bylaws_25.md",
            "section": "Course Prerequisites",
            "page_numbers": [27],
            "snippet": None,
            "score": None,
            "language": None,
        },
        {
            "index": 2,
            "chunk_id": "cs_new_bylaws_25.md#0041",
            "source_file": "cs_new_bylaws_25.md",
            "section": "Study Plan",
            "page_numbers": [33],
            "snippet": None,
            "score": None,
            "language": None,
        },
    ]


def test_legacy_shape_keeps_a_stored_index_and_missing_optional_fields() -> None:
    (citation,) = citations_from_stored(
        [{"index": 4, "document": "guide.md", "chunk_id": "guide.md#0003"}]
    )
    assert citation.index == 4
    assert citation.section is None
    assert citation.page_numbers is None


def test_future_extra_field_is_ignored() -> None:
    (citation,) = citations_from_stored([{**CURRENT, "verified": True}])
    assert citation.model_dump(mode="json") == CURRENT


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "not json",
        "{}",
        {"citations": []},
        [{"title": "unknown shape"}],
        [{"document": "guide.md"}],  # legacy without chunk_id
        [{"document": "guide.md", "chunk_id": "g#1", "page": "twelve"}],
        [{"document": "guide.md", "chunk_id": "g#1", "page": True}],
        [{**CURRENT, "index": 0}],
        ["just a string"],
        # one bad item spoils the row: no partial list
        [CURRENT, {"title": "unknown shape"}],
    ],
)
def test_unreadable_rows_become_an_empty_list(raw: object) -> None:
    assert citations_from_stored(raw) == []


def test_empty_list_stays_empty() -> None:
    assert citations_from_stored([]) == []
    assert citations_from_stored("[]") == []


def test_unreadable_row_logs_no_stored_values(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    citations_from_stored([{"document": "secret-file.md", "article": "Private"}])
    assert "secret-file.md" not in caplog.text
    assert "Private" not in caplog.text


def test_shared_model_dump_matches_stream_payload() -> None:
    citation = Citation.model_validate(CURRENT)
    assert citation.model_dump(mode="json") == citation.model_dump()
