"""Answer-language and cross-lingual retrieval evaluation (Task 3.9).

Usage (from the repo root with ``PYTHONPATH=backend``)::

    # Resolver accuracy only (no database, no model, no LLM)
    python -m app.eval.language_eval --resolver-only

    # Query-set verification + retrieval hit rate + fake-LLM prompt checks
    # (needs PostgreSQL with the ingested corpus and the local bge-m3 model)
    python -m app.eval.language_eval --llm fake

    # Same, plus answer-language compliance on the real Colab LLM
    # (LLM_PROVIDER=openai_compatible, LLM_BASE_URL, LLM_API_KEY, DEFAULT_LLM_MODEL)
    python -m app.eval.language_eval --llm real

Outputs:

1. **Retrieval hit rate**: any labeled evidence chunk in the top 5 (dense
   search, re-ranking off), per group, with ar->en and en->ar reported
   separately and the same-language groups as a baseline.
2. **Reply-language resolution accuracy** of
   :func:`app.services.language.resolve_reply_language` per group (no LLM).
3. **Answer-language compliance** per group through the normal chat
   generation path (:class:`DefaultChatOrchestrator` with the default prompt
   builder and retriever), checked by :func:`check_answer_language`. With
   ``--llm fake`` the answers are not real, so compliance is reported as
   "not verified"; only the prompt plumbing is checked.
4. **Citations**: each citation's document and heading must be the retrieved
   chunk's own (not a translation), and document names written in the answer
   must belong to retrieved chunks.

The question set is frozen: every run records its SHA-256, and a run whose
query set differs from the one already in the results file is refused.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid

from app.core.config import settings
from app.ingestion.normalize import normalize_text
from app.services.language import resolve_reply_language

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_QUERIES = REPO_ROOT / "backend" / "tests" / "data" / "language_eval_queries.json"
DEFAULT_OUTPUT = REPO_ROOT / "backend" / "data" / "language_eval_results.json"

GROUP_ORDER: Tuple[str, ...] = (
    "ar->ar",
    "en->en",
    "ar->en",
    "en->ar",
    "mixed",
    "arabizi",
    "explicit",
)
RETRIEVAL_TOP_K = 5

# Fixed before any evaluation run (Task 3.9). Do not tune on results.
ARABIC_MIN_RATIO = 0.70
ENGLISH_MAX_ARABIC_RATIO = 0.30

# --------------------------------------------------------------------------- #
# Answer-language checker (evaluation only, never used at runtime)
# --------------------------------------------------------------------------- #
_CITATION_MARKER_RE = re.compile(r"\[\s*\d+(?:\s*[,،\-–]\s*\d+)*\s*\]")
_SOURCE_SEGMENT_RE = re.compile(r"(?:source|chunk_id|section|pages)\s*=\s*[^|\]\n]*", re.IGNORECASE)
_CODE_SPAN_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_ARTICLE_HEADING_RE = re.compile(
    r"(?:ال)?ماد[ةه]\s*[\(\)]?\s*[0-9٠-٩]+\s*[\(\)]?|\bArticle\s*\(?\s*\d+\s*\)?",
    re.IGNORECASE,
)
_COURSE_CODE_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]{2,5}[\s-]?\d{3}[A-Za-z]?(?![0-9])")
_NUMBER_RE = re.compile(r"[0-9٠-٩۰-۹]+(?:[.,][0-9٠-٩۰-۹]+)*")
_ARABIC_LETTER_RE = re.compile(
    r"[ؠ-ؿف-يٮٯٱ-ۓەۮۯ"
    r"ۺ-ۼۿݐ-ݿࢠ-ࣉﭐ-﷿ﹰ-ﻼ]"
)
_LATIN_LETTER_RE = re.compile(r"[A-Za-zÀ-ɏ]")


@dataclass(frozen=True)
class AnswerLanguageCheck:
    """Result of :func:`check_answer_language`."""

    found: str  # 'ar' | 'en' | 'mixed' | 'no_letters'
    arabic_ratio: Optional[float]
    arabic_letters: int
    latin_letters: int
    passed: bool


def strip_answer_for_language_check(answer: str) -> str:
    """Remove citation markers, ``source=...`` segments, article headings,
    code spans, course codes and numbers before counting letters."""
    text = _CODE_SPAN_RE.sub(" ", answer)
    text = _CITATION_MARKER_RE.sub(" ", text)
    text = _SOURCE_SEGMENT_RE.sub(" ", text)
    text = _ARTICLE_HEADING_RE.sub(" ", text)
    text = _COURSE_CODE_RE.sub(" ", text)
    return _NUMBER_RE.sub(" ", text)


def check_answer_language(answer: str, expected: str) -> AnswerLanguageCheck:
    """Classify ``answer`` as Arabic (>= 70% Arabic letters), English (<= 30%)
    or mixed (anything in between) and compare with ``expected``."""
    cleaned = strip_answer_for_language_check(answer)
    arabic = len(_ARABIC_LETTER_RE.findall(cleaned))
    latin = len(_LATIN_LETTER_RE.findall(cleaned))
    total = arabic + latin
    if total == 0:
        return AnswerLanguageCheck("no_letters", None, 0, 0, False)
    ratio = arabic / total
    if ratio >= ARABIC_MIN_RATIO:
        found = "ar"
    elif ratio <= ENGLISH_MAX_ARABIC_RATIO:
        found = "en"
    else:
        found = "mixed"
    return AnswerLanguageCheck(found, round(ratio, 4), arabic, latin, found == expected)


# --------------------------------------------------------------------------- #
# Query set
# --------------------------------------------------------------------------- #
def load_query_set(path: Path) -> Tuple[List[Dict[str, Any]], str]:
    """Return ``(questions, sha256)`` for the frozen query set at ``path``."""
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8"))
    questions = list(data["questions"])
    required = {
        "id",
        "question",
        "question_style",
        "group",
        "domain",
        "expected_reply_language",
        "evidence",
        "cross_lingual",
        "review_status",
    }
    for item in questions:
        missing = required - set(item)
        if missing:
            raise ValueError(f"{item.get('id')}: missing fields {sorted(missing)}")
    return questions, hashlib.sha256(raw).hexdigest()


def group_counts(questions: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    """Number of questions per group, in report order."""
    counts = Counter(str(q["group"]) for q in questions)
    return {g: counts.get(g, 0) for g in GROUP_ORDER}


def _fold(text: str) -> str:
    return normalize_text(text).casefold()


def _needles(needle: Any) -> List[str]:
    return [needle] if isinstance(needle, str) else [str(n) for n in needle]


_AR_WORD_RE = re.compile(r"[ء-ي]{3,}")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")


def verify_query_set(
    questions: Sequence[Mapping[str, Any]],
    corpus: Mapping[str, Mapping[str, Any]],
) -> List[str]:
    """Check labels against the real corpus (``chunk_id -> {content, language}``).

    * every labeled chunk exists and contains its needle(s);
    * cross-lingual evidence is in the target language;
    * no chunk in the question's own language (or mixed) contains all of the
      question's ``own_language_terms``;
    * the question shares no word with its evidence chunks by surface form.
    """
    problems: List[str] = []
    for item in questions:
        qid = item["id"]
        for ev in item["evidence"]:
            chunk = corpus.get(ev["chunk_id"])
            if chunk is None:
                problems.append(f"{qid}: chunk {ev['chunk_id']} not in corpus")
                continue
            content = _fold(str(chunk["content"]))
            for needle in _needles(ev["needle"]):
                if _fold(needle) not in content:
                    problems.append(f"{qid}: needle {needle!r} not in {ev['chunk_id']}")
            if chunk.get("language") != ev.get("chunk_language"):
                problems.append(
                    f"{qid}: {ev['chunk_id']} language {chunk.get('language')} != label {ev.get('chunk_language')}"
                )
        cross = item.get("cross_lingual", "none")
        if cross == "none":
            continue
        q_lang, target = cross.split("->")
        for ev in item["evidence"]:
            if ev.get("chunk_language") != target:
                problems.append(f"{qid}: evidence {ev['chunk_id']} is not {target}")
        terms = (item.get("cross_lingual_check") or {}).get("own_language_terms") or []
        if not terms:
            problems.append(f"{qid}: cross-lingual question without own_language_terms")
        else:
            for cid, chunk in corpus.items():
                if chunk.get("language") in (q_lang, "mixed") and all(
                    _fold(t) in _fold(str(chunk["content"])) for t in terms
                ):
                    problems.append(f"{qid}: own-language chunk {cid} contains {terms}")
        word_re = _AR_WORD_RE if q_lang == "ar" else _LATIN_WORD_RE
        q_words = {_fold(w) for w in word_re.findall(str(item["question"]))}
        for ev in item["evidence"]:
            chunk = corpus.get(ev["chunk_id"])
            if chunk is None:
                continue
            common = q_words & {_fold(w) for w in word_re.findall(str(chunk["content"]))}
            if common:
                problems.append(f"{qid}: surface overlap with {ev['chunk_id']}: {sorted(common)}")
    return problems


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def _rate(hits: int, total: int) -> Dict[str, Any]:
    return {"hits": hits, "total": total, "rate": round(hits / total, 4) if total else None}


def evaluate_resolver(questions: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Resolver accuracy per group against ``expected_reply_language``."""
    per_group: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    failures: List[Dict[str, Any]] = []
    reasons: Counter[str] = Counter()
    for item in questions:
        resolved = resolve_reply_language(str(item["question"]))
        reasons[resolved.reason] += 1
        ok = resolved.language == item["expected_reply_language"]
        per_group[item["group"]][0] += int(ok)
        per_group[item["group"]][1] += 1
        if not ok:
            failures.append(
                {
                    "id": item["id"],
                    "question": item["question"],
                    "expected": item["expected_reply_language"],
                    "resolved": resolved.language,
                    "reason": resolved.reason,
                }
            )
    total_hits = sum(v[0] for v in per_group.values())
    return {
        "per_group": {g: _rate(*per_group[g]) for g in GROUP_ORDER if g in per_group},
        "overall": _rate(total_hits, len(questions)),
        "reasons": dict(reasons),
        "failures": failures,
    }


def summarize_retrieval(records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Hit rate per group from per-question retrieval records."""
    per_group: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    for rec in records:
        per_group[rec["group"]][0] += int(bool(rec["hit"]))
        per_group[rec["group"]][1] += 1
    out = {g: _rate(*per_group[g]) for g in GROUP_ORDER if g in per_group}
    return {
        "top_k": RETRIEVAL_TOP_K,
        "per_group": out,
        "cross_lingual": {g: out.get(g) for g in ("ar->en", "en->ar")},
        "same_language_baseline": {g: out.get(g) for g in ("ar->ar", "en->en")},
        "arabizi_informational": out.get("arabizi"),
        "misses": [
            {"id": r["id"], "group": r["group"], "question": r["question"], "top_k": r["top_k"]}
            for r in records
            if not r["hit"]
        ],
    }


_DOC_NAME_RE = re.compile(r"[\w\-]+\.md\b")
_CITED_INDEX_RE = re.compile(r"\[\s*(\d+)\s*\]")


def check_citations(
    answer: str,
    citations: Sequence[Any],
    sources: Sequence[Any],
) -> Dict[str, Any]:
    """Compare citations and in-text references with the retrieved chunks."""
    from app.schemas.chat import Citation

    problems: List[str] = []
    for citation in citations:
        idx = int(citation.index)
        if idx < 1 or idx > len(sources):
            problems.append(f"citation [{idx}] has no retrieved chunk")
            continue
        chunk = sources[idx - 1]
        expected = Citation.from_chunk(idx, chunk)
        if citation.source_file != chunk.source_file:
            problems.append(f"[{idx}] document {citation.source_file} != {chunk.source_file}")
        if citation.section != expected.section:
            problems.append(f"[{idx}] heading {citation.section!r} != chunk heading {expected.section!r}")
    retrieved_docs = {c.source_file for c in sources}
    for doc in set(_DOC_NAME_RE.findall(answer)):
        if doc not in retrieved_docs:
            problems.append(f"answer names {doc}, not a retrieved document")
    for idx_text in set(_CITED_INDEX_RE.findall(answer)):
        if not 1 <= int(idx_text) <= len(sources):
            problems.append(f"answer cites [{idx_text}] but only {len(sources)} chunks were retrieved")
    return {"ok": not problems, "problems": problems}


def summarize_answers(records: Sequence[Mapping[str, Any]], mode: str) -> Dict[str, Any]:
    """Compliance per group (real LLM) or prompt-plumbing checks (fake LLM)."""
    per_group: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    prompt_ok: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    citations_ok: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    failures: List[Dict[str, Any]] = []
    for rec in records:
        g = rec["group"]
        prompt_ok[g][0] += int(rec["prompt_language_ok"])
        prompt_ok[g][1] += 1
        if rec.get("citations") is not None:
            citations_ok[g][0] += int(rec["citations"]["ok"])
            citations_ok[g][1] += 1
        if mode != "real" or rec.get("status") != "generated":
            continue
        per_group[g][0] += int(rec["check"]["passed"])
        per_group[g][1] += 1
        if not rec["check"]["passed"]:
            failures.append(
                {
                    "id": rec["id"],
                    "group": g,
                    "question": rec["question"],
                    "expected": rec["expected"],
                    "found": rec["check"]["found"],
                    "arabic_ratio": rec["check"]["arabic_ratio"],
                }
            )
    result: Dict[str, Any] = {
        "mode": mode,
        "prompt_language_rule": {g: _rate(*prompt_ok[g]) for g in GROUP_ORDER if g in prompt_ok},
        "citations": {g: _rate(*citations_ok[g]) for g in GROUP_ORDER if g in citations_ok},
        "not_generated": [
            {"id": r["id"], "status": r.get("status")} for r in records if r.get("status") != "generated"
        ],
    }
    if mode == "real":
        hits = sum(v[0] for v in per_group.values())
        total = sum(v[1] for v in per_group.values())
        result.update(
            status="measured",
            per_group={g: _rate(*per_group[g]) for g in GROUP_ORDER if g in per_group},
            overall=_rate(hits, total),
            failures=failures,
        )
    else:
        result.update(
            status="not verified",
            reason="fake LLM: answers are canned, so answer-language compliance is not measured",
            command_to_run_later=(
                "PYTHONPATH=backend LLM_PROVIDER=openai_compatible LLM_BASE_URL=<colab-ngrok-url>/v1 "
                "LLM_API_KEY=<key> DEFAULT_LLM_MODEL=qwen2.5:7b-instruct "
                "python -m app.eval.language_eval --llm real"
            ),
        )
    return result


# --------------------------------------------------------------------------- #
# Live parts (database, embedder, LLM)
# --------------------------------------------------------------------------- #
async def _load_corpus(pool: Any) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, int]]]:
    rows = await pool.fetch("SELECT chunk_id, content, language, source_file FROM campus_knowledge")
    corpus = {r["chunk_id"]: {"content": r["content"], "language": r["language"]} for r in rows}
    counts: Dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        counts[r["source_file"]][r["language"]] += 1
    summary = {
        src: {"chunks": sum(c.values()), **dict(sorted(c.items()))} for src, c in sorted(counts.items())
    }
    return corpus, summary


async def run_retrieval(service: Any, questions: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Dense top-5 search per question with the labeled domain as the only filter."""
    records: List[Dict[str, Any]] = []
    for item in questions:
        chunks = await service.search(str(item["question"]), domain=item["domain"], top_k=RETRIEVAL_TOP_K)
        evidence = {ev["chunk_id"] for ev in item["evidence"]}
        top = [{"chunk_id": c.chunk_id, "language": c.language, "score": round(float(c.score), 4)} for c in chunks]
        records.append(
            {
                "id": item["id"],
                "group": item["group"],
                "question": item["question"],
                "hit": any(c.chunk_id in evidence for c in chunks),
                "top_k": top,
            }
        )
    return records


class _RecordingLLM:
    """Wraps an :class:`LLMClient` and records the system prompt and messages sent."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.provider: str = str(getattr(inner, "provider", "unknown"))
        self.model = getattr(inner, "model", "unknown")
        self.last_system: Optional[str] = None
        self.last_messages: List[Any] = []

    async def complete(self, messages: Any, system: Optional[str] = None, *, json_mode: bool = False) -> str:
        self.last_system, self.last_messages = system, list(messages)
        return str(await self._inner.complete(messages, system=system, json_mode=json_mode))

    def stream(self, messages: Any, system: Optional[str] = None) -> Any:
        self.last_system, self.last_messages = system, list(messages)
        return self._inner.stream(messages, system=system)

    async def aclose(self) -> None:
        closer = getattr(self._inner, "aclose", None)
        if closer is not None:
            await closer()


async def run_answers(
    service: Any,
    llm: Any,
    questions: Sequence[Mapping[str, Any]],
    *,
    mode: str,
) -> List[Dict[str, Any]]:
    """Run each question through :class:`DefaultChatOrchestrator` and check the reply."""
    from app.db.chat_repository import InMemoryChatRepository
    from app.services.chat.defaults import (
        DefaultContextRetriever,
        PassthroughRouter,
        PlaceholderPromptBuilder,
    )
    from app.services.chat.events import CitationsEvent, ErrorEvent, TokenEvent
    from app.services.chat.orchestrator import DefaultChatOrchestrator
    from app.services.chat.protocols import ChatTurnInput
    from app.services.language import LANGUAGE_NAMES
    from app.services.reranker import NoOpReranker

    records: List[Dict[str, Any]] = []
    for item in questions:
        repo = InMemoryChatRepository()
        retriever = DefaultContextRetriever(service, settings, reranker=NoOpReranker(app_settings=settings))
        recorder = _RecordingLLM(llm)
        orchestrator = DefaultChatOrchestrator(
            router=PassthroughRouter(),  # routing is not under test: use the labeled domain
            retriever=retriever,
            prompt_builder=PlaceholderPromptBuilder(),
            llm_client=recorder,
            repository=repo,
        )
        session = await repo.create_session(domain=item["domain"])
        user_msg = await repo.add_message(session.id, "user", str(item["question"]))
        parts: List[str] = []
        citations: List[Any] = []
        status = "generated"
        t0 = time.perf_counter()
        async for event in orchestrator.run(
            ChatTurnInput(
                session_id=session.id,
                user_message_id=user_msg.id,
                message=str(item["question"]),
                hint_domain=item["domain"],
            )
        ):
            if isinstance(event, TokenEvent):
                parts.append(event.text)
            elif isinstance(event, CitationsEvent):
                citations = list(event.citations)
            elif isinstance(event, ErrorEvent):
                status = f"error:{event.code}"
        outcome = retriever.last_outcome
        sources = list(outcome.sources) if outcome is not None else []
        if status == "generated" and recorder.last_system is None:
            status = "not_found_fallback"
        answer = "".join(parts)
        expected = str(item["expected_reply_language"])
        rule = f"Write your entire answer in {LANGUAGE_NAMES[expected]}"
        last_user = recorder.last_messages[-1].content if recorder.last_messages else None
        prompt_ok = bool(recorder.last_system and rule in recorder.last_system and last_user == item["question"])
        check = check_answer_language(answer, expected)
        records.append(
            {
                "id": item["id"],
                "group": item["group"],
                "question": item["question"],
                "expected": expected,
                "status": status,
                "latency_s": round(time.perf_counter() - t0, 2),
                "prompt_language_ok": prompt_ok,
                "check": check.__dict__,
                "citations": check_citations(answer, citations, sources) if status == "generated" else None,
                "answer": answer if mode == "real" else None,
            }
        )
        print(f"  {item['id']:<5} {status:<20} expected={expected} found={check.found}", flush=True)
    return records


def _git_commit() -> str:
    env = os.environ.get("GIT_COMMIT")
    if env:
        return env
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, cwd=REPO_ROOT
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _metadata() -> Dict[str, Any]:
    from app.prompts.advising import ADVISING_PROMPT_VERSION
    from app.prompts.chat_placeholder import PLACEHOLDER_PROMPT_VERSION
    from app.prompts.internships import INTERNSHIPS_PROMPT_VERSION

    return {
        "run_id": uuid.uuid4().hex[:12],
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "commit": _git_commit(),
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor() or platform.machine(),
            "cpu_count": os.cpu_count(),
            "python": sys.version.split()[0],
            "note": os.environ.get("EVAL_MACHINE_NOTE", ""),
        },
        "prompt_versions": {
            "advising": ADVISING_PROMPT_VERSION,
            "internships": INTERNSHIPS_PROMPT_VERSION,
            "placeholder": PLACEHOLDER_PROMPT_VERSION,
        },
        "settings": {
            "EMBEDDING_MODEL": settings.EMBEDDING_MODEL,
            "RERANKER_ENABLED": settings.RERANKER_ENABLED,
            "CHAT_CONTEXT_CHUNKS": settings.CHAT_CONTEXT_CHUNKS,
            "RETRIEVAL_DENSE_MIN_SCORE": settings.RETRIEVAL_DENSE_MIN_SCORE,
            "LLM_PROVIDER": settings.LLM_PROVIDER,
            "DEFAULT_LLM_MODEL": settings.DEFAULT_LLM_MODEL,
            "LLM_TEMPERATURE": settings.LLM_TEMPERATURE,
            "LLM_MAX_TOKENS": settings.LLM_MAX_TOKENS,
            "retrieval_top_k": RETRIEVAL_TOP_K,
            "answer_checker_thresholds": {
                "arabic_min_ratio": ARABIC_MIN_RATIO,
                "english_max_arabic_ratio": ENGLISH_MAX_ARABIC_RATIO,
            },
        },
    }


async def _probe_llm(llm: Any) -> Tuple[bool, str]:
    from app.llm.base import ChatMessage

    try:
        await asyncio.wait_for(
            llm.complete([ChatMessage(role="user", content="Reply with OK.")], system="Reply with OK."),
            timeout=30.0,
        )
        return True, "ok"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def append_run(output: Path, query_sha: str, query_path: Path, questions: Sequence[Any], run: Dict[str, Any]) -> None:
    """Append ``run`` to the results file, refusing a changed (unfrozen) query set."""
    if output.exists():
        data = json.loads(output.read_text(encoding="utf-8"))
        if data["query_set"]["sha256"] != query_sha:
            raise SystemExit(
                f"Query set changed (sha256 {query_sha} != {data['query_set']['sha256']}). "
                "The set is frozen: questions and labels may not change between runs."
            )
    else:
        try:
            rel = str(query_path.resolve().relative_to(REPO_ROOT))
        except ValueError:
            rel = str(query_path)
        data = {
            "query_set": {
                "path": rel.replace("\\", "/"),
                "sha256": query_sha,
                "count": len(questions),
                "groups": group_counts(questions),
            },
            "runs": [],
        }
    data["runs"].append(run)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _print_table(title: str, rows: Mapping[str, Optional[Mapping[str, Any]]]) -> None:
    print(f"\n{title}")
    for group, r in rows.items():
        if r:
            rate = "n/a" if r["rate"] is None else f"{r['rate'] * 100:5.1f}%"
            print(f"  {group:<9} {r['hits']:>3}/{r['total']:<3} {rate}")


async def async_main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(prog="app.eval.language_eval", description=__doc__.split("\n")[0])
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--resolver-only", action="store_true", help="Only resolver accuracy (no DB/LLM).")
    parser.add_argument("--llm", choices=("fake", "real"), default="fake")
    parser.add_argument("--no-write", action="store_true", help="Print results without appending a run.")
    parser.add_argument(
        "--ids",
        default="",
        help="Comma-separated question ids to run (e.g. to retry turns the LLM endpoint failed). "
        "The frozen set and its hash are unchanged; the run records which ids it covered.",
    )
    args = parser.parse_args(argv)

    all_questions, sha = load_query_set(args.queries)
    wanted = {i.strip() for i in args.ids.split(",") if i.strip()}
    unknown = wanted - {str(q["id"]) for q in all_questions}
    if unknown:
        raise SystemExit(f"Unknown question ids: {sorted(unknown)}")
    questions = [q for q in all_questions if not wanted or q["id"] in wanted]
    run = _metadata()
    run["query_set_sha256"] = sha
    run["question_ids"] = "all" if not wanted else sorted(wanted)
    run["resolver"] = evaluate_resolver(questions)
    _print_table("Reply-language resolver accuracy", run["resolver"]["per_group"])
    for f in run["resolver"]["failures"]:
        print(f"  RESOLVER FAIL {f['id']}: expected {f['expected']} got {f['resolved']} ({f['reason']})")

    if not args.resolver_only:
        from app.ingestion.store import create_pool
        from app.llm.factory import build_llm_client
        from app.llm.fake import FakeLLMClient
        from app.services.embedding_client import get_embedder
        from app.services.retrieval import build_retrieval_service

        if not settings.DATABASE_URL:
            raise SystemExit("DATABASE_URL is required for retrieval and answer evaluation.")
        pool = await create_pool(settings.DATABASE_URL)
        try:
            corpus, corpus_summary = await _load_corpus(pool)
            run["corpus"] = {
                "documents": corpus_summary,
                "total_chunks": len(corpus),
            }
            problems = verify_query_set(questions, corpus)
            run["query_set_verification"] = {"ok": not problems, "problems": problems}
            print(f"\nQuery-set verification against the corpus: {'ok' if not problems else problems}")

            embedder = get_embedder()
            await embedder.warmup()
            service = build_retrieval_service(pool, embedder=embedder)
            retrieval_records = await run_retrieval(service, questions)
            run["retrieval"] = summarize_retrieval(retrieval_records)
            _print_table("Retrieval hit rate (top 5, dense, re-ranking off)", run["retrieval"]["per_group"])

            if args.llm == "real":
                llm: Any = build_llm_client(settings)
                reachable, note = await _probe_llm(llm)
                run["llm_probe"] = {"reachable": reachable, "note": note}
                if not reachable:
                    print(f"\nLLM not reachable ({note}); answer-language compliance not verified.")
                    run["answer_language"] = {"status": "not verified", "reason": f"LLM unreachable: {note}"}
                    llm = None
            else:
                llm = FakeLLMClient(responses=["Fake answer [1]."] * (len(questions) + 1))
            if llm is not None:
                answer_records = await run_answers(service, llm, questions, mode=args.llm)
                run["answer_language"] = summarize_answers(answer_records, args.llm)
                run["answer_records"] = answer_records
                if args.llm == "real":
                    _print_table("Answer-language compliance (real LLM)", run["answer_language"]["per_group"])
                    for f in run["answer_language"]["failures"]:
                        print(f"  ANSWER FAIL {f['id']} expected={f['expected']} found={f['found']}: {f['question']}")
                _print_table("System prompt states the expected language", run["answer_language"]["prompt_language_rule"])
                _print_table("Citations match retrieved chunks", run["answer_language"]["citations"])
                closer = getattr(llm, "aclose", None)
                if closer is not None:
                    await closer()
        finally:
            await pool.close()

    if not args.no_write:
        append_run(args.output, sha, args.queries, all_questions, run)
        print(f"\nAppended run {run['run_id']} to {args.output}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Synchronous wrapper."""
    return asyncio.run(async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
