# Task 2.16: Ingest reviewed Teams Q&A as a separate retrieval source (#178)

You are working on Smart Campus (FastAPI backend, PostgreSQL 16 + pgvector, bge-m3 embeddings on CPU, no LangChain). Read `CLAUDE.md` / `docs/` first if they exist.

## Branching (follow exactly)

Hierarchy for this task is `test` -> task branch (no track branch in between).

1. `git fetch origin`
2. Create the task branch directly from `test`: `git checkout -b feature/teams-qa-ingest origin/test`
3. Open a PR from `feature/teams-qa-ingest` into **`test`** with `Refs #178` in the body. Never target `main`.
4. **Never merge** the PR, never push directly to `test` or `main`, and never force-push.

## Goal

Load the reviewed internship Q&A pairs (output of task 2.15) into the database as their own retrieval source, so the chat service can retrieve a past answer to an internship question and cite it. Embedding runs in the backend with bge-m3. Do not touch the Colab LLM server.

## Input

A JSONL file prepared in 2.15, passed by path. One record per line:

```
{id, kind, question, answer, answer_roles, reply_count, replies_claimed, replies_truncated, lang, month, has_answer, reviewed, split}
```

Rules for what may be indexed (enforce in code, not only by convention):
- `kind == "question"`, `has_answer == true`, `reviewed == true`, `split == "index"`.
- Everything else is skipped and counted by reason: `split=test`, `split=behaviour`, `reviewed=false`, `has_answer=false`, `kind != question`, `replies_truncated=true` (skip by default; add `--include-truncated` flag, off by default).
- Records with `split = test` or `behaviour` must **never** reach the database. Add a test for this.

The real file contains names-redacted but still sensitive student questions. **Never commit it**, never copy it into the repo tree, the Docker image or logs. Do not print question or answer text in logs; log ids and counts only.

## Phase A: inspect, then STOP and report

Do not write code yet. Report:
1. How documents are ingested today (script or service, chunking, table names, columns, embedding call, HNSW index).
2. How retrieval picks sources and builds citations. Where a source label could live (column, enum, separate table).
3. How the migration system works (`backend/scripts/...`, repeatable vs versioned) and what you would add.
4. Your proposed design for: the source label, one chunk per Q&A pair (question + answer together, or question embedded and answer stored), how the intent router and retrieval filter should treat this source, and the CLI name.
5. Any conflict with existing tasks (3.9 language rules, 3.10, 7.8, 7.15).

Wait for my approval before Phase B.

## Phase B: implement (after approval)

- A migration adding the source label so this source can be filtered or excluded in retrieval. Existing rows keep behaving exactly as before.
- Script `backend/scripts/teams_qa_ingest.py`:
  - args: `--input PATH`, `--dry-run`, `--include-truncated`, `--replace` (delete only this source's rows before loading).
  - Idempotent: running twice gives the same rows (key on the record `id`).
  - Prints a summary: read, indexed, skipped per reason.
  - Batches the embedding calls; no network calls other than the local embedding model.
- Retrieval: this source is searchable together with the existing ones, returns the same citation shape, and the citation says it comes from a past internship Q&A (no names, no dates finer than month).
- Config flag to switch the source off without a redeploy, default on only when rows exist.
- Answers are treated as reference text, not as the official rule. Do not change prompts beyond what Phase A approves.

## Phase C: tests

Use **synthetic** records only (invent 10 to 20 fake Q&A pairs; no real data in the repo). Required cases:
1. Only `index` + reviewed + answered + not truncated records are inserted.
2. `test` and `behaviour` records are never inserted.
3. `reviewed=false` and `has_answer=false` are skipped and counted.
4. Idempotent re-run (no duplicates).
5. `--replace` removes only this source's rows.
6. `--dry-run` writes nothing.
7. Retrieval returns a seeded pair for a close question, with the correct source label in the citation.
8. Switching the source off removes it from retrieval and leaves the other sources unchanged.
9. Arabic and English records both embed and retrieve.
10. Logs and exceptions never contain question or answer text.

Run the full existing test suite and report results. Anything you could not run, say "not verified", never invent results. If a test fails, report it; do not change expected values to make it pass.

## Done means

- PR from `feature/teams-qa-ingest` into `test`, `Refs #178`, no merge.
- Short README note in `docs/` on how to run the script, with the file kept outside Git.
- A final report: files changed, migration name, test results, anything not verified, and open questions.

## Do not

- Commit the Q&A export, `.env`, model files or caches.
- Index the held-out or unanswered questions.
- Add the Teams bot (that is 7.16) or the evaluation sets (that is 3.11).
- Send student records or this data to the LLM or to logs.
