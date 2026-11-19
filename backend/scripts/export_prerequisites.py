"""Export structured prerequisites from the course-description tables in Markdown.

OVERVIEW
--------
The bylaws PDF contains four prerequisite charts as images. The extractor can
only see their captions. The same prerequisite relationships are written out in
the per-course description tables ("Course Code / Course Title / Prerequisite"),
which are ordinary Markdown. This script reads those tables and writes one JSON
file with:

    * the course code, title and prerequisite text;
    * the parsed AND-of-OR groups (same model as ``app.services.prereq_parser``);
    * class-standing / credit-hour conditions and non-course alternatives;
    * a coverage summary and any referenced code that has no description block.

It does not OCR the image charts and does not touch the database. Run it after
extraction; use the JSON for prerequisite questions or as a check against the
academic-plan loader.

USAGE (from ``backend/``)
-------------------------
    python -m scripts.export_prerequisites \\
        -i data/extracted/cs_new_bylaws_25.md \\
        -o data/extracted/cs_new_bylaws_25.prerequisites.json

Omit ``-o`` to write ``<input>.prerequisites.json`` next to the input file.
``--check`` exits 1 when a referenced course has no description block.

EXIT CODES
----------
    0  export written (and every referenced code has a description block, with --check)
    1  a referenced code has no description block, with --check
    2  input file not found
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.course_descriptions import (  # noqa: E402
    build_index,
    index_as_dict,
    prerequisite_report,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="export_prerequisites", description=__doc__.split("\n")[0]
    )
    p.add_argument(
        "-i", "--input", required=True, type=Path, help="Extracted .md file."
    )
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output .json path (default: <input>.prerequisites.json).",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 when a prerequisite references a course with no description block.",
    )
    return p


def run(args: argparse.Namespace) -> int:
    if not args.input.is_file():
        print(f"input file not found: {args.input}", file=sys.stderr)
        return 2

    text = args.input.read_text(encoding="utf-8")
    index = build_index(text)
    report = prerequisite_report(index)
    output = args.output or args.input.with_suffix(".prerequisites.json")
    payload = index_as_dict(index, source_file=args.input.name)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"wrote {output}")
    print(
        "description blocks: {description_blocks} | with course edges: "
        "{with_course_edges} | conditions only: {conditions_only} | "
        "non-course text only: {non_course_text_only} | empty: {empty}".format(
            **report
        )
    )
    print(
        "referenced courses: {referenced_courses} | without a description block: "
        "{missing}".format(
            referenced_courses=report["referenced_courses"],
            missing=", ".join(report["missing_descriptions"]) or "none",
        )
    )
    if args.check and report["missing_descriptions"]:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
