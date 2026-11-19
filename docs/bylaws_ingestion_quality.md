# 2025 Bylaws Ingestion Quality Report

| Field | Value |
| --- | --- |
| Corpus | `cs_new_bylaws_25` — 2025 School of IT and Computer Science bylaws |
| Source | 113-page PDF → `backend/data/extracted/cs_new_bylaws_25.md` |
| Split corpus | `backend/data/ingest/bylaws_2025/` (6 Markdown files + 6 metadata sidecars) |
| Target | `campus_knowledge`, `domain = 'advising'` |
| Result | **275 chunks, 98,655 tokens, 0 failures**; 83–594 tokens per chunk |
| Checks | 0 null embeddings, 0 missing page metadata, 0 bad page ranges; **985 tests pass**; retrieval smoke **29/29** |
| Status | **Pass**, with one pending source question (D1) |

## Table inventory

| Document | Table | Pages | Status |
| --- | --- | ---: | --- |
| `shared_front` | Grade scale | 12–14 | Intact |
| `shared_front` | Withdrawal / pass-fail / student status | 13–14 | Intact |
| `shared_front` | Transfer / semester conversion | 16 | Intact |
| `shared_front` | Course coding system | 18 | Intact |
| `shared_front` | Table of contents | 4 | Partial — dot leaders only |
| `shared_courses` | University general-requirement course descriptions | 65–73 | Intact |
| `cs` | Curriculum summary | 22–23 | Intact |
| `cs` | Requirement tables | 24–28 | Intact |
| `cs` | Suggested study plan | 33–34 | Intact |
| `cs` | Course-prerequisite chart | 29–32 | Ignored — image-only |
| `cs` | Course descriptions | 74–90 | Intact |
| `ai` | Curriculum summary | 37 | Intact |
| `ai` | Requirement tables | 38–40 | Intact |
| `ai` | Suggested study plan | 42–43 | Intact |
| `ai` | Course-prerequisite chart | 41 | Ignored — image-only |
| `ai` | Course descriptions | 91–98 | Intact |
| `bmd` | Curriculum summary + general education | 46 | Intact — D1 pending |
| `bmd` | Requirement tables | 46–50 | Intact |
| `bmd` | Suggested study plan | 52–54 | Intact |
| `bmd` | Course-prerequisite chart | 51 | Ignored — image-only |
| `bmd` | Course descriptions | 99–105 | Intact |
| `csec` | Curriculum summary | 57 | Intact |
| `csec` | Requirement tables | 58–61 | Intact |
| `csec` | Suggested study plan | 61–63 | Intact |
| `csec` | Course-prerequisite chart | 64 | Ignored — image-only |
| `csec` | Course descriptions | 106–113 | Intact |

**Totals:** 192 Markdown table blocks (53 structural + 139 course descriptions). The four prerequisite charts are image-only and intentionally ignored; prerequisites are read from the course-description tables.

## Known issues

- **D1 pending:** the BMD summary says 138 credits, requirement rows total 136. Needs a program-owner/source decision.
- **D2 accepted:** three duplicate-content groups across department files (department-scoped repeats).
- **P3 residual:** low-frequency Arabic word-spacing artifacts remain; no automated rewrite.
- **C5 partial:** a small number of chunks end on a page marker; content is complete.
- **Arabic `CSC 381`:** retrieval passes at rank 3 (lexical match); the structured prerequisite lookup is the exact answer.
