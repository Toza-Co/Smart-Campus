"""Group course codes into courses and write them to PostgreSQL.

OVERVIEW
--------
``course_codes`` is pure: it parses and normalizes text.  This module is the
ingestion side.  It answers one question: *which codes belong to the same
course?*

Codes are grouped by three independent rules:

1. **identity** - spelling variants and program variants:
   ``CSCI 205`` and ``CSC 205`` are one course, and ``MATH 211I`` is the AI
   program's code for ``MATH 211``.
2. **slash cells** - the registrar export uses ``/`` for equivalent or
   cross-listed codes: ``HUMA001/101`` and ``CSCI207/ECEN204``.
3. **explicit aliases** - arbitrary pairs in ``data/course_aliases.csv``:
   ``HUMA 101`` -> ``HUMA 001``.

Grouping is done in memory first (``group_course_codes``), then
``sync_courses`` writes one ``courses`` row per group and one ``course_codes``
row per code.  The canonical code of a group is the identity of its first code;
for ``CSCI 205`` that is ``CSC 205`` and ``CSCI 205`` becomes an alias row.

ALIAS FILE
----------
``backend/data/course_aliases.csv`` has a header and two columns::

    primary,alias
    HUMA 001,HUMA 101

Blank lines and lines starting with ``#`` are ignored.  The file is optional;
when it is missing the grouping still handles identity, program suffixes and
slash cells.  An alias may occur only once (it belongs to exactly one course).
"""

from __future__ import annotations

import csv
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.course_codes import (
    build_alias_map,
    course_identity,
    normalize_course_code,
    parse_course_codes,
    program_for_code,
)

logger = logging.getLogger("smartcampus.course_registry")

DEFAULT_ALIASES_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "course_aliases.csv"
)


# --------------------------------------------------------------------------- #
# Alias data
# --------------------------------------------------------------------------- #
def load_alias_pairs(path: Path | None = None) -> list[tuple[str, str]]:
    """Read ``(primary, alias)`` pairs from a CSV file.

    The header is optional.  Comments start with ``#``.  The first two columns
    are used; extra columns are ignored.
    """
    source = path or DEFAULT_ALIASES_PATH
    if not source.is_file():
        return []

    pairs: list[tuple[str, str]] = []
    with source.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.reader(handle):
            if not row or not any(cell.strip() for cell in row):
                continue
            if row[0].lstrip().startswith("#"):
                continue
            primary, alias = row[0].strip(), row[1].strip() if len(row) > 1 else ""
            if not primary or not alias:
                continue
            if primary.lower() in {"primary", "course_code", "code"}:
                continue  # header
            pairs.append((primary, alias))
    return pairs


def alias_map(path: Path | None = None) -> dict[str, str]:
    """Normalized ``{alias code: primary code}`` from the alias file."""
    pairs = load_alias_pairs(path)
    mapping = build_alias_map(pairs)
    if len(mapping) != len(pairs):
        raise ValueError(
            f"{path or DEFAULT_ALIASES_PATH}: an alias is listed more than once"
        )
    return mapping


# --------------------------------------------------------------------------- #
# Pure grouping
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CodeGroup:
    """One course represented by one or more codes."""

    canonical_code: str
    codes: tuple[str, ...]  # canonical code first, then aliases


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def add(self, node: str) -> None:
        self.parent.setdefault(node, node)

    def find(self, node: str) -> str:
        self.add(node)
        root = node
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[node] != node:
            nxt = self.parent[node]
            self.parent[node] = root
            node = nxt
        return root

    def union(self, left: str, right: str) -> None:
        left_root, right_root = self.find(left), self.find(right)
        if left_root != right_root:
            self.parent[right_root] = left_root


def group_course_codes(
    raw_codes: Iterable[str],
    aliases: Mapping[str, str] | None = None,
) -> list[CodeGroup]:
    """Group raw code cells into courses.

    ``raw_codes`` may contain a plain code, a slash cell, or a code that is only
    known through the alias file.  Invalid cells (``CSC 3xx``, free text) are
    ignored; the loaders only pass real codes to this function.

    The return value is deterministic: groups appear in input order and the
    canonical code is the identity of the first code that created the group.
    """
    uf = _UnionFind()
    preferred: list[str] = []

    for raw in raw_codes:
        parsed = parse_course_codes(raw)
        if not parsed:
            continue

        for code in parsed:
            uf.add(code.code)
            uf.add(code.identity)
            uf.union(code.code, code.identity)

        # All codes in one slash cell are the same course.
        first = parsed[0]
        for code in parsed[1:]:
            uf.union(first.code, code.code)

        # Apply one explicit alias hop to every code in the cell.
        for code in parsed:
            target = (aliases or {}).get(code.code)
            if not target:
                continue
            uf.add(target)
            target_identity = course_identity(target)
            uf.add(target_identity)
            uf.union(target, target_identity)
            uf.union(code.code, target)

        # Prefer an explicit alias target, otherwise the first code's identity.
        first_target = (aliases or {}).get(first.code)
        preferred.append(
            course_identity(first_target) if first_target else first.identity
        )

    groups: dict[str, list[str]] = {}
    for node in uf.parent:
        groups.setdefault(uf.find(node), []).append(node)

    by_root: dict[str, CodeGroup] = {}
    for pref in preferred:
        root = uf.find(pref)
        if root in groups and root not in by_root:
            canonical = pref
            members = sorted(set(groups[root]) - {canonical})
            by_root[root] = CodeGroup(canonical, (canonical, *members))

    # Any component that never had a preferred code (should not happen) still
    # gets a deterministic canonical code.
    for root, members in groups.items():
        if root in by_root:
            continue
        canonical = sorted(members)[0]
        by_root[root] = CodeGroup(
            canonical, (canonical, *sorted(set(members) - {canonical}))
        )

    # Keep the order in which groups first appeared in the input.
    order: list[str] = []
    seen: set[str] = set()
    for pref in preferred:
        root = uf.find(pref)
        if root not in seen:
            seen.add(root)
            order.append(root)
    for root in groups:
        if root not in seen:
            seen.add(root)
            order.append(root)
    return [by_root[root] for root in order]


# --------------------------------------------------------------------------- #
# Database writer
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CourseSpec:
    """One code to write, with optional catalog metadata."""

    code: str
    title: str | None = None
    default_credits: Decimal | None = None
    is_stub: bool = False


@dataclass(frozen=True)
class CourseMerge:
    """A merge of existing course rows into one survivor."""

    survivor_id: int
    merged_ids: tuple[int, ...]
    canonical_code: str


@dataclass
class CourseSyncResult:
    code_to_course_id: dict[str, int]
    created_codes: list[str]
    stub_codes: list[str]
    merged: list[CourseMerge] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)


_ATTACH_CODE_SQL = (
    "INSERT INTO course_codes (code, course_id, is_primary, program_code) "
    "VALUES ($1, $2, $3, $4) "
    "ON CONFLICT (code) DO UPDATE SET "
    "course_id = EXCLUDED.course_id, "
    "program_code = COALESCE(course_codes.program_code, EXCLUDED.program_code)"
)

_RELATION_SQL = (
    "INSERT INTO course_relations (left_code, right_code, kind, source) "
    "VALUES ($1, $2, $3, $4) "
    "ON CONFLICT (left_code, right_code, kind) DO UPDATE SET "
    "source = COALESCE(EXCLUDED.source, course_relations.source)"
)


def _relation_kind(
    code: str,
    canonical: str,
    aliases: Mapping[str, str] | None,
    slash_pairs: set[frozenset[str]],
) -> str:
    """Best explanation for why ``code`` and ``canonical`` are one course."""
    if program_for_code(code):
        return "program_variant"
    if course_identity(code) == course_identity(canonical):
        return "identity"
    if frozenset((code, canonical)) in slash_pairs:
        return "cross_list"
    if aliases and code in aliases:
        return "explicit_alias"
    return "identity"


def _pick_survivor(
    course_ids: list[int],
    canonical_by_id: Mapping[int, str],
    is_stub_by_id: Mapping[int, bool],
    group_codes: tuple[str, ...],
) -> int:
    """Prefer a real catalog course whose canonical code is in the group."""
    real = [cid for cid in course_ids if not is_stub_by_id.get(cid, False)]
    candidates = real or list(course_ids)
    for cid in candidates:
        if canonical_by_id.get(cid) in group_codes:
            return cid
    return min(candidates)


async def _merge_courses(conn: Any, survivor: int, loser: int) -> None:
    """Re-point every reference from ``loser`` to ``survivor``, then delete it."""
    # Move non-primary codes first, then the primary code. The survivor keeps
    # its own primary until sync_courses applies the final primary update.
    await conn.execute(
        "UPDATE course_codes SET course_id = $1, is_primary = FALSE "
        "WHERE course_id = $2 AND NOT is_primary",
        survivor,
        loser,
    )
    await conn.execute(
        "UPDATE course_codes SET course_id = $1, is_primary = FALSE "
        "WHERE course_id = $2 AND is_primary",
        survivor,
        loser,
    )

    # Enrollment attempts can collide under the course-based unique key. Keep
    # the survivor attempt (same student/term/component/section), drop the loser.
    await conn.execute(
        "DELETE FROM enrollments e "
        "USING enrollments s "
        "WHERE e.course_id = $2 AND s.course_id = $1 "
        "  AND e.student_id = s.student_id AND e.term_id = s.term_id "
        "  AND e.sub_type = s.sub_type AND e.section = s.section",
        survivor,
        loser,
    )
    await conn.execute(
        "UPDATE enrollments SET course_id = $1 WHERE course_id = $2",
        survivor,
        loser,
    )

    # The group and its edges reference (group_id, course_id) together. Move
    # both in one statement so the composite foreign key is valid at statement
    # end. Delete edges that would become self-prerequisites first: the check
    # constraint fires per row and cannot wait for the cleanup below.
    await conn.execute(
        "DELETE FROM course_prerequisites "
        "WHERE course_id = $1 AND requires_course_id = $2",
        loser,
        survivor,
    )
    await conn.execute(
        "WITH moved AS ("
        "  UPDATE prerequisite_groups SET course_id = $1 "
        "  WHERE course_id = $2 RETURNING group_id"
        ") "
        "UPDATE course_prerequisites SET course_id = $1 "
        "WHERE group_id IN (SELECT group_id FROM moved)",
        survivor,
        loser,
    )
    # A group can end up with two edges that now require the same course.
    await conn.execute(
        "DELETE FROM course_prerequisites p "
        "USING course_prerequisites s "
        "WHERE p.requires_course_id = $2 AND s.requires_course_id = $1 "
        "  AND p.group_id = s.group_id",
        survivor,
        loser,
    )
    # An edge owned by the survivor that requires the loser would become a
    # self-prerequisite after the update.
    await conn.execute(
        "DELETE FROM course_prerequisites "
        "WHERE course_id = $1 AND requires_course_id = $2",
        survivor,
        loser,
    )
    await conn.execute(
        "UPDATE course_prerequisites SET requires_course_id = $1 "
        "WHERE requires_course_id = $2",
        survivor,
        loser,
    )
    # Moving a group to the survivor can turn an edge into a self-prerequisite,
    # which the schema rejects.
    await conn.execute(
        "DELETE FROM course_prerequisites "
        "WHERE course_id = $1 AND requires_course_id = $1",
        survivor,
    )

    # One condition row per course. The survivor wins if both exist.
    await conn.execute(
        "DELETE FROM course_prerequisite_conditions "
        "WHERE course_id = $2 AND EXISTS ("
        "  SELECT 1 FROM course_prerequisite_conditions WHERE course_id = $1"
        ")",
        survivor,
        loser,
    )
    await conn.execute(
        "UPDATE course_prerequisite_conditions SET course_id = $1 "
        "WHERE course_id = $2",
        survivor,
        loser,
    )

    # Requirement lists have a (requirement_id, course_id) primary key.
    await conn.execute(
        "DELETE FROM degree_requirement_courses d "
        "WHERE d.course_id = $2 AND EXISTS ("
        "  SELECT 1 FROM degree_requirement_courses s "
        "  WHERE s.requirement_id = d.requirement_id AND s.course_id = $1"
        ")",
        survivor,
        loser,
    )
    await conn.execute(
        "UPDATE degree_requirement_courses SET course_id = $1 "
        "WHERE course_id = $2",
        survivor,
        loser,
    )

    await conn.execute("DELETE FROM courses WHERE course_id = $1", loser)


async def sync_courses(
    conn: Any,
    specs: Iterable[CourseSpec],
    aliases: Mapping[str, str] | None = None,
    *,
    source: str | None = None,
) -> CourseSyncResult:
    """Create or reuse courses for every code in ``specs``.

    A group reuses an existing course when any of its codes already exists, or
    when a course with the same canonical code exists.  Otherwise one
    ``courses`` row is inserted.  A reused course keeps its existing
    ``canonical_code`` as the primary code; a new course uses the group's
    canonical code. If a group resolves to more than one existing course, the
    courses are merged into one survivor and every reference is re-pointed.

    Returns a mapping for **every** code in every group (canonical and aliases),
    the canonical codes of newly created courses, the stub codes that caused a
    course to be created, any course merges, and catalog conflicts.
    """
    spec_list = list(specs)
    groups = group_course_codes((spec.code for spec in spec_list), aliases)
    by_code = {
        normalize_course_code(spec.code): spec
        for spec in spec_list
        if normalize_course_code(spec.code)
    }

    slash_pairs: set[frozenset[str]] = set()
    for spec in spec_list:
        parsed = parse_course_codes(spec.code)
        if len(parsed) < 2:
            continue
        nodes = {
            node
            for code in parsed
            for node in (code.code, code.identity)
        }
        for left in nodes:
            for right in nodes:
                if left != right:
                    slash_pairs.add(frozenset((left, right)))

    all_codes = [code for group in groups for code in group.codes]
    if not all_codes:
        return CourseSyncResult({}, [], [])

    existing_rows = await conn.fetch(
        "SELECT code, course_id FROM course_codes WHERE code = ANY($1::text[])",
        all_codes,
    )
    existing_by_code = {r["code"]: r["course_id"] for r in existing_rows}
    original_owner = dict(existing_by_code)

    canonical_codes = [group.canonical_code for group in groups]
    existing_ids = sorted(set(existing_by_code.values()))
    canonical_rows = await conn.fetch(
        "SELECT course_id, canonical_code, title, default_credits, is_stub "
        "FROM courses "
        "WHERE canonical_code = ANY($1::text[]) OR course_id = ANY($2::bigint[])",
        canonical_codes,
        existing_ids,
    )
    existing_by_canonical = {
        r["canonical_code"]: r["course_id"] for r in canonical_rows
    }
    canonical_by_id = {
        r["course_id"]: r["canonical_code"] for r in canonical_rows
    }
    is_stub_by_id = {
        r["course_id"]: bool(r["is_stub"]) for r in canonical_rows
    }
    course_row_by_id = {r["course_id"]: dict(r) for r in canonical_rows}

    mapping: dict[str, int] = {}
    created_codes: list[str] = []
    created_ids: set[int] = set()
    merged: list[CourseMerge] = []
    conflicts: list[str] = []

    for group in groups:
        group_ids = sorted(
            {existing_by_code[code] for code in group.codes if code in existing_by_code}
        )
        course_id: int | None
        if len(group_ids) > 1:
            survivor = _pick_survivor(
                group_ids, canonical_by_id, is_stub_by_id, group.codes
            )
            losers = [cid for cid in group_ids if cid != survivor]
            for loser in losers:
                await _merge_courses(conn, survivor, loser)
                canonical_by_id.pop(loser, None)
                is_stub_by_id.pop(loser, None)
                course_row_by_id.pop(loser, None)
            for code, cid in list(existing_by_code.items()):
                if cid in losers:
                    existing_by_code[code] = survivor
            for code, cid in list(existing_by_canonical.items()):
                if cid in losers:
                    existing_by_canonical[code] = survivor
            merged.append(
                CourseMerge(
                    survivor_id=survivor,
                    merged_ids=tuple(group_ids),
                    canonical_code=canonical_by_id.get(
                        survivor, group.canonical_code
                    ),
                )
            )
            course_id = survivor
        elif group_ids:
            course_id = group_ids[0]
        else:
            course_id = existing_by_canonical.get(group.canonical_code)

        group_specs = [by_code[code] for code in group.codes if code in by_code]
        real_specs = [spec for spec in group_specs if not spec.is_stub]
        chosen = real_specs[0] if real_specs else (group_specs[0] if group_specs else None)
        title = (chosen.title if chosen and chosen.title else group.canonical_code)
        credits = (
            chosen.default_credits
            if chosen and chosen.default_credits is not None
            else Decimal("3.00")
        )
        is_stub = not real_specs

        # Two real sources that disagree about one course are reported rather
        # than silently overwritten. The chosen spec is the first one, so the
        # winner is deterministic.
        if len(real_specs) > 1:
            variants = {
                (spec.title or spec.code, spec.default_credits)
                for spec in real_specs
            }
            if len(variants) > 1:
                conflicts.append(
                    f"{group.canonical_code}: conflicting catalog specs "
                    f"{sorted(variants, key=str)}; using {title!r}/{credits}"
                )

        if course_id is None:
            course_id = await conn.fetchval(
                "INSERT INTO courses "
                "(canonical_code, title, default_credits, is_stub) "
                "VALUES ($1, $2, $3, $4) RETURNING course_id",
                group.canonical_code,
                title,
                credits,
                is_stub,
            )
            canonical_by_id[course_id] = group.canonical_code
            created_codes.append(group.canonical_code)
            created_ids.add(course_id)
            is_stub_by_id[course_id] = is_stub
            course_row_by_id[course_id] = {
                "course_id": course_id,
                "canonical_code": group.canonical_code,
                "title": title,
                "default_credits": credits,
                "is_stub": is_stub,
            }
        else:
            existing = course_row_by_id.get(course_id)
            if real_specs:
                # Catalog data wins over an earlier stub. A change to an
                # already-real course is reported, not treated as an error.
                if existing is not None and not existing["is_stub"]:
                    if (
                        existing["title"] != title
                        or existing["default_credits"] != credits
                    ):
                        conflicts.append(
                            f"{group.canonical_code}: catalog update "
                            f"{existing['title']!r}/{existing['default_credits']} -> "
                            f"{title!r}/{credits}"
                        )
                await conn.execute(
                    "UPDATE courses SET title = $2, default_credits = $3, "
                    "is_stub = FALSE WHERE course_id = $1",
                    course_id,
                    title,
                    credits,
                )
                is_stub_by_id[course_id] = False
                if existing is not None:
                    existing["title"] = title
                    existing["default_credits"] = credits
                    existing["is_stub"] = False
            elif existing is not None and existing["is_stub"]:
                # A group made only of stubs keeps the generic metadata. Do not
                # overwrite a real catalog row with stub data.
                pass

        # An existing course keeps its catalog canonical code as primary. This is
        # important when an enrollment cell cross-lists an old code with a code
        # that is already in the catalog: AIS 331 stays the primary code even if
        # the transcript happens to write CSCI467/AIS331 first.
        primary_code = canonical_by_id.get(course_id, group.canonical_code)
        rows = [
            (code, course_id, code == primary_code, program_for_code(code))
            for code in group.codes
        ]
        # The trigger requires a newly inserted course to get its primary code
        # first. For an existing course the order is irrelevant because it
        # already has exactly one primary code.
        rows.sort(key=lambda row: (not row[2], row[0]))
        await conn.executemany(_ATTACH_CODE_SQL, rows)
        # One statement leaves exactly one primary at statement end, so the
        # per-row trigger only sees the final state.
        await conn.execute(
            "UPDATE course_codes SET is_primary = (code = $2) WHERE course_id = $1",
            course_id,
            primary_code,
        )

        for code in group.codes:
            mapping[code] = course_id

    # Record why the codes of each group are one course.
    relation_rows: list[tuple[str, str, str, str | None]] = []
    for group in groups:
        canonical = group.canonical_code
        for code in group.codes:
            if code == canonical:
                continue
            left, right = sorted((code, canonical))
            kind = _relation_kind(code, canonical, aliases, slash_pairs)
            relation_rows.append((left, right, kind, source))
    if relation_rows:
        await conn.executemany(_RELATION_SQL, relation_rows)

    # A code can be moved to another course by a later grouping decision (for
    # example when an alias is added). Drop relations that no longer describe
    # one course. Skip the statement when nothing moved so a read-mostly sync
    # does not delete rows unnecessarily.
    code_moved = any(
        code in original_owner and original_owner[code] != course_id
        for code, course_id in mapping.items()
    )
    if merged or code_moved:
        await conn.execute(
            "DELETE FROM course_relations r "
            "USING course_codes a, course_codes b "
            "WHERE r.left_code = a.code AND r.right_code = b.code "
            "  AND a.course_id <> b.course_id"
        )

    stub_codes: list[str] = []
    seen_stubs: set[str] = set()
    for spec in spec_list:
        code = normalize_course_code(spec.code)
        course_id = mapping.get(code)
        if (
            spec.is_stub
            and course_id is not None
            and course_id in created_ids
            and code not in seen_stubs
        ):
            seen_stubs.add(code)
            stub_codes.append(code)

    for message in conflicts:
        logger.warning("%s", message)

    return CourseSyncResult(
        mapping,
        created_codes,
        stub_codes,
        merged=merged,
        conflicts=conflicts,
    )
