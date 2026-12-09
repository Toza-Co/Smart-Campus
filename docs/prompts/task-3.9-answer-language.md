# Task 3.9: Enforce answer language and add cross-lingual retrieval tests

Smart Campus backend (FastAPI, PostgreSQL + pgvector, local bge-m3 embeddings, Colab-hosted LLM). GitHub issue #96. Track: AI. Depends on 3.2 and 3.7 (both closed).

## Goal
A student asking in Arabic about a rule that exists only in an English document (or the reverse) must get an answer in the correct language, with the citation pointing to the original source. Add one language resolver, put the reply language into the system prompt, and test cross-lingual retrieval and answer language explicitly.

Acceptance criteria from the issue:
1. The response language matches the question language on the full test set.
2. The cross-lingual hit rate is reported separately (ar->en and en->ar).
3. Mixed-language questions have defined behavior.

## Decisions already made (do not change them)
1. **No extra per-request line.** Do not append a language instruction to the user turn. The resolved reply language goes **inside the system prompt**, by turning the existing "LANGUAGE MATCHING" rule (rule 5 in `backend/app/prompts/advising.py`, and the equivalent in the internships prompt) into a template slot. If the evaluation shows the system-prompt slot is not enough, report it and ask me. Do not add a trailing line on your own.
2. **Reply language resolution order:**
   1. **Explicit request in the message** wins ("answer in English", "reply in Arabic", Arabic phrases such as "جاوب بالعربي" or "جاوبني بالانجليزي", and similar). If the message asks for both languages, or it is unclear, ignore it and continue.
   2. **Otherwise count letters.** Remove course codes (such as `CSC 381`, `MATH202`), grade symbols (`A+`, `CGPA`, `INC`), URLs and numbers first. Arabic-script letters vs Latin letters.
   3. **The majority language wins. Ties and no letters go to English.** Pure Arabic questions are answered in Arabic. The English tie-break applies only to genuinely mixed or empty questions. (This is my reading of the instruction "if the question is mixed and no language was requested, prefer English". It must not turn Arabic questions into English answers.)
3. **Arabic answers use Modern Standard Arabic**, even when the question is in Egyptian dialect. Say so in the system prompt.
4. **Latin-script Arabic (Arabizi, for example "ezay a2adem")** counts as Latin, so the answer is in English. Add test questions for it.
5. Keep course codes, grade symbols and article numbers in their standard form in answers.

## Rules
- Run `git status` and `git fetch origin` first. Do not discard or stash existing changes. Read `CLAUDE.md` and the contributing docs if they exist.
- Branch hierarchy: `test` -> AI track branch -> task branch. Identify the AI track branch from the remote branches. Create `feature/answer-language` from the updated track branch. If it is behind or has diverged from `test`, report and ask. Do not merge or rebase shared branches.
- Save this prompt unchanged as `docs/prompts/task-3.9-answer-language.md` (or the repo's prompt folder) and commit it first.
- Open a pull request into the AI track branch with `Refs #96`. Do not merge, force-push, or push to `test` or a track branch.
- Do not change the re-ranker default (it stays off) or the intent router's routing logic. You may change only how the router's fixed messages pick their language, because they must use the same resolver.
- Never invent a result or a label review. Write "not verified" with the reason.
- No student data. Use only the official documents and synthetic questions.

## Phase A: inspect, then wait for approval
1. Read where language is decided today: `detect_language` (`backend/app/ingestion/normalize.py`), `is_mostly_arabic` (`services/chat/orchestrator.py`), `select_reply_language` and the fixed messages (`services/router/messages.py`), and `services/chat/defaults.py`. Report every place that chooses a reply language, and which tests assert the current tie-break to Arabic.
2. Read how the advising and internships prompts are built, including how the few-shot examples are chosen. Report whether examples in the other language could bias the answer language, and propose the fix (for example, examples in the reply language only).
3. Check the corpus languages per document and per chunk (the benchmark doc lists 31 Arabic, 53 English and 2 mixed chunks in the bylaws, and 9 English chunks in the internship guidelines). Report how many rules exist in only one language. These are the only valid cross-lingual test cases.
4. Read `backend/app/eval/router_eval.py` and `reranker_eval.py` and follow their structure. Read `backend/data/smoke_queries.json` (it labels queries with keywords, not chunks).
5. Check whether the Colab LLM endpoint is configured locally. Real answer-language measurement needs it.
6. Report the findings, the files you expect to change, and the exact list of explicit-language phrases you plan to support. **Wait for my approval.**

## Phase B: implementation
- **One resolver**, for example `resolve_reply_language(text) -> ReplyLanguage` with `language` (`"ar"` or `"en"`) and `reason` (`explicit`, `majority`, `tie_english`, `no_letters`). Use it everywhere a reply language is chosen: the prompts, the not-found fallbacks, and the router's fixed messages. Remove the duplicate implementations. List every existing test whose expected behavior changed (the tie-break) and update them deliberately.
- Keep `detect_language` (it also labels chunks and the router's `language` field). Do not change its thresholds.
- **Prompt:** the system prompt rule states the resolved language by name, plus the Modern Standard Arabic rule and the rule to keep codes and symbols. Version the prompt (bump its version string, as the repo does for other prompts). Do not append anything to the user turn.
- **Citations:** a cited source and section heading must be the original chunk's own document name and heading, not a translation. Do not change the existing citation format.
- **Answer-language checker** (for the evaluation, not for runtime): strip citation markers (`[n]`), `source=...` segments, article headings (`المادة (N)`, `Article N`), code spans, course codes and numbers, then require at least 70% of the remaining letters to be Arabic for an Arabic answer and at most 30% for an English one. Anything in between fails as "mixed". Fix these thresholds now. Do not tune them on results.

## Phase C: test set and evaluation
Create `backend/data/language_eval_queries.json` (or the repo's data location) and `backend/app/eval/language_eval.py`, following the structure of the other eval scripts.

Fields per question: `id`, `question`, `question_style` (`ar_msa`, `ar_dialect`, `en`, `mixed`, `arabizi`, `explicit`), `expected_reply_language`, `evidence` (document, section or heading and chunk language, at chunk level), `cross_lingual` (`ar->en`, `en->ar` or `none`), and `review_status` (`unreviewed` until a person who reads Arabic reviews it).

Minimum groups, about 80 questions:
- ar->ar: 15 (include some in Egyptian dialect).
- en->en: 15.
- ar->en: 10 (evidence only in English chunks).
- en->ar: 10 (evidence only in Arabic chunks).
- Mixed, with codes and without: 10.
- Arabizi: 10 (expected English).
- Explicit language request, both directions: 8.

Rules for the set:
- Cross-lingual questions must contain no course code or other token that would match the other-language chunk by surface form. Verify against the corpus that no chunk in the question's own language answers it. If you cannot find enough valid cases, report the real counts. Do not pad.
- Label evidence by inspecting the real chunks. Mark every label "unreviewed".
- Freeze the question set before running any evaluation. Prompt wording may change between runs (keep a log of every run and prompt version), but the questions and labels may not.

Evaluation outputs:
1. **Retrieval hit rate** (any labeled evidence chunk in the top 5, dense search with re-ranking off, as the default), reported separately for ar->en and en->ar, with same-language groups as a baseline. Report the counts. Groups this small cannot support strong claims. Report the Arabizi retrieval hit rate separately as informational.
2. **Reply-language resolution accuracy** of the resolver against `expected_reply_language`, per group. This needs no LLM.
3. **Answer-language compliance** per group, using the real Colab LLM (qwen2.5:7b-instruct) through the normal chat generation path. List every failure with question, expected language, and the language the checker found. If Colab is not available, run the fake-LLM part, mark this one "not verified", and give the command to run it later.
4. Whether cited sources point to the original document and heading (compare with the retrieved chunk).

Record the machine, commit, corpus (documents and chunk counts), settings and prompt version in the results. Commit the results file and a short doc `docs/answer_language.md` with the rules, the group counts, the results and the limits (Arabizi, small groups, unreviewed labels).

## Unit tests (fakes only, no model downloads, no network)
- Resolver: pure Arabic, pure English, mixed with a majority each way, exact tie -> English, no letters -> English, Arabizi -> English, course codes and grade symbols not counted, explicit requests in both languages and in Arabic phrasing, a request for both languages ignored.
- The system prompt contains the resolved language and the Modern Standard Arabic rule, and nothing language-related is appended to the user turn (use a fake LLM client and inspect the messages).
- Not-found fallbacks and the router's fixed messages use the resolver.
- The answer-language checker: Arabic answer with English codes passes, English answer citing an Arabic heading passes, a mixed answer fails.
- Retrieval keeps returning chunks of both languages when the question is in one language (language is not used as a retrieval filter).
Run the existing tests, `flake8` and `mypy` the way CI does.

## Out of scope
Changing retrieval ranking, turning on the re-ranker, setting `RETRIEVAL_DENSE_MIN_SCORE`, a retry-on-wrong-language loop, translating chunks, and frontend changes.

## Final report
PR link, files changed, the findings from Phase A and what I approved, the resolver rules as implemented, tests whose expected behavior changed, group counts, the three results tables (retrieval, resolver, answer language), every failure listed, what was not verified, and open questions. If the answer-language compliance on the real LLM is below 100%, say so plainly and say what you would try next. Do not hide it.
