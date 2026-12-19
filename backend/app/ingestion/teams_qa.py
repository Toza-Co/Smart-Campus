"""Load reviewed past internship Q&A pairs from Teams into ``campus_knowledge``.

Task 2.16 (#178). Input is the JSONL export of task 2.15, one record per line::

    {id, kind, question, answer, reply_count, replies_claimed,
     replies_truncated, lang, month, has_answer, reviewed, split}

(``answer_roles`` may be present; it is ignored.)

What may be indexed is enforced here, not by convention. A record is indexed
only when ``split == "index"``, ``kind == "question"``, ``reviewed is True``,
``has_answer is True`` and, unless ``include_truncated``, ``replies_truncated``
is not true. Every other record is skipped and counted under the first rule it
fails, checked in that order, so held-out (``split=test``) and behaviour
(``split=behaviour``) records are always counted as such and never reach the
database. A row already stored for an id that the file now marks ineligible is
deleted, so a record moved to ``test`` in a newer export disappears too.

One row per pair: ``chunk_id = "teams_qa#<id>"``, ``source_type='teams_qa'``,
``domain='internships'``, ``content = "Question: ...\\n\\nAnswer: ..."``. Only the
question is embedded: a student's question is matched against past questions,
and the answer is passed to the LLM as reference text.

Privacy: the export holds names-redacted but sensitive student questions.
Nothing here logs or raises with question or answer text: only record ids,
line numbers and counts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.ingestion.normalize import normalize_text
from app.services.knowledge_sources import (
    SOURCE_TEAMS_QA,
    format_teams_qa_content,
    teams_qa_answer,
)

logger = logging.getLogger("smartcampus.ingestion.teams_qa")

SOURCE_TYPE = SOURCE_TEAMS_QA
SOURCE_FILE = "teams_internship_qa"
DOMAIN = "internships"
CHUNK_ID_PREFIX = "teams_qa#"
# Bump when the stored content layout or the embedded text changes; it is part
# of the content hash, so every pair is re-embedded on the next run.
EMBED_TEXT_VERSION = "teams-qa-v1"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_MONTH_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
_LANGUAGES = frozenset({"ar", "en", "mixed"})

# Skip reasons, in the order they are checked.
SKIP_SPLIT_TEST = "split=test"
SKIP_SPLIT_BEHAVIOUR = "split=behaviour"
SKIP_SPLIT_OTHER = "split!=index"
SKIP_KIND = "kind!=question"
SKIP_NOT_REVIEWED = "reviewed=false"
SKIP_NO_ANSWER = "has_answer=false"
SKIP_TRUNCATED = "replies_truncated=true"
SKIP_INVALID = "invalid_record"


class TeamsQaInputError(ValueError):
    """The input file cannot be read. The message never contains record text."""


class TeamsQaDatabaseError(RuntimeError):
    """A write failed. Carries the SQL state and chunk id only: database error
    details can quote row values (question or answer text), so they are dropped."""


class TokenCounter(Protocol):
    def count_tokens(self, text: str) -> int: ...


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class QaPair:
    """One eligible pair, ready to store (``embedding`` filled later)."""

    record_id: str
    chunk_id: str
    content: str
    embed_text: str
    content_hash: str
    language: str | None
    month: str | None


@dataclass
class TeamsQaSummary:
    read: int = 0
    eligible: int = 0
    embedded: int = 0
    unchanged: int = 0
    deleted_ineligible: int = 0
    deleted_by_replace: int = 0
    stored_not_in_file: int = 0
    dry_run: bool = False
    skipped: Counter[str] = field(default_factory=Counter)

    @property
    def indexed(self) -> int:
        """Eligible pairs stored after the run (or that would be, in a dry run)."""
        return self.eligible

    def lines(self) -> list[str]:
        head = "Teams Q&A ingestion" + (" (dry run, nothing written)" if self.dry_run else "")
        out = [
            head,
            f"  read                : {self.read}",
            f"  indexed             : {self.indexed}",
        ]
        if not self.dry_run:
            out += [
                f"    embedded          : {self.embedded}",
                f"    unchanged         : {self.unchanged}",
                f"  deleted (now ineligible): {self.deleted_ineligible}",
                f"  deleted (--replace) : {self.deleted_by_replace}",
                f"  stored, not in file : {self.stored_not_in_file}",
            ]
        out.append(f"  skipped             : {sum(self.skipped.values())}")
        for reason in (
            SKIP_SPLIT_TEST,
            SKIP_SPLIT_BEHAVIOUR,
            SKIP_SPLIT_OTHER,
            SKIP_KIND,
            SKIP_NOT_REVIEWED,
            SKIP_NO_ANSWER,
            SKIP_TRUNCATED,
            SKIP_INVALID,
        ):
            out.append(f"    {reason:<22}: {self.skipped.get(reason, 0)}")
        return out


# --------------------------------------------------------------------------- #
# Reading and filtering (pure)
# --------------------------------------------------------------------------- #
def read_jsonl(path: Path) -> list[tuple[int, Any]]:
    """Return ``(line_number, parsed)`` for every non-blank line."""
    try:
        handle = path.open(encoding="utf-8")
    except OSError as exc:
        raise TeamsQaInputError(f"cannot open input file: {exc.strerror}") from None
    out: list[tuple[int, Any]] = []
    with handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                out.append((line_no, json.loads(line)))
            except json.JSONDecodeError:
                # ``from None``: the decoder's message would quote the line.
                raise TeamsQaInputError(f"line {line_no}: not valid JSON") from None
    return out


def skip_reason(record: Any, *, include_truncated: bool = False) -> str | None:
    """Return the first rule ``record`` fails, or ``None`` when it may be indexed."""
    if not isinstance(record, dict):
        return SKIP_INVALID
    split = record.get("split")
    if split == "test":
        return SKIP_SPLIT_TEST
    if split == "behaviour":
        return SKIP_SPLIT_BEHAVIOUR
    if split != "index":
        return SKIP_SPLIT_OTHER
    if record.get("kind") != "question":
        return SKIP_KIND
    if record.get("reviewed") is not True:
        return SKIP_NOT_REVIEWED
    if record.get("has_answer") is not True:
        return SKIP_NO_ANSWER
    if record.get("replies_truncated") is True and not include_truncated:
        return SKIP_TRUNCATED
    record_id = record.get("id")
    question = record.get("question")
    answer = record.get("answer")
    if not (isinstance(record_id, str) and _ID_RE.match(record_id)):
        return SKIP_INVALID
    if not (isinstance(question, str) and question.strip()):
        return SKIP_INVALID
    if not (isinstance(answer, str) and answer.strip()):
        return SKIP_INVALID
    if not normalize_text(question):
        return SKIP_INVALID
    return None


def chunk_id_for(record_id: str) -> str:
    return f"{CHUNK_ID_PREFIX}{record_id}"


format_content = format_teams_qa_content
answer_part = teams_qa_answer


def _pair_hash(content: str, embed_text: str) -> str:
    raw = f"{EMBED_TEXT_VERSION}\x00{content}\x00{embed_text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_pair(record: dict[str, Any]) -> QaPair:
    """Build the stored form of an eligible record (see :func:`skip_reason`)."""
    question = str(record["question"])
    answer = str(record["answer"])
    content = format_content(question, answer)
    embed_text = normalize_text(question.strip())
    lang = record.get("lang")
    month = record.get("month")
    return QaPair(
        record_id=str(record["id"]),
        chunk_id=chunk_id_for(str(record["id"])),
        content=content,
        embed_text=embed_text,
        content_hash=_pair_hash(content, embed_text),
        language=lang if lang in _LANGUAGES else None,
        month=month if isinstance(month, str) and _MONTH_RE.match(month) else None,
    )


@dataclass(frozen=True)
class Plan:
    pairs: list[QaPair]
    ineligible_ids: set[str]  # chunk ids of records in the file that may not be stored
    summary: TeamsQaSummary


def plan_records(
    records: Iterable[tuple[int, Any]], *, include_truncated: bool = False
) -> Plan:
    """Split parsed records into eligible pairs and counted skips."""
    summary = TeamsQaSummary()
    pairs: dict[str, QaPair] = {}
    ineligible: set[str] = set()
    for _line_no, record in records:
        summary.read += 1
        reason = skip_reason(record, include_truncated=include_truncated)
        if reason is None and chunk_id_for(record["id"]) in pairs:
            reason = SKIP_INVALID  # duplicate id: keep the first occurrence
        if reason is not None:
            summary.skipped[reason] += 1
            rid = record.get("id") if isinstance(record, dict) else None
            if isinstance(rid, str) and _ID_RE.match(rid):
                if chunk_id_for(rid) not in pairs:
                    ineligible.add(chunk_id_for(rid))
            continue
        pair = build_pair(record)
        pairs[pair.chunk_id] = pair
    summary.eligible = len(pairs)
    return Plan(list(pairs.values()), ineligible - set(pairs), summary)


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
_EXISTING_SQL = (
    "SELECT chunk_id, content_hash FROM campus_knowledge WHERE source_type = $1"
)
_DELETE_ALL_SQL = "DELETE FROM campus_knowledge WHERE source_type = $1"
_DELETE_IDS_SQL = (
    "DELETE FROM campus_knowledge WHERE source_type = $1 AND chunk_id = ANY($2::text[])"
)
_UPSERT_SQL = """
INSERT INTO campus_knowledge (
    chunk_id, domain, department, academic_year, source_file, chunk_index,
    content, content_hash, language, token_count, embedding, page_start,
    page_end, source_type, source_month
)
VALUES ($1, $2, NULL, NULL, $3, 0, $4, $5, $6, $7, $8, NULL, NULL, $9, $10)
ON CONFLICT (chunk_id) DO UPDATE SET
    domain = EXCLUDED.domain,
    source_file = EXCLUDED.source_file,
    content = EXCLUDED.content,
    content_hash = EXCLUDED.content_hash,
    language = EXCLUDED.language,
    token_count = EXCLUDED.token_count,
    embedding = EXCLUDED.embedding,
    source_month = EXCLUDED.source_month,
    updated_at = now()
WHERE campus_knowledge.source_type = EXCLUDED.source_type
"""
_UPDATE_META_SQL = """
UPDATE campus_knowledge SET language = $2, source_month = $3, updated_at = now()
WHERE chunk_id = $1 AND source_type = $4
  AND (language IS DISTINCT FROM $2 OR source_month IS DISTINCT FROM $3)
"""


def _embed_batched(
    embedder: Embedder, texts: Sequence[str], batch_size: int
) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = list(texts[start : start + batch_size])
        out = embedder.embed(batch)
        if len(out) != len(batch):
            raise RuntimeError(
                f"embedder returned {len(out)} vectors for {len(batch)} texts"
            )
        for vector in out:
            if len(vector) != embedder.dim:
                raise RuntimeError(
                    f"embedding has {len(vector)} dimensions, expected {embedder.dim}"
                )
        vectors.extend(out)
        logger.info(
            "teams_qa: embedded %d/%d questions", len(vectors), len(texts)
        )
    return vectors


async def _write(
    *,
    conn_source: Any,
    plan: Plan,
    summary: TeamsQaSummary,
    existing: dict[str, str],
    to_embed: list[QaPair],
    vectors: list[list[float]],
    unchanged: list[QaPair],
    tokenizer: TokenCounter,
    replace: bool,
) -> None:
    """All deletes and upserts in one transaction (all or nothing)."""
    async with conn_source.acquire() as conn:
        async with conn.transaction():
            if replace:
                status = await conn.execute(_DELETE_ALL_SQL, SOURCE_TYPE)
                summary.deleted_by_replace = int(status.split()[-1])
            else:
                stale = sorted(plan.ineligible_ids & set(existing))
                if stale:
                    await conn.execute(_DELETE_IDS_SQL, SOURCE_TYPE, stale)
                summary.deleted_ineligible = len(stale)
            for pair, vector in zip(to_embed, vectors):
                try:
                    await conn.execute(
                        _UPSERT_SQL,
                        pair.chunk_id,
                        DOMAIN,
                        SOURCE_FILE,
                        pair.content,
                        pair.content_hash,
                        pair.language,
                        tokenizer.count_tokens(pair.content),
                        vector,
                        SOURCE_TYPE,
                        pair.month,
                    )
                except Exception as exc:
                    exc.teams_qa_chunk_id = pair.chunk_id  # type: ignore[attr-defined]
                    raise
            for pair in unchanged:
                await conn.execute(
                    _UPDATE_META_SQL,
                    pair.chunk_id,
                    pair.language,
                    pair.month,
                    SOURCE_TYPE,
                )


async def ingest_records(
    records: Iterable[tuple[int, Any]],
    *,
    pool: Any,
    embedder: Embedder,
    tokenizer: TokenCounter,
    include_truncated: bool = False,
    replace: bool = False,
    batch_size: int = 16,
) -> TeamsQaSummary:
    """Store the eligible pairs of ``records``; see the module docstring."""
    plan = plan_records(records, include_truncated=include_truncated)
    summary = plan.summary

    existing = {
        r["chunk_id"]: r["content_hash"]
        for r in await pool.fetch(_EXISTING_SQL, SOURCE_TYPE)
    }
    current = {} if replace else existing
    to_embed = [p for p in plan.pairs if current.get(p.chunk_id) != p.content_hash]
    unchanged = [p for p in plan.pairs if current.get(p.chunk_id) == p.content_hash]
    vectors = _embed_batched(embedder, [p.embed_text for p in to_embed], batch_size)

    file_ids = {p.chunk_id for p in plan.pairs} | plan.ineligible_ids
    try:
        await _write(
            conn_source=pool,
            plan=plan,
            summary=summary,
            existing=existing,
            to_embed=to_embed,
            vectors=vectors,
            unchanged=unchanged,
            tokenizer=tokenizer,
            replace=replace,
        )
    except Exception as exc:
        # Re-raised without the original message or chain: Postgres error
        # details can quote the failing row (question or answer text).
        raise TeamsQaDatabaseError(
            f"writing Teams Q&A rows failed ({type(exc).__name__}, "
            f"sqlstate={getattr(exc, 'sqlstate', None)}, "
            f"constraint={getattr(exc, 'constraint_name', None)}, "
            f"chunk_id={getattr(exc, 'teams_qa_chunk_id', None)}); "
            "nothing was written"
        ) from None
    summary.embedded = len(to_embed)
    summary.unchanged = len(unchanged)
    if not replace:
        summary.stored_not_in_file = len(set(existing) - file_ids)
    logger.info(
        "teams_qa: read=%d indexed=%d embedded=%d unchanged=%d skipped=%d "
        "deleted_ineligible=%d deleted_by_replace=%d",
        summary.read,
        summary.indexed,
        summary.embedded,
        summary.unchanged,
        sum(summary.skipped.values()),
        summary.deleted_ineligible,
        summary.deleted_by_replace,
    )
    return summary


def dry_run_records(
    records: Iterable[tuple[int, Any]], *, include_truncated: bool = False
) -> TeamsQaSummary:
    """Count what would be indexed or skipped; loads no model, opens no database."""
    summary = plan_records(records, include_truncated=include_truncated).summary
    summary.dry_run = True
    return summary
