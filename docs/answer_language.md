# Answer language and cross-lingual retrieval (Task 3.9)

A student who asks in Arabic about a rule that exists only in an English document (or the reverse) must get the answer in the right language, with the citation pointing to the original source. This page covers how the reply language is decided, what the prompt says, how it was evaluated, the results, and the limits.

Code: `backend/app/services/language.py` (resolver), `backend/app/prompts/` (prompt slot), `backend/app/eval/language_eval.py` (evaluation).
Data: `backend/tests/data/language_eval_queries.json` (frozen question set), `backend/data/language_eval_results.json` (all runs).

## 1. How the reply language is decided

`resolve_reply_language(text)` returns a `ReplyLanguage` with a `language` (`ar` or `en`) and a `reason`. It is the only place that picks a reply language. It is used by:

- the advising, internships and general system prompts;
- the not-found fallbacks (retriever outcome and empty retrieval);
- the router's fixed messages (clarify, out of scope, general reply, unsupported).

The old duplicates (`is_mostly_arabic`, and the counting in `select_reply_language`) were removed. Before this change they disagreed on ties: the router chose Arabic, the fallbacks chose English.

Resolution order:

| Step | Rule | `reason` |
|---|---|---|
| 1 | An explicit request in the message wins (phrases below). Requests for both languages, negated requests and conflicting requests are ignored. | `explicit` |
| 2 | Otherwise count letters. Remove URLs, course codes (`CSC 381`, `MATH202`, `CSEC-341`), grade symbols (`A+`…`D-`, `F`, `W`, `P`, `GPA`, `CGPA`, `INC`) and numbers first, then compare Arabic-script letters with Latin letters. The majority wins. | `majority` |
| 3 | Equal counts go to English. | `tie_english` |
| 4 | No letters at all go to English. | `no_letters` |

Pure Arabic questions are always answered in Arabic. Arabizi ("ezay a2adem") is Latin script, so it gets English. `detect_language` (chunk labels, the router's `language` field) is unchanged.

**Explicit-request phrases supported.** Matching ignores case, Arabic diacritics, tatweel and alef/hamza variants:

- `<answer|reply|respond|write|explain|speak|talk> [me | to me] <in|using> <English|Arabic>`
- `use <English|Arabic>`
- `in <English|Arabic> please`
- Arabic verb + language:
  - verbs: `جاوب`, `جاوبني`, `أجب`, `أجبني`, `رد`, `ردي`, `رد علي`, `اكتب`, `اكتبلي`, `اشرح`, `اشرحلي`, `كلمني`, `تكلم`, optionally followed by `من فضلك` or `لو سمحت`
  - Arabic: `بالعربي`, `بالعربية`, `بالعربى`, `باللغة العربية`, `عربي`
  - English: `بالانجليزي`, `بالإنجليزي`, `بالانجليزية`, `بالانكليزي`, `باللغة الإنجليزية`, `انجليزي`
- `باللغة العربية` or `باللغة الإنجليزية`, followed by `من فضلك` or `لو سمحت`

Ignored (letter counting decides):
- both languages ("in Arabic and English", "بالعربي والانجليزي", "both languages", "باللغتين");
- negation directly before the verb (`don't`, `do not`, `not`, `never`, `لا`, `مش`, `ما`);
- a bare mention of a language ("the English requirement");
- Arabizi requests.

## 2. What the prompt says

Rule 5 of the advising and internships prompts ("LANGUAGE MATCHING") is now a per-turn slot rendered from the resolved language. The general prompt gets the same rule. Example for an Arabic reply:

> 5. REPLY LANGUAGE: Write your entire answer in Arabic, even when the context blocks are in a different language (translate their content, do not quote it in the other language). Whenever you answer in Arabic, use Modern Standard Arabic (الفصحى), even if the question is written in Egyptian or another dialect. Keep official course codes (…), grade symbols (…) and article numbers (`المادة (N)` / `Article N`) in their standard form. Cite source document names (`source=...`) and section or article headings exactly as they appear in the context blocks, without translating them.

Other changes:
- **Few-shot examples:** only examples in the reply language are shown (2 of the 4). Before, all four examples were always included, half of them in the other language.
- **User turn:** nothing is appended to it.
- **Citation format:** unchanged.
- **Prompt versions:** `advising-v2`, `internships-v2`, `placeholder-v1`.

## 3. Evaluation set

78 synthetic questions over the official documents, frozen before any evaluation run. Each run records the set's SHA-256, and the script refuses to append a run if the set has changed. **All labels are `unreviewed`**: nobody who reads Arabic has reviewed them yet.

| Group | Questions | Evidence |
|---|---:|---|
| ar->ar | 15 (5 Egyptian dialect) | Arabic chunks |
| en->en | 15 | English chunks |
| ar->en | 10 | English chunks only |
| en->ar | 10 | Arabic chunks only |
| mixed | 10 (4 with course codes, 1 with `CGPA`) | either |
| arabizi | 10 (expected English) | either |
| explicit | 8 (4 per direction) | either |

**Corpus:** 279 chunks.
- `bylaws_2025_shared_front.md`: 22 ar, 4 mixed
- `bylaws_2025_cs.md`: 5 ar, 70 en, 3 mixed
- `bylaws_2025_ai.md`: 5 ar, 40 en, 2 mixed
- `bylaws_2025_bmd.md`: 3 ar, 43 en, 3 mixed
- `bylaws_2025_csec.md`: 4 ar, 43 en, 3 mixed
- `bylaws_2025_shared_courses.md`: 25 en
- `internships_guidelines_v10.md`: 4 en

The corpus is split by language almost completely:
- **Arabic only:** the general regulations (articles 1–30) and each program's mission and objectives.
- **English only:** course tables, prerequisites, descriptions, study plans and the internships guide.

(The 31 ar / 53 en / 2 mixed counts in `docs/retrieval_benchmark.md` describe the older `CS Old Bylaws.md` corpus.)

**How evidence was labeled:** at chunk level, by inspecting the real chunks. Each label has a needle phrase that must appear in the chunk.

**Cross-lingual checks.** Each cross-lingual question was checked automatically against the corpus (and again against the ingested database in every run):
- it contains no course code;
- it shares no word with its evidence chunks by surface form;
- no chunk in the question's own language (or mixed) contains its "own-language" answer terms.

Topics present in both languages (for example training duration, which is in article 27 and in the internships guide) were left out. English questions avoid `GPA` and `CGPA`, because those tokens appear inside the Arabic chunks.

**Labels follow the rule:** the expected language for mixed and explicit questions is, by definition, what the rules above produce. Resolver accuracy on those groups therefore checks the implementation against the written rule, not human judgement.

## 4. Results

Results file: `backend/data/language_eval_results.json`, run `1121d2713eb9`.
- **Run:** commit `8c23e66`, 2026-12-09.
- **Machine:** Windows 11 host, Intel Core Ultra 9 285H, 31 GB RAM. The eval ran in Docker against a throwaway pgvector database with the corpus freshly ingested; bge-m3 on CPU.
- **Settings:**
  - re-ranker off, `RETRIEVAL_DENSE_MIN_SCORE` unset, `CHAT_CONTEXT_CHUNKS=5`
  - LLM: `qwen2.5:7b-instruct` on Colab, temperature 0.1, max tokens 1024
  - prompts: `advising-v2`, `internships-v2`, `placeholder-v1`

The groups are small (8–15 questions), so the numbers show direction, not precise rates.

### 4.1 Retrieval hit rate (any labeled evidence chunk in the top 5, dense, re-ranking off, labeled domain as filter)

| Group | Hits | Rate |
|---|---:|---:|
| **ar->en (cross-lingual)** | 9/10 | 90% |
| **en->ar (cross-lingual)** | 7/10 | 70% |
| ar->ar (baseline) | 15/15 | 100% |
| en->en (baseline) | 14/15 | 93% |
| mixed | 8/10 | 80% |
| explicit | 8/8 | 100% |
| arabizi (informational) | 6/10 | 60% |

Misses:
- **Real misses:** ea04, ea06, ea09 (en->ar: withdrawal without excuse, honours, absence limit), mx02, and az02, az06, az08, az09 (Arabizi).
- **Label gaps:** ee04, ae06 and mx07 had an unlabeled chunk ranked first that does answer them: the course descriptions `bylaws_2025_ai.md#0027` (AIS 301) and `#0028` (AIS 303). The needles missed them because the PDF text writes "AIS 201 - Introduction…" and "AIS 301 – Machine Learning" with dashes. The labels were frozen, so the numbers above count these as misses.

### 4.2 Reply-language resolver accuracy (no LLM)

78/78 correct: all seven groups at 100%. Reasons used: `majority` 70, `explicit` 8, `tie_english` 0, `no_letters` 0. For mixed and explicit questions this agreement holds by construction; see section 3.

### 4.3 Answer-language compliance (real LLM, through the normal chat generation path)

The Colab endpoint failed 15 of the 78 turns with `llm_provider_error`, after the client's retries:
- ea07, mx02, mx06, mx07, mx10, az02, az08, az09, ex01–ex07

A retry run (`19dbd5a3bac2`) found the endpoint unreachable at its probe. The endpoint was also unreachable afterwards. **These 15 are not verified.**

| Group | Passed / generated | Not generated |
|---|---:|---:|
| ar->ar | 15/15 | 0 |
| en->en | 15/15 | 0 |
| ar->en | 9/10 | 0 |
| en->ar | 9/9 | 1 |
| mixed | 5/6 | 4 |
| arabizi | 6/7 | 3 |
| explicit | 1/1 | 7 |
| **Total** | **60/63 (95.2%)** | **15** |

**Compliance is below 100%.** Every failure:

| Id | Question | Expected | Checker found | What happened |
|---|---|---|---|---|
| ae06 | ما هي المتطلبات السابقة لمقرر التعلم العميق؟ | ar | mixed (59% Arabic) | Arabic answer that also pasted the English course table verbatim, despite "do not quote it in the other language". |
| mx08 | ما هي مدة الـ presentation بتاعة التدريب؟ | ar | mixed (65% Arabic) | Short Arabic answer citing the English heading "Phase 3: Presentation" untranslated, as the prompt requires. In a short answer this pushes it under the fixed 70% threshold. |
| az04 | a2dar a5od AIS390 w AIS490 el etnein courses? | en | ar (74% Arabic) | Arabizi question answered in Arabic instead of English. |

Explicit requests are barely measured: only ex08 was generated.

### 4.4 Citations

**Structural citations:** every citation in the `citations` event carries the retrieved chunk's own document name and heading. This holds by construction, since citations are built from the chunk.

**Text-level checks** (document names written in the answer must be retrieved documents; cited `[n]` must exist) passed for 61 of the 63 generated answers:
- **ee04:** the answer names `bylaws_2025_cs.md`, which was not among the retrieved chunks for that turn.
- **az10:** the answer cites `[0]`.

## 5. Limits

- **Unreviewed labels:** the question set and evidence labels have not been reviewed by a person who reads Arabic.
- **Small groups:** 8–15 questions each. One question moves a group rate by 7–13 points.
- **Arabizi:** dense retrieval handles it worst (60% hit rate). The resolver treats it as English by design, and the model answered one Arabizi question in Arabic.
- **Checker limits:** for short Arabic answers, quoting an English heading untranslated (which the prompt requires) can push the Latin share above 30%. The thresholds were fixed before the runs and were not changed.
- **15 answers not verified** because the Colab endpoint failed.
- **Label gaps:** three retrieval labels are incomplete (see 4.1). They were not corrected, because the set is frozen.

## 6. How to run

From the repo root with `PYTHONPATH=backend`:

```bash
# Resolver accuracy only (no database, no model, no LLM)
python -m app.eval.language_eval --resolver-only

# Label verification + retrieval + prompt-plumbing checks with a fake LLM
# (needs PostgreSQL with the ingested corpus and the local bge-m3 model)
python -m app.eval.language_eval --llm fake

# Answer-language compliance on the real Colab LLM
LLM_PROVIDER=openai_compatible LLM_BASE_URL=<colab-ngrok-url>/v1 LLM_API_KEY=<key> \
DEFAULT_LLM_MODEL=qwen2.5:7b-instruct python -m app.eval.language_eval --llm real

# Retry only the 15 turns the endpoint failed
python -m app.eval.language_eval --llm real \
  --ids ea07,mx02,mx06,mx07,mx10,az02,az08,az09,ex01,ex02,ex03,ex04,ex05,ex06,ex07
```

Every run is appended to `backend/data/language_eval_results.json` with its commit, machine, corpus, settings, prompt versions and question ids.

### Run log

| Run | Commit | LLM | Questions | Result |
|---|---|---|---|---|
| `250a7a9385ac` | `8c23e66` | fake | all 78 | labels verified, retrieval measured, prompts name the expected language 78/78 |
| `1121d2713eb9` | `8c23e66` | Colab qwen2.5:7b-instruct | all 78 | 63 generated, 60 compliant, 15 endpoint errors |
| `19dbd5a3bac2` | `a9e8375` | Colab qwen2.5:7b-instruct | the 15 failed ids | endpoint unreachable at probe; not verified |
