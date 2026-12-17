# Retrieval tuning: HNSW ef_search and hybrid-search decision

Generated: 2026-12-16T22:30:29+00:00

## Environment and corpus

| Parameter | Value |
| :--- | :--- |
| Host platform | `Linux-7.3.8-1-cachyos-x86_64-with-glibc2.41` |
| Python | `3.11.18` |
| pgvector | `1.0.0` |
| Corpus chunks | 279 |
| Corpus fingerprint (md5) | `d629d1f784d424d5c0c9ff7b3613b551` |
| Fingerprint after evaluation | `d629d1f784d424d5c0c9ff7b3613b551` |
| Embedding backend | `local` / `--backend local` |
| Embedding model | `BAAI/bge-m3` |
| HNSW index | `CREATE INDEX campus_knowledge_embedding_hnsw_idx ON public.campus_knowledge USING hnsw (embedding vector_cosine_ops) WITH (m='16', ef_construction='64')` |
| top_k | 10 |
| runs per query | 10 |
| RRF k | 60 |
| Fusion candidates | 50 |

Corpus sources:

| source_file | domain | department | academic_year | chunks |
| :--- | :--- | :--- | :--- | ---: |
| bylaws_2025_ai.md | advising | AI | 2025-2026 | 47 |
| bylaws_2025_bmd.md | advising | BMD | 2025-2026 | 49 |
| bylaws_2025_csec.md | advising | CSEC | 2025-2026 | 50 |
| bylaws_2025_cs.md | advising | CS | 2025-2026 | 78 |
| bylaws_2025_shared_courses.md | advising | ITCS | 2025-2026 | 25 |
| bylaws_2025_shared_front.md | advising | ITCS | 2025-2026 | 26 |
| internships_guidelines_v10.md | internships | ITCS | 2024-2025 | 4 |

## Method

- Track A compares HNSW top-10 ids with an exact top-10 obtained by forcing a sequential scan (`enable_indexscan`, `enable_bitmapscan`, `enable_indexonlyscan` off). Recall is `|hnsw_10 ∩ exact_10| / max(1, min(10, |exact_10|))`.
- HNSW runs force `enable_seqscan = off` as well as the bitmap and index alternatives off, set `hnsw.ef_search`, and (pgvector >= 0.8) use `hnsw.iterative_scan = relaxed_order` to mirror production. Exact ground truth runs on a separate connection.
- All timed and spike measurements use connections with `statement_cache_size=0`, so each call is re-planned under the current `SET LOCAL` settings instead of reusing a cached seq-scan plan. The HNSW plan is asserted with `EXPLAIN (ANALYZE, FORMAT JSON)` plus an `ef_search=1` sensitivity probe.
- `p95 total ms` adds the one-off per-query embedding latency to each measured `db_ms` sample; embedding dominates total latency.
- Track B uses two labelled sets: the 16 objective exact-term queries in `backend/data/retrieval_exact_terms.json`, and the 27 smoke queries. A smoke chunk is relevant when it contains any expected term (the only label available on `SmokeCase`); cases with missing terms are dropped.
- Hybrid modes fetch candidate lists (`--candidates`) from each arm and fuse with `score(d) = Σ 1/(k + rank)`, tie-breaking by `chunk_id`. Latency includes both SQL calls and fusion time.
- Track B quality metrics are averaged over all runs and queries, matching the latency sample set; `per_query` details come from run 0.
- The keyword DDL (generated `content_tsv`, FTS GIN, trigram GIN) is created inside one transaction and rolled back; this report is the spike, not an applied migration.

### Track A - HNSW recall@10 vs ef_search (same corpus snapshot)

| ef_search | recall@10 | p95 DB ms | p50 DB ms | mean DB ms | p95 total ms | queries < top-k |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 0.9906 | 52.37 | 48.91 | 49.42 | 121.80 | 12 |
| 20 | 0.9969 | 53.23 | 48.45 | 49.34 | 121.33 | 12 |
| 40 | 1.0000 | 50.65 | 47.90 | 48.34 | 119.43 | 12 |
| 60 | 1.0000 | 53.24 | 48.33 | 49.17 | 122.12 | 12 |
| 100 | 1.0000 | 52.42 | 48.90 | 49.63 | 121.08 | 12 |
| 150 | 1.0000 | 51.58 | 48.28 | 48.79 | 119.97 | 12 |
| 200 | 1.0000 | 51.30 | 48.27 | 48.87 | 121.00 | 12 |
| 400 | 1.0000 | 51.03 | 48.26 | 48.75 | 119.74 | 12 |

`queries < top-k` counts queries that returned fewer than 10 rows for at least one run (12 in this corpus). Domains with fewer chunks than top-k explain that count as a corpus-size property, not an ef truncation: `internships` has 4 chunks and the benchmark includes 12 queries for it.

Track A DB p95 at ef=10 (52.37 ms) and Track B `vector` p95 (51.44 ms) are consistent: both execute the HNSW index on the same uncached statement path.

### Track B - exact-term set (top_k=10)

| mode | hit@10 | recall@10 | MRR@10 | p95 ms | p50 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| `vector` | 1.0000 | 0.7895 | 0.8579 | 51.44 | 48.58 |
| `fts` | 0.8750 | 0.8750 | 0.8750 | 0.92 | 0.54 |
| `trgm` | 1.0000 | 1.0000 | 0.9375 | 6.18 | 3.19 |
| `hybrid_fts` | 1.0000 | 0.9645 | 1.0000 | 52.18 | 49.02 |
| `hybrid_trgm` | 1.0000 | 0.9922 | 0.9375 | 55.73 | 52.00 |
| `hybrid_both` | 1.0000 | 1.0000 | 0.9688 | 56.31 | 52.49 |

### Track B - smoke set (top_k=10)

| mode | hit@10 | recall@10 | MRR@10 | p95 ms | p50 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| `vector` | 1.0000 | 0.8173 | 0.9074 | 51.94 | 48.48 |
| `fts` | 0.2593 | 0.2191 | 0.2593 | 0.65 | 0.40 |
| `trgm` | 1.0000 | 1.0000 | 1.0000 | 10.09 | 2.70 |
| `hybrid_fts` | 1.0000 | 0.8173 | 0.9074 | 51.35 | 48.87 |
| `hybrid_trgm` | 1.0000 | 0.9753 | 1.0000 | 59.04 | 51.27 |
| `hybrid_both` | 1.0000 | 0.9753 | 1.0000 | 59.58 | 51.71 |

### Keyword-spike findings

- FTS-only hit@10: exact-term 0.8750, smoke 0.2593. Phrase search helps identifier queries but is too brittle for paraphrased free-text questions.
- Trigram-only hit@10: exact-term 1.0000, smoke 1.0000; p95 6.18 ms / 10.09 ms (vector p95 51.44 ms). Substring matching is strong and fast on this small corpus, but it is a keyword-only arm that cannot answer free-text paraphrases without literal terms and would require the pg_trgm schema extension.
- Best fusion arm: `hybrid_both` reaches exact-term hit@10=1.0000, recall@10=1.0000, MRR@10=0.9688, p95=56.31 ms (vector p95 51.44 ms). RRF improves exact-term recall over pure vector, but the vector baseline already meets the adoption thresholds, so the extra latency and schema/code complexity buy no required hit@10 gain.
- The generated `content_tsv` column and GIN indexes were created only inside the rolled-back spike transaction; they are not applied to the schema.

## Decision

- **Retrieval mode:** `PURE VECTOR`
- **Chosen `hnsw.ef_search`:** `10`
- **Recall@10 at chosen ef:** 0.9906
- **p95 DB latency at chosen ef:** 52.37 ms

Smallest ef with recall@10 >= 0.95, but no measured ef stayed within the 20 ms p95 DB budget; kept the smallest qualifying ef and recorded the overrun as a caveat. Exact-term vector hit@10=1.0000 and MRR@10=0.8579 clear the vector thresholds (hit >= 0.95, MRR >= 0.8), so pure vector retrieval is chosen. The best hybrid alternative (hybrid_both) reached hit@10=1.0000, MRR@10=0.9688, and p95=56.31 ms (smoke hit@10=1.0000); it is rejected because pure vector already clears both thresholds and the extra keyword latency and schema complexity buy no required hit@10 gain.

### Thresholds

- `recall_target` = 0.95
- `db_p95_budget_ms` = 20.0
- `vector_hit_target` = 0.95
- `vector_mrr_target` = 0.8
- `hybrid_hit_floor` = 0.95
- `hybrid_hit_gain` = 0.1
- `smoke_hit_loss_allowed` = 0.05
- `hybrid_latency_allowance_ms` = 15.0

Because the decision is pure vector, no `0009_campus_knowledge_keyword_index.sql` migration is added; the keyword DDL above remains a documented, rolled-back spike.

## Reproduction

The backend container mounts only `backend/` at `/app`, so write reports to `/tmp` inside the container and copy them into the repository:

```bash
# 1. Inventory
docker compose exec backend python scripts/hnsw_tuning.py --inventory-only

# 2. ANN sweep
docker compose exec backend python scripts/hnsw_tuning.py \
    --mode ann --backend local --runs 10 \
    --ef-values 10,20,40,60,100,150,200,400 \
    --json-output /tmp/hnsw_sweep.json

# 3. Keyword spike + hybrid comparison (DDL rolled back)
docker compose exec backend python scripts/hnsw_tuning.py \
    --mode hybrid --backend local --runs 10 \
    --json-output /tmp/hybrid_eval.json

# 4. Full report (Track A + Track B in one invocation)
docker compose exec backend python scripts/hnsw_tuning.py \
    --mode all --backend local --runs 10 \
    --json-output /tmp/hnsw_tuning.json \
    --output /tmp/retrieval_tuning.md
docker compose cp backend:/tmp/retrieval_tuning.md docs/retrieval_tuning.md
```

## Caveats

- The dev corpus is small (hundreds of chunks), so HNSW recall can saturate and latency differences may be below measurement noise.
- Measurements come from one machine, one corpus fingerprint, and CPU embedding; they are not production capacity planning.
- All benchmark queries use a domain filter, and production sets `hnsw.iterative_scan = relaxed_order`; the sweep mirrors both.
- On this 279-chunk dev corpus the unforced production planner chooses a sequential scan or the domain B-tree for the retrieval query, so `hnsw.ef_search` is effectively inert in production until the corpus grows. The Track A/B numbers force the HNSW index to measure its ANN behaviour.
- The `fake` backend, if used, makes Track A a valid ANN property check but does not support a hybrid relevance decision.
- The chosen `ef_search=10` has a p95 DB latency of 52.37 ms, above the 20 ms budget; no measured ef stayed within the budget on this machine.
