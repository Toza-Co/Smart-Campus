# Knowledge Ingestion

Splits already-parsed source documents (bylaws, handbooks, regulations) into
semantic chunks, embeds each chunk with **BAAI/bge-m3**, and upserts the chunks
and their vectors into the `campus_knowledge` table (PostgreSQL + pgvector).

## How to run

Run from `backend/` (or from the repo root with the `app` package importable).

```bash
# 1. Apply pending migrations and repeatable views (tracked in schema_migrations).
python -m app.db.migrate

# 2. Dry run (no database writes, no embedding model download).
python -m app.ingestion.run \
    --input data/extracted \
    --domain advising \
    --department CS \
    --academic-year 2024-2025 \
    --dry-run

# 3. Real run (embeds and upserts into campus_knowledge).
python -m app.ingestion.run \
    --input data/extracted \
    --domain advising \
    --department CS \
    --academic-year 2024-2025
```

Options:

| Flag | Description |
| --- | --- |
| `--input` (required) | Directory of parsed `.md` / `.txt` files (UTF-8). |
| `--domain` | `advising` or `internships` (required unless set in a sidecar). |
| `--department` | Optional department tag applied to every file. |
| `--academic-year` | Optional academic year, e.g. `2024-2025`. |
| `--dry-run` | Chunk + report only. Writes nothing, loads no embedding model. |
| `--no-prune` | Keep stale chunks when a document shrinks (disabled by default). |
| `--batch-size N` | Override `EMBED_BATCH_SIZE`. |

`source_file` is the path of each file relative to the input directory, and the
chunk id is stable and positional: `<source_file>#<chunk_index:04d>`.

## Input contract

- One directory of parsed text files (`.md` or `.txt`, UTF-8).
- Metadata defaults come from the CLI flags (`--domain`, `--department`,
  `--academic-year`).
- Any of those defaults can be overridden per-file by an optional sidecar named
  `<filename>.meta.json` placed next to the source file (e.g.
  `bylaws.md.meta.json`). The sidecar is a JSON object that may contain any of
  `domain`, `department`, `academic_year`.
- `domain` is required (from a flag or sidecar) and must be `advising` or
  `internships`.

## Metadata

Every chunk row carries: `domain`, `department`, `academic_year`,
`source_file`, `chunk_index`, `language` (`ar` / `en` / `mixed`), `token_count`,
and `content_hash` (SHA-256 of `content`). The stored `content` is the original
text, unmodified; normalization is applied only to the text that gets embedded.

## Notes

- The **first real run** downloads the bge-m3 model (~2 GB) from the Hugging
  Face Hub. Subsequent runs reuse the cached model.
- Embedding runs on **CPU** (the embedder is constructed with `device="cpu"`).
- Re-running the CLI on the same folder is idempotent: unchanged chunks are not
  re-embedded and the second run reports zero embeddings.

## Teams Q&A (separate source)

Past internship Q&A pairs from Teams are loaded with their own script, not with
`app.ingestion.run`: see [teams_qa_ingest.md](teams_qa_ingest.md).
