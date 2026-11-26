"""Tests for the course-description prerequisite reader (P4).

The bylaws prerequisite charts are images, so the pipeline uses the per-course
description tables instead. These tests pin the reader's block boundaries and
the parsed output for the shapes found in ``cs_new_bylaws_25.md``.
"""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from app.ingestion.course_descriptions import (
    build_index,
    description_blocks,
    index_as_dict,
    prerequisite_report,
)
from scripts.export_prerequisites import run

SEP = "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"


def _block(
    code: str,
    title: str,
    prereq: str,
    *,
    title_extra: str = "",
    prereq_extra: str = "",
    aim_first_cell: bool = True,
) -> list[str]:
    lines = [
        f"|  | Course Code: |  | {code} |  |  | Course Title: |  | {title} |  |",
        SEP,
    ]
    if title_extra:
        lines.append(f"|  |  |  |  |  |  |  |  | {title_extra} |  |")
    lines.append(f"|  | Prerequisite: |  | {prereq} |  |  |  |  |  |  |")
    if prereq_extra:
        lines.append(f"|  |  |  | {prereq_extra} |  |  |  |  |  |  |")
    if aim_first_cell:
        lines.append("| Course Aim: |  |  |  |  |  |  |  |  |  |")
    else:
        lines.append("|  | Course Aim and Contents |  |  |  |  |  |  |  |  |")
    lines.append("| Aim text that must not become a prerequisite. |  |  |  |  |  |")
    return lines


def test_description_block_reads_wrapped_title_and_prerequisite() -> None:
    lines = _block(
        "CSC 313",
        "Operating Systems",
        "CSC 212 Computer Architecture or",
        title_extra="",
        prereq_extra="BMD 241 Logic Design and Computer Architecture",
    )
    blocks = description_blocks(lines)
    title, prereq, line = blocks["CSC 313"]
    assert title == "Operating Systems"
    assert prereq == (
        "CSC 212 Computer Architecture or "
        "BMD 241 Logic Design and Computer Architecture"
    )
    assert line == 1


def test_description_block_stops_at_aim_in_a_non_first_cell() -> None:
    lines = _block(
        "SSCI 101",
        "Selected Topics in Egyptian and",
        "High School certificate or equivalent",
        title_extra="Arab Heritage",
        aim_first_cell=False,
    )
    blocks = description_blocks(lines)
    title, prereq, _ = blocks["SSCI 101"]
    assert title == "Selected Topics in Egyptian and Arab Heritage"
    assert prereq == "High School certificate or equivalent"


def test_block_without_a_course_code_is_skipped() -> None:
    lines = [
        "|  | Course Code: |  |  |  |  | Course Title: |  | Deep Learning |  |",
        SEP,
        "|  | Prerequisite: |  | AIS 201 Machine Learning |  |  |  |  |  |  |",
        "| Course Aim: |  |  |  |  |  |  |  |  |  |",
    ]
    assert description_blocks(lines) == {}


def test_course_code_header_without_a_colon_is_read() -> None:
    lines = [
        "| Course Code |  |  | SSCI 102 |  | Course Title: |  | Selected Topics |  |",
        SEP,
        "|  |  |  |  |  |  |  | World Cultures |  |",
        "|  | Prerequisite: |  | High School certificate or equivalent |  |  |  |  |",
        "| Course Aim and Contents |  |  |  |  |  |  |  |",
    ]
    title, prereq, _ = description_blocks(lines)["SSCI 102"]
    assert title == "Selected Topics World Cultures"
    assert prereq == "High School certificate or equivalent"


def test_code_on_the_row_after_the_header_is_read() -> None:
    lines = [
        "|  | Course Code: |  |  |  | Course Title: | Deep Learning |",
        SEP,
        "|  | AIS 303 |  |  |  |  |  |",
        "|  | Prerequisite: |  | AIS 301 - Machine Learning |  |  |",
        "| Course Aim: |  |  |  |  |  |",
    ]
    title, prereq, _ = description_blocks(lines)["AIS 303"]
    assert title == "Deep Learning"
    assert prereq == "AIS 301 - Machine Learning"


def test_split_course_and_title_header_is_merged() -> None:
    lines = [
        "|  | Course |  | CSEC 422 |  |  | Course |  |  | Secure Code |  |",
        SEP,
        "|  | Code: |  |  |  |  | Title: |  |  | Development |  |",
        "| Prerequisite: |  |  |  | CSEC 211 Introduction to Cybersecurity |  |  |  |",
        "|  |  |  |  | and CSC 306 Web and Mobile |  |  |  |  |",
        "| Course Aim: |  |  |  |  |  |  |  |  |",
    ]
    title, prereq, _ = description_blocks(lines)["CSEC 422"]
    assert title == "Secure Code Development"
    assert prereq == (
        "CSEC 211 Introduction to Cybersecurity and CSC 306 Web and Mobile"
    )


def test_requirement_table_header_is_not_a_description_block() -> None:
    lines = [
        "| Course | Course Title | Contact Hours |  |  | Credit | Prerequisite |",
        "| Code |  | Lecture | Tutorial | Lab | Hours |  |",
        SEP,
        "| CSC 101 | Introduction | 2 | 2 | 0 | 3 | None |",
    ]
    assert description_blocks(lines) == {}


def test_index_parses_or_group() -> None:
    lines = _block(
        "CSC 313",
        "Operating Systems",
        "CSC 212 Computer Architecture or BMD 241 Logic Design",
    )
    index = build_index("\n".join(lines))
    item = index["CSC 313"]
    assert item.parsed.group_codes() == [["CSC 212", "BMD 241"]]


def test_index_parses_standing_and_credit_conditions() -> None:
    standing = build_index(
        "\n".join(_block("CSC 291", "Training I", "Sophomore Standing"))
    )["CSC 291"]
    assert standing.parsed.groups == ()
    assert standing.parsed.min_standing == "Sophomore"

    credits = build_index(
        "\n".join(
            _block("CSC 493", "Senior Project I", "Completing 87 Credit Hours or more.")
        )
    )["CSC 493"]
    assert credits.parsed.groups == ()
    assert credits.parsed.min_credits == 87


def test_index_parses_non_course_text() -> None:
    index = build_index(
        "\n".join(
            _block("MATH 120", "Pre-Calculus", "High School certificate (Science Section)")
        )
    )
    assert index["MATH 120"].parsed.non_course_text == (
        "High School certificate (Science Section)"
    )


def test_report_counts_and_missing_descriptions() -> None:
    text = "\n".join(
        _block("CSC 313", "Operating Systems", "CSC 212 or AIS 303")
        + _block("CSC 212", "Computer Architecture", "None")
        + _block("CSC 291", "Training I", "Sophomore Standing")
        + _block("MATH 120", "Pre-Calculus", "High School certificate")
        + _block("ENGL 001", "Intensive English", "---")
    )
    index = build_index(text)
    report = prerequisite_report(index)
    assert report["description_blocks"] == 5
    assert report["with_course_edges"] == 1
    assert report["conditions_only"] == 1
    assert report["non_course_text_only"] == 1
    assert report["empty"] == 2
    assert report["missing_descriptions"] == ["AIS 303"]


def test_index_as_dict_is_json_ready() -> None:
    index = build_index(
        "\n".join(_block("CSC 313", "Operating Systems", "CSC 212 or BMD 241"))
    )
    payload = index_as_dict(index, source_file="bylaws.md")
    assert payload["source_file"] == "bylaws.md"
    assert "image-only prerequisite charts" in payload["ignored"]
    assert payload["summary"]["description_blocks"] == 1
    item = payload["courses"]["CSC 313"]
    assert item["groups"] == [["CSC 212", "BMD 241"]]
    assert item["source_line"] == 1
    json.dumps(payload)  # must not raise


def test_export_script_writes_json_and_check_reports_missing(tmp_path: Path) -> None:
    source = tmp_path / "bylaws.md"
    source.write_text(
        "\n".join(
            _block("CSC 313", "Operating Systems", "CSC 212 or AIS 303")
            + _block("CSC 212", "Computer Architecture", "None")
        ),
        encoding="utf-8",
    )
    output = tmp_path / "prereqs.json"
    args = Namespace(input=source, output=output, check=True)
    assert run(args) == 1
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["summary"]["missing_descriptions"] == ["AIS 303"]
    assert payload["courses"]["CSC 313"]["groups"] == [["CSC 212", "AIS 303"]]


def test_export_script_check_passes_when_all_references_are_described(
    tmp_path: Path,
) -> None:
    source = tmp_path / "bylaws.md"
    source.write_text(
        "\n".join(
            _block("CSC 313", "Operating Systems", "CSC 212")
            + _block("CSC 212", "Computer Architecture", "None")
        ),
        encoding="utf-8",
    )
    output = tmp_path / "prereqs.json"
    args = Namespace(input=source, output=output, check=True)
    assert run(args) == 0
    assert output.is_file()
