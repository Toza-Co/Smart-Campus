# Teams Q&A as a retrieval source (Task 2.16, #178)

Reviewed past internship questions and answers from the Teams channel (the
export of task 2.15) are stored in `campus_knowledge` as their own source,
`source_type = 'teams_qa'`. An internships question in the chat can then use a
past answer and cite it as **"Past internship Q&A (Teams)"**. Past answers are
reference text, not official rules.

## Keep the export out of Git

The export contains names-redacted but still sensitive student questions.

- Keep it **outside the repository**. `backend/data/raw/` also works: Git
  (`.gitignore`) and the Docker build (`backend/.dockerignore`) both ignore it.
- Never commit it, copy it into the image, or paste it into an issue or log.
- The script prints and logs **counts and record ids only**, never question or
  answer text. Error messages name a line number or a chunk id, never the text.

## Run

From `backend/` (locally or inside the backend container). The bge-m3 model
must already be cached; set `HF_HUB_OFFLINE=1` so nothing is downloaded. No LLM
is used.

```bash
# 1. Count what would be indexed and skipped (no model, no database).
python scripts/teams_qa_ingest.py --input /secure/path/teams_qa.jsonl --dry-run

# 2. Load (applies pending migrations first, including 0010).
python scripts/teams_qa_ingest.py --input /secure/path/teams_qa.jsonl

# Delete every Teams Q&A row (no other row) and load again from scratch.
python scripts/teams_qa_ingest.py --input /secure/path/teams_qa.jsonl --replace

# Also index records whose reply thread was truncated (off by default).
python scripts/teams_qa_ingest.py --input /secure/path/teams_qa.jsonl --include-truncated
```

With Docker Compose the `backend/` folder is mounted at `/app`, so a file in
`backend/data/raw/` is at `/app/data/raw/...` inside the container:

```bash
docker compose exec backend python scripts/teams_qa_ingest.py \
    --input data/raw/teams_qa_anonymized.jsonl
```

Loading 199 pairs took about 70 s on a laptop CPU. A second run with the same
file embeds nothing.

## What is indexed

A record is indexed only when **all** of these hold (checked in code, in this
order; a skipped record is counted under the first rule it fails):

| Rule | Skip reason in the summary |
|---|---|
| `split == "index"` | `split=test`, `split=behaviour`, `split!=index` |
| `kind == "question"` | `kind!=question` |
| `reviewed` is `true` | `reviewed=false` |
| `has_answer` is `true` | `has_answer=false` |
| `replies_truncated` is not `true` (unless `--include-truncated`) | `replies_truncated=true` |
| id, question and answer present and well-formed | `invalid_record` |

`split=test` and `split=behaviour` records never reach the database. If an
earlier export stored an id that the new file marks ineligible, the run deletes
that row. Ids that are no longer in the file at all are kept and reported as
"stored, not in file"; use `--replace` to drop them.

`answer_roles` is not used and may be absent.

## How a pair is stored

| Column | Value |
|---|---|
| `chunk_id` | `teams_qa#<id>` (the record id; re-runs update the same row) |
| `source_type` | `teams_qa` |
| `source_file` | `teams_internship_qa` |
| `domain` | `internships` |
| `department`, `academic_year`, `page_start`, `page_end` | `NULL` |
| `source_month` | `YYYY-MM` from the record (month only) |
| `language` | `ar`, `en` or `mixed` from `lang`, else `NULL` |
| `content` | `Question: <question>\n\nAnswer: <answer>` |
| `embedding` | bge-m3 embedding of the **question only** |

Only the question is embedded because a student's question is matched against
past questions. The question is used **only** for that match: the citation
snippet and the LLM context contain the answer only.

## Retrieval

- Document search is unchanged: it now reads only `source_type = 'document'`
  rows, so the Q&A rows never displace a document chunk.
- On **internships** turns only, up to `TEAMS_QA_TOP_K` (2) pairs whose stored
  question has cosine similarity ≥ `TEAMS_QA_MIN_SCORE` (0.6) are added
  **after** the document chunks. They are not re-ranked against documents.
- Advising and general turns never see this source.
- Citation (same shape as a document): `source_file = "Past internship Q&A
  (Teams)"`, `section = "Past internship Q&A, 2025-09"`, `page_numbers = null`,
  `snippet` = start of the answer.
- In the internships prompt a pair appears as a context block with
  `type=past_qa` and the answer text. When such a block is present, the prompt
  adds one rule: past answers are not official rules, prefer the guidelines,
  and say when an answer comes from a past Q&A. Without a pair the prompt is
  unchanged.

### Switching it off

`TEAMS_QA_RETRIEVAL` in `.env`, then restart the backend (no rebuild):

| Value | Behaviour |
|---|---|
| `auto` (default) | On when any `teams_qa` row exists (re-checked every `TEAMS_QA_AVAILABILITY_TTL_SECONDS`, 300 s) |
| `on` | Always searched |
| `off` | Never searched; document results are identical |

Turn it `off` when running the frozen language and re-ranker evaluations, or
set a new baseline: internships questions can now receive extra context.

### Score floor

`TEAMS_QA_MIN_SCORE = 0.6` was checked once against the real export (199 pairs)
with the repo's own evaluation questions (`tests/data/reranker_eval_queries.json`,
not Teams data). Best past-question similarity: internships questions
0.64–0.75 (all 7 above 0.6), out-of-scope questions 0.34–0.57 (none above).
Whether each retrieved pair actually answers the question was not judged; that
belongs to the evaluation sets of task 3.11.
