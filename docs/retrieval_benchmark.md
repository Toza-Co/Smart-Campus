# Retrieval Service Benchmark & Corpus Report (Task 3.7)

> **Task 2.10 follow-up:** the `ef_search` sweep, keyword-index spike, and
> pure-vector-vs-hybrid decision are in
> [`retrieval_tuning.md`](retrieval_tuning.md). That report uses the current
> 279-chunk corpus and supersedes the corpus snapshot below.

## 1. Environment Specification

| Parameter | Value |
| :--- | :--- |
| **CPU Model** | Intel(R) Core(TM) Ultra 9 285H (16 physical cores / 16 logical processors) |
| **System RAM** | 31.37 GB |
| **Database Image** | `pgvector/pgvector:pg16` (PostgreSQL 16) |
| **pgvector Extension Version** | `0.8.7` (`hnsw.iterative_scan = relaxed_order` enabled) |
| **HNSW Index Definition** | `USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)` |
| **Runtime `hnsw.ef_search`** | `10` (`RETRIEVAL_EF_SEARCH=10`; see [`retrieval_tuning.md`](retrieval_tuning.md)) |
| **Embedding Dimensionality** | `1024` (`BAAI/bge-m3`) |

---

## 2. Ingested Corpus Summary

Tokenized with the real `BAAI/bge-m3` tokenizer (`BgeM3Tokenizer`, `CHUNK_TOKENS=500`, `CHUNK_OVERLAP_TOKENS=50`) over `backend/data/extracted/`:

| Source File | Domain | Department | Academic Year | Total Chunks | `ar` Chunks | `en` Chunks | `mixed` Chunks | Total Tokens |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| `CS Old Bylaws.md` | `advising` | `CS` | `2024-2025` | 86 | 31 | 53 | 2 | 39,427 |
| `Guidelines for Internships V10.md` | `internships` | `CS` | `2024-2025` | 9 | 0 | 9 | 0 | 3,830 |
| **Total** | — | — | — | **95** | **31** | **62** | **2** | **43,257** |

---

## 3. Benchmark Methodology

- **Script**: `python backend/scripts/retrieval_smoke.py --benchmark`
- **Query Mix**: 32 bilingual queries (16 Arabic, 16 English) spanning `advising` and `internships` domains (`top_k=5`).
- **Protocol**:
  1. **Cold 1st query**: Measured on a freshly constructed `RetrievalService` + `QueryEmbedder` (includes one-time `pgvector` extension version detection on the DB side and model initialization on the embedder side).
  2. **Warm-up**: 5 queries executed and discarded.
  3. **Steady-state**: 100 timed queries cycling through the 32-query bilingual benchmark suite.

---

## 4. Latency Results

| Backend | Mode | Stage | p50 (ms) | p95 (ms) | Mean (ms) | Cold 1st Query (ms) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| **`fake` (`FakeQueryEmbedder`)** | Containerized (`smartcampus-backend` -> `smartcampus-postgres`) | **Embed** | `0.09` | `0.10` | `0.09` | `0.14` |
| **`fake` (`FakeQueryEmbedder`)** | Containerized (`smartcampus-backend` -> `smartcampus-postgres`) | **DB (pgvector HNSW)** | `0.70` | `1.04` | `0.72` | `4.54` |
| **`fake` (`FakeQueryEmbedder`)** | Containerized (`smartcampus-backend` -> `smartcampus-postgres`) | **Total** | **`0.82`** | **`1.16`** | **`0.83`** | **`4.74`** |
| **`local` (`LocalQueryEmbedder` / `BAAI/bge-m3` CPU)** | Local CPU | **Embed / DB / Total** | *Not measured (weights unavailable locally)* | *Not measured* | *Not measured* | *Not measured* |

### Note on Local `BAAI/bge-m3` Model Weights (`pytorch_model.bin`)

In this environment, the `BAAI/bge-m3` tokenizer files (`tokenizer.json`, `sentencepiece.bpe.model`, ~22 MB) downloaded and ran normally, but the 2.27 GB dense model weights (`pytorch_model.bin`) were not pre-cached in the local HuggingFace cache (`smartcampus_hf_cache`) and unauthenticated HuggingFace CDN throughput on this connection was ~300 KB/s (~2 hours for 2.27 GB). Per task instructions (*"tell me if the model is unavailable ... If something cannot be measured or verified in your environment, say so instead of estimating"*), no estimated numbers are reported for `LocalQueryEmbedder`.

Once `BAAI/bge-m3` is cached in `smartcampus_hf_cache` (or with `HF_TOKEN` configured), re-ingest and run the full benchmark with:

```bash
docker compose run --rm backend python -m app.ingestion.run --input data/extracted --domain advising --department CS --academic-year 2024-2025
docker compose run --rm backend python scripts/retrieval_smoke.py --benchmark --backend both
```
