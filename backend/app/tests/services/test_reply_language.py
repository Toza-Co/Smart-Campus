"""Task 3.9: shared reply-language resolver, prompt slot, fallbacks and evaluation helpers.

Fakes only: no model downloads, no network. The retrieval test uses the
throwaway test database fixtures from ``conftest.py`` with ``FakeQueryEmbedder``.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Optional, Sequence

import asyncpg
import pytest

from app.db.chat_repository import InMemoryChatRepository
from app.eval.language_eval import (
    ARABIC_MIN_RATIO,
    DEFAULT_QUERIES,
    ENGLISH_MAX_ARABIC_RATIO,
    append_run,
    check_answer_language,
    evaluate_resolver,
    load_query_set,
    verify_query_set,
)
from app.ingestion.normalize import detect_language, normalize_text
from app.ingestion.store import ChunkRecord, KnowledgeStore, chunk_id, content_hash
from app.llm.base import ChatMessage
from app.llm.fake import FakeLLMClient
from app.prompts.advising import ADVISING_PROMPT_VERSION, AdvisingPromptBuilder
from app.prompts.chat_placeholder import (
    FALLBACK_NOT_FOUND_AR,
    FALLBACK_NOT_FOUND_EN,
    PLACEHOLDER_PROMPT_VERSION,
    fallback_not_found_message,
)
from app.prompts.internships import INTERNSHIPS_PROMPT_VERSION, InternshipsPromptBuilder
from app.schemas.chat import ChatDomain
from app.services.chat.defaults import (
    DefaultContextRetriever,
    PassthroughRouter,
    PlaceholderPromptBuilder,
)
from app.services.chat.events import TokenEvent
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatTurnInput,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.embedding_client import FakeQueryEmbedder
from app.services.language import resolve_reply_language
from app.services.reranker import NoOpReranker
from app.services.retrieval import RetrievalService, RetrievedChunk, SearchResultWithTimings
from app.services.router.messages import (
    CLARIFY_MESSAGE_AR,
    CLARIFY_MESSAGE_EN,
    OUT_OF_SCOPE_MESSAGE_AR,
    get_fixed_message,
)
from app.services.router.policy import apply_routing_policy
from app.services.router.types import Intent, RouteAction


# --------------------------------------------------------------------------- #
# Resolver
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "language", "reason"),
    [
        ("ما هي شروط التسجيل في الفصل الصيفي؟", "ar", "majority"),
        ("What are the registration rules for the summer term?", "en", "majority"),
        ("ما هي شروط التسجيل in the summer?", "ar", "majority"),
        ("What are the rules for الانسحاب?", "en", "majority"),
        ("اهلا test", "en", "tie_english"),
        ("", "en", "no_letters"),
        ("123 456 ؟", "en", "no_letters"),
        ("ezay a2adem 3la el internship?", "en", "majority"),  # Arabizi counts as Latin
        ("eh el prerequisites bta3et CSC 381?", "en", "majority"),
        # Course codes and grade symbols are not counted.
        ("ما هي متطلبات CSC 381 و MATH202 و CSEC-341؟", "ar", "majority"),
        ("عايز اعرف ال A+ و CGPA و INC", "ar", "majority"),
        ("CSC 381 MATH202 A+ CGPA INC 3.5", "en", "no_letters"),
        ("https://www.nu.edu.eg/some/very/long/english/path ما هو", "ar", "majority"),
    ],
)
def test_resolver_letter_majority_rules(text: str, language: str, reason: str) -> None:
    resolved = resolve_reply_language(text)
    assert (resolved.language, resolved.reason) == (language, reason)


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("What are the prerequisites for CSC 381? Please answer in Arabic.", "ar"),
        ("Explain the honors rules, reply to me in Arabic", "ar"),
        ("What is the probation rule, in Arabic please", "ar"),
        ("ما هي شروط الإنذار الأكاديمي؟ answer in English", "en"),
        ("ما هي شروط الإنذار الأكاديمي؟ use English", "en"),
        ("ايه شروط التحويل؟ جاوبني بالانجليزي", "en"),
        ("ما هو الحد الأقصى للتسجيل في الصيف؟ رد علي بالإنجليزي", "en"),
        ("اشرحلي من فضلك بالإنجليزي شروط القيد", "en"),
        ("How many hours do I need? جاوب بالعربي", "ar"),
        ("How many hours do I need? باللغة العربية من فضلك", "ar"),
        ("What is the transfer rule? أجب بالعربية", "ar"),
    ],
)
def test_resolver_explicit_requests_win(text: str, language: str) -> None:
    resolved = resolve_reply_language(text)
    assert (resolved.language, resolved.reason) == (language, "explicit")


@pytest.mark.parametrize(
    ("text", "language", "reason"),
    [
        # Both languages requested -> ignored, letters decide.
        ("ما هي شروط القيد؟ answer in Arabic and English", "en", "majority"),
        ("ما هي شروط التحويل بين البرامج؟ رد علي بالانجليزي والعربي", "ar", "majority"),
        ("ما هي شروط الانسحاب من المقررات؟ reply in both languages", "ar", "majority"),
        # Negated request -> ignored.
        ("ما هي شروط الانسحاب من المقررات الدراسية؟ don't answer in English", "ar", "majority"),
        # Bare language mention is not a request.
        ("Is the course taught in English or Arabic?", "en", "majority"),
        ("ما هو مقرر اللغة الانجليزية المطلوب؟", "ar", "majority"),
    ],
)
def test_resolver_ignores_unclear_or_both_language_requests(
    text: str, language: str, reason: str
) -> None:
    resolved = resolve_reply_language(text)
    assert (resolved.language, resolved.reason) == (language, reason)


# --------------------------------------------------------------------------- #
# Prompts: resolved language in the system prompt, nothing added to the user turn
# --------------------------------------------------------------------------- #
def _chunk(content: str, *, source_file: str, domain: str, language: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"{source_file}#0001",
        content=content,
        source_file=source_file,
        section=None,
        score=0.9,
        language=language,
        domain=domain,
        department="ITCS",
        academic_year="2025-2026",
        chunk_index=1,
        page_start=5,
        page_end=5,
    )


_EN_CHUNK = _chunk(
    "## 3. External Courses Enrollment\nStudents commit around 120 hours for COMM401.",
    source_file="internships_guidelines_v10.md",
    domain="internships",
    language="en",
)
_AR_CHUNK = _chunk(
    "## مادة )10(: شروط التسجيل\nالحد الأقصى للساعات المسجلة 21 ساعة معتمدة.",
    source_file="bylaws_2025_shared_front.md",
    domain="advising",
    language="ar",
)


@pytest.mark.parametrize(
    ("builder", "chunk", "version"),
    [
        (AdvisingPromptBuilder(), _EN_CHUNK, ADVISING_PROMPT_VERSION),
        (InternshipsPromptBuilder(), _EN_CHUNK, INTERNSHIPS_PROMPT_VERSION),
    ],
)
@pytest.mark.parametrize(
    ("question", "name", "other_example_tag"),
    [
        ("كم ساعة مطلوبة للدورات الخارجية؟", "Arabic", "(EN):"),
        ("What is the maximum credit load?", "English", "(AR):"),
    ],
)
def test_domain_prompts_state_resolved_language_and_msa_rule(
    builder: Any, chunk: RetrievedChunk, version: str, question: str, name: str, other_example_tag: str
) -> None:
    decision = RoutingDecision(domain="advising", intent="x", confidence=1.0)
    history = [ChatMessage(role="user", content="مرحبا"), ChatMessage(role="assistant", content="أهلاً")]
    bundle = builder.build(decision, history, [chunk], question)

    assert f"5. REPLY LANGUAGE: Write your entire answer in {name}" in bundle.system
    assert "Modern Standard Arabic" in bundle.system
    assert "without translating them" in bundle.system
    assert "LANGUAGE MATCHING" not in bundle.system
    # Few-shot examples only in the reply language.
    assert other_example_tag not in bundle.system
    # The user turn is the question, unchanged; nothing language-related is appended.
    assert bundle.messages[-1] == ChatMessage(role="user", content=question)
    assert [m.content for m in bundle.messages[:-1]] == ["مرحبا", "أهلاً"]
    assert bundle.prompt_version == version


def test_prompt_versions_bumped_for_task_3_9() -> None:
    assert ADVISING_PROMPT_VERSION == "advising-v2"
    assert INTERNSHIPS_PROMPT_VERSION == "internships-v2"
    assert PLACEHOLDER_PROMPT_VERSION == "placeholder-v1"


def test_general_prompt_states_resolved_language() -> None:
    bundle = PlaceholderPromptBuilder().build(
        RoutingDecision(domain=None, intent="unrouted", confidence=0.0),
        [],
        [_AR_CHUNK],
        "What is the registration limit? جاوب بالعربي",
    )
    assert "REPLY LANGUAGE: Write your entire answer in Arabic" in bundle.system
    assert "Modern Standard Arabic" in bundle.system
    assert bundle.messages[-1].content == "What is the registration limit? جاوب بالعربي"


class _CannedRetriever:
    def __init__(self, chunks: Sequence[RetrievedChunk]) -> None:
        self._chunks = list(chunks)
        self.last_outcome = None

    async def retrieve(self, query: str, decision: RoutingDecision, filters: RetrievalFilters) -> list[RetrievedChunk]:
        _ = (query, decision, filters)
        return list(self._chunks)


async def _run_turn(
    orchestrator: DefaultChatOrchestrator, repo: InMemoryChatRepository, message: str, domain: Optional[ChatDomain]
) -> list[Any]:
    session = await repo.create_session(domain=domain)
    user = await repo.add_message(session.id, "user", message)
    return [
        ev
        async for ev in orchestrator.run(
            ChatTurnInput(session_id=session.id, user_message_id=user.id, message=message, hint_domain=domain)
        )
    ]


@pytest.mark.asyncio
async def test_cross_lingual_turn_sends_language_in_system_prompt_only() -> None:
    """Arabic question over an English chunk: the LLM sees 'Arabic' in the system
    prompt and the user turn exactly as typed (inspected through the fake client)."""
    repo = InMemoryChatRepository()
    fake_llm = FakeLLMClient(responses=["يجب تخصيص حوالي 120 ساعة [1]."])
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=_CannedRetriever([_EN_CHUNK]),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=fake_llm,
        repository=repo,
    )
    question = "كم ساعة يجب أن أقضيها في الدورات الخارجية؟"
    await _run_turn(orchestrator, repo, question, "internships")

    assert len(fake_llm.calls) == 1
    messages, system, _ = fake_llm.calls[0]
    assert system is not None and "Write your entire answer in Arabic" in system
    assert "Modern Standard Arabic" in system
    assert [(m.role, m.content) for m in messages] == [("user", question)]


# --------------------------------------------------------------------------- #
# Not-found fallbacks and router fixed messages use the resolver
# --------------------------------------------------------------------------- #
def test_fallback_not_found_message_follows_resolver() -> None:
    assert fallback_not_found_message("أين أرفع نموذج التدريب؟") == FALLBACK_NOT_FOUND_AR
    assert fallback_not_found_message("Where do I submit the form?") == FALLBACK_NOT_FOUND_EN
    assert fallback_not_found_message("اهلا test") == FALLBACK_NOT_FOUND_EN  # tie -> English
    assert fallback_not_found_message("Where do I submit the form? جاوب بالعربي") == FALLBACK_NOT_FOUND_AR


class _EmptySearch:
    async def search_with_timings(self, query: str, **kwargs: Any) -> SearchResultWithTimings:
        _ = (query, kwargs)
        return SearchResultWithTimings(chunks=[], embed_ms=0.0, db_ms=0.0, total_ms=0.0)


@pytest.mark.asyncio
async def test_retriever_and_orchestrator_not_found_use_resolver() -> None:
    retriever = DefaultContextRetriever(
        _EmptySearch(),  # type: ignore[arg-type]
        reranker=NoOpReranker(),
    )
    decision = RoutingDecision(domain="advising", intent="x", confidence=1.0)
    outcome = await retriever.retrieve_with_outcome(
        "What is the rule for CSC 381? جاوب بالعربي", decision, RetrievalFilters()
    )
    assert outcome.status == "not_found"
    assert outcome.answer == FALLBACK_NOT_FOUND_AR

    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["never"])
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=_CannedRetriever([]),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=llm,
        repository=repo,
    )
    events = await _run_turn(orchestrator, repo, "اهلا test", "advising")
    tokens = [e.text for e in events if isinstance(e, TokenEvent)]
    assert tokens == [FALLBACK_NOT_FOUND_EN]
    assert llm.calls == []


def test_router_fixed_messages_use_resolver() -> None:
    # Text decides; the router's detected language is only used when there is no text.
    assert get_fixed_message(RouteAction.CLARIFY, "en", "Hi there, answer in Arabic") == CLARIFY_MESSAGE_AR
    assert get_fixed_message(RouteAction.CLARIFY, "mixed", "اهلا test") == CLARIFY_MESSAGE_EN
    assert get_fixed_message(RouteAction.CLARIFY, "ar") == CLARIFY_MESSAGE_AR
    assert get_fixed_message(RouteAction.CLARIFY, "mixed") == CLARIFY_MESSAGE_EN

    decision = apply_routing_policy(
        intent=Intent.OUT_OF_SCOPE,
        confidence=0.95,
        threshold=0.7,
        language=detect_language("What is the weather? جاوب بالعربي"),
        method="llm",
        raw_text_for_lang_tiebreak="What is the weather? جاوب بالعربي",
    )
    assert decision.response_text == OUT_OF_SCOPE_MESSAGE_AR


class _ClarifyRouter:
    async def route(self, message: str, hint_domain: Any, history: Sequence[Any]) -> RoutingDecision:
        _ = (hint_domain, history)
        return RoutingDecision(
            domain=None,
            intent=None,
            confidence=0.1,
            action=RouteAction.CLARIFY,
            language=detect_language(message),
            response_text=None,
        )


@pytest.mark.asyncio
async def test_orchestrator_fixed_message_without_response_text_uses_resolver() -> None:
    repo = InMemoryChatRepository()
    orchestrator = DefaultChatOrchestrator(
        router=_ClarifyRouter(),
        retriever=_CannedRetriever([]),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=FakeLLMClient(responses=["never"]),
        repository=repo,
    )
    events = await _run_turn(orchestrator, repo, "اهلا test", None)
    assert [e.text for e in events if isinstance(e, TokenEvent)] == [CLARIFY_MESSAGE_EN]


# --------------------------------------------------------------------------- #
# Answer-language checker (evaluation only)
# --------------------------------------------------------------------------- #
def test_checker_thresholds_are_fixed() -> None:
    assert (ARABIC_MIN_RATIO, ENGLISH_MAX_ARABIC_RATIO) == (0.70, 0.30)


def test_checker_arabic_answer_with_english_codes_passes() -> None:
    answer = (
        "وفقاً لوثيقة `bylaws_2025_cs.md` (source=bylaws_2025_cs.md) [1]، فإن المتطلبات السابقة "
        "لمقرر CSC 381 هي MATH 313 و MATH 122 أو MATH 223، والمقرر يمنح 3 ساعات معتمدة [1]."
    )
    result = check_answer_language(answer, "ar")
    assert result.passed and result.found == "ar"


def test_checker_english_answer_citing_arabic_heading_passes() -> None:
    answer = (
        "According to `bylaws_2025_shared_front.md`, **المادة (10): شروط التسجيل** [1], students "
        "may register at most six credit hours in the optional summer term, and this limit can be "
        "raised to nine credit hours when the student needs them to graduate [1]."
    )
    result = check_answer_language(answer, "en")
    assert result.passed and result.found == "en"


def test_checker_mixed_answer_fails() -> None:
    answer = (
        "The maximum load in the summer term هو ست ساعات معتمدة ويمكن رفعه إلى تسع ساعات "
        "for students who are about to graduate [1]."
    )
    for expected in ("ar", "en"):
        result = check_answer_language(answer, expected)
        assert result.found == "mixed" and not result.passed
    assert check_answer_language("[1] [2] 123", "en").found == "no_letters"


# --------------------------------------------------------------------------- #
# Frozen query set and evaluation helpers
# --------------------------------------------------------------------------- #
def test_committed_query_set_meets_group_minimums_and_rules() -> None:
    questions, _ = load_query_set(DEFAULT_QUERIES)
    counts: dict[str, int] = {}
    for q in questions:
        counts[q["group"]] = counts.get(q["group"], 0) + 1
    minimums = {"ar->ar": 15, "en->en": 15, "ar->en": 10, "en->ar": 10, "mixed": 10, "arabizi": 10, "explicit": 8}
    for group, minimum in minimums.items():
        assert counts.get(group, 0) >= minimum, group
    assert len({q["id"] for q in questions}) == len(questions)
    assert all(q["review_status"] == "unreviewed" for q in questions)
    assert all(q["expected_reply_language"] == "en" for q in questions if q["group"] == "arabizi")
    code_re = re.compile(r"[A-Za-z]{2,5}\s?\d{3}")
    for q in questions:
        if q["cross_lingual"] != "none":
            assert not code_re.search(q["question"]), q["id"]
            assert q["cross_lingual"] == q["group"]
            assert all(ev["chunk_language"] == q["group"].split("->")[1] for ev in q["evidence"])
            assert q["cross_lingual_check"]["own_language_terms"]


def test_resolver_eval_reports_per_group_and_failures() -> None:
    questions = [
        {"id": "a", "group": "mixed", "question": "اهلا test", "expected_reply_language": "en"},
        {"id": "b", "group": "mixed", "question": "اهلا test", "expected_reply_language": "ar"},
    ]
    report = evaluate_resolver(questions)
    assert report["per_group"]["mixed"] == {"hits": 1, "total": 2, "rate": 0.5}
    assert [f["id"] for f in report["failures"]] == ["b"]


def test_verify_query_set_flags_bad_labels() -> None:
    corpus = {
        "en.md#0001": {"content": "Students present for 15 minutes.", "language": "en"},
        "ar.md#0001": {"content": "مدة العرض 15 دقيقة", "language": "ar"},
    }
    good = {
        "id": "q1",
        "question": "كم مدة العرض التقديمي؟",
        "evidence": [{"chunk_id": "en.md#0001", "needle": "15 minutes", "chunk_language": "en"}],
        "cross_lingual": "ar->en",
        "cross_lingual_check": {"own_language_terms": ["مدة", "العرض"]},
    }
    problems = verify_query_set([good], corpus)
    # The Arabic chunk answers it and shares the word "العرض": two problems.
    assert any("own-language chunk ar.md#0001" in p for p in problems)
    bad_needle = dict(good, evidence=[{"chunk_id": "en.md#0001", "needle": "20 minutes", "chunk_language": "en"}])
    assert any("needle" in p for p in verify_query_set([bad_needle], corpus))


def test_append_run_refuses_changed_query_set(tmp_path: Path) -> None:
    output = tmp_path / "results.json"
    queries = tmp_path / "q.json"
    queries.write_text(json.dumps({"questions": []}), encoding="utf-8")
    append_run(output, "sha-1", queries, [], {"run_id": "r1"})
    append_run(output, "sha-1", queries, [], {"run_id": "r2"})
    assert [r["run_id"] for r in json.loads(output.read_text(encoding="utf-8"))["runs"]] == ["r1", "r2"]
    with pytest.raises(SystemExit):
        append_run(output, "sha-2", queries, [], {"run_id": "r3"})


# --------------------------------------------------------------------------- #
# Retrieval does not filter by language
# --------------------------------------------------------------------------- #
def _record(source_file: str, index: int, content: str) -> ChunkRecord:
    from app.ingestion.embedder import FakeEmbedder

    return ChunkRecord(
        chunk_id=chunk_id(source_file, index),
        domain="advising",
        department="ITCS",
        academic_year="2025-2026",
        source_file=source_file,
        chunk_index=index,
        content=content,
        content_hash=content_hash(content),
        language=detect_language(content),
        token_count=max(1, len(content.split())),
        embedding=FakeEmbedder().embed([normalize_text(content)])[0],
    )


@pytest.mark.asyncio
async def test_retrieval_returns_both_languages_for_single_language_question(
    db_pool: asyncpg.Pool, store: KnowledgeStore
) -> None:
    ar = _record("lang_ar.md", 0, "الحد الأقصى للساعات المسجلة في الفصل الصيفي ست ساعات معتمدة.")
    en = _record("lang_en.md", 0, "Students commit around 120 hours of external courses.")
    for rec in (ar, en):
        await store.upsert_file([rec], source_file=rec.source_file, prune=False, new_chunk_count=1)
    service = RetrievalService(pool=db_pool, embedder=FakeQueryEmbedder())

    for question in ("كم ساعة في الفصل الصيفي؟", "How many hours in the summer term?"):
        chunks = await service.search(question, domain="advising", top_k=10)
        assert {c.language for c in chunks} >= {"ar", "en"}
