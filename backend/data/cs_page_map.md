# Page map — `cs_new_bylaws_25.md`

Source PDF: `backend/data/raw/cs_new_bylaws_25.pdf` (113 pages)
Extracted markdown: `backend/data/extracted/cs_new_bylaws_25.md`
Catalog year: **2025-2026** (bylaws edition 2025)

Only the four degree programs below have requirement tables in this document.
Course-description blocks start on page 65 and are not part of any program's
requirement-table range.

## Summary

| # | Program | Requirement tables (first–last page) | `--shared-pages` | Track titles | Catalog year |
| --- | --- | --- | --- | --- | --- |
| 1 | Computer Science (CS) | **24–28** | **24-25,28** | Data Engineering and Analytics; Media Informatics; Software Engineering; Quantum Computing | 2025-2026 |
| 2 | Artificial Intelligence (AI) | **38–40** | n/a — single track; all tables shared (38–40) | none | 2025-2026 |
| 3 | Biomedical Informatics (BMD) | **46–50** | n/a — single track; all tables shared (46–50) | none | 2025-2026 |
| 4 | Cybersecurity (CSEC) | **58–61** | n/a — single track; all tables shared (58–61) | none (has elective pools, not tracks) | 2025-2026 |

## Per-program detail

### 1. Computer Science (CS)

- **Requirement tables:** pages **24–28**
  - 24–25: university/general requirements, humanities and social sciences,
    basic sciences and mathematics, basic computing sciences
  - 26: applied computing sciences compulsory (shared) + Data Engineering and
    Analytics track + Media Informatics track
  - 27: Software Engineering track + Quantum Computing track
  - 28: industrial/research training and graduation project
- **`--shared-pages 24-25,28`**
  - 24–25 are shared by every track.
  - 28 (training + graduation project) is shared by every track.
  - Page 26 is **not** listed even though it contains the shared 27-credit
    compulsory table: it also contains two track-specific tables. The loader
    already treats tables before the first track title as shared, so the
    compulsory table on page 26 is copied into all tracks without marking the
    whole page shared.
- **Track titles (loader slugs):**
  - Data Engineering and Analytics Track (`data_engineering`)
  - Media Informatics Track (`media_informatics`)
  - Software Engineering Track (`software_engineering`)
  - Quantum Computing Track (`quantum_computing`)
- **Catalog year:** 2025-2026

### 2. Artificial Intelligence (AI)

- **Requirement tables:** pages **38–40**
  - 38: university/general requirements, humanities and social sciences,
    basic sciences and mathematics
  - 39: basic computing sciences, applied AI and computing sciences
    (compulsory + elective)
  - 40: elective continuation, industrial/research training and graduation
    project
- **`--shared-pages`:** not needed — the program has a single track, so every
  requirement table is shared (38–40).
- **Track titles:** none
- **Catalog year:** 2025-2026

### 3. Biomedical Informatics (BMD)

- **Requirement tables:** pages **46–50**
  - 46: university/general education requirements (English, humanities) begin
  - 47: humanities/social sciences, basic sciences and mathematics, basic
    computing sciences
  - 48: basic computing sciences continuation, biomedical informatics
    specialization (compulsory)
  - 49: specialization continuation (electives)
  - 50: industrial/research training and graduation project
- **`--shared-pages`:** not needed — the program has a single track, so every
  requirement table is shared (46–50).
- **Track titles:** none
- **Catalog year:** 2025-2026

### 4. Cybersecurity (CSEC)

- **Requirement tables:** pages **58–61**
  - 58: university/general requirements, humanities and social sciences,
    basic sciences and mathematics
  - 59: basic computing sciences, cybersecurity specialization (compulsory)
  - 60: compulsory continuation, elective pools
  - 61: elective pool continuation, industrial/research training and
    graduation project
- **`--shared-pages`:** not needed — the program has a single track, so every
  requirement table is shared (58–61).
- **Track titles:** none. The document lists elective **pools**
  (Pool 1 – General Pool, Pool 2 – Specialization Pool), which are requirement
  pools, not tracks.
- **Catalog year:** 2025-2026

## Plan inventory

The loader creates one plan per `(program, track, catalog_year)`. This document
produces **7 plans** for catalog year **2025-2026**:

| # | Program | Track slug | Track / plan title | Credits | Source pages |
| --- | --- | --- | --- | ---: | --- |
| 1 | CS | `data_engineering` | Data Engineering and Analytics Track | 138 | 24–28 |
| 2 | CS | `media_informatics` | Media Informatics Track | 138 | 24–28 |
| 3 | CS | `software_engineering` | Software Engineering Track | 138 | 24–28 |
| 4 | CS | `quantum_computing` | Quantum Computing Track | 138 | 24–28 |
| 5 | AI | `general` | Single plan (no tracks) | 138 | 38–40 |
| 6 | BMD | `general` | Single plan (no tracks) | 136 | 46–50 |
| 7 | CSEC | `general` | Single plan (elective pools, no tracks) | 138 | 58–61 |

### CS shared requirements (all four tracks, 123 credits)

| Requirement | Rule | Credits |
| --- | --- | ---: |
| English | all_of | 6 |
| Humanities | choose_credits | 6 |
| Social Sciences | choose_credits | 6 |
| Social Science | all_of | 3 |
| Physics | all_of | 4 |
| Mathematics | all_of | 18 |
| Electrical and Computer Engineering | all_of | 3 |
| Basic Computing Sciences | all_of | 38 |
| Applied Computing Sciences compulsory | all_of | 27 |
| Industrial/Research Training and Graduation Project | all_of | 12 |
| **Shared total** | | **123** |

Each CS track adds 6 compulsory + 9 elective credits:

- **Data Engineering and Analytics Track**
  - Compulsory 6: `CSC 327`, `AIS 331`
  - Elective 9: `CSC 322`, `CSC 361`, `CSC 425`, `CSC 434`, `AIS 303`, `AIS 403`
- **Media Informatics Track**
  - Compulsory 6: `CSC 352`, `CSC 453`
  - Elective 9: `CSC 361`, `CSC 381`, `CSC 414`, `CSC 454`, `CSC 455`, `CSC 456`, `CSC 457`, `AIS 303`
- **Software Engineering Track**
  - Compulsory 6: `CSC 422`, `CSC 423`
  - Elective 9: `CSC 322`, `CSC 361`, `CSC 424`, `CSC 426`, `CSC 427`, `CSEC 422`
- **Quantum Computing Track**
  - Compulsory 6: `CSC 361`, `CSC 461`
  - Elective 9: `CSC 462`, `CSC 463`, `CSC 464`, `CSC 465`, `CSC 466`, `CSEC 451`, `AIS 407`

### AI plan (`general`, 138 credits)

| Requirement | Rule | Credits |
| --- | --- | ---: |
| English | all_of | 6 |
| Humanities | choose_credits | 6 |
| Social Sciences | choose_credits | 6 |
| Social Science | all_of | 3 |
| Physics | all_of | 4 |
| Mathematics | all_of | 18 |
| Electrical and Computer Engineering | all_of | 3 |
| Basic Computing Sciences | all_of | 38 |
| AI compulsory | all_of | 30 |
| AI elective | choose_credits | 12 |
| Industrial/Research Training and Graduation Project | all_of | 12 |
| **Total** | | **138** |

- **AI compulsory 30:** `AIS 301`, `AIS 303`, `AIS 323`, `AIS 401`, `AIS 402`,
  `AIS 460`, `CSC 331`, `CSC 333`, `CSC 351`, `CSC 471`
- **AI elective 12:** `AIS 331`, `AIS 332`, `AIS 333`, `AIS 352`, `AIS 403`,
  `AIS 404`, `AIS 405`, `AIS 406`, `AIS 407`, `CSC 361`, `CSC 423`,
  `CSC 434`, `CSC 442`, `CSC 472`, `CSC 474`, `CSEC 211`

### BMD plan (`general`, 136 credits)

| Requirement | Rule | Credits |
| --- | --- | ---: |
| English | all_of | 6 |
| Humanities | choose_credits | 6 |
| Social Sciences | choose_credits | 4 |
| Social Science | all_of | 3 |
| Basic Sciences and Mathematics | all_of | 25 |
| Basic Computing Sciences | all_of | 38 |
| BMD compulsory | all_of | 30 |
| BMD elective | choose_credits | 12 |
| Industrial/Research Training and Graduation Project | all_of | 12 |
| **Total** | | **136** |

- **BMD compulsory 30:** `BMD 102`, `BMD 203`, `BMD 213`, `BMD 321`, `BMD 323`,
  `BMD 431`, `CSC 331`, `CSC 351`, `CSC 381`, `AIS 305`
- **BMD elective 12:** `BMD 312`, `BMD 313`, `BMD 414`, `BMD 415`, `BMD 416`,
  `BMD 417`, `BMD 418`, `BMD 424`, `BMD 426`, `BMD 432`, `BMD 433`,
  `CSC 333`, `CSC 361`

The BMD curriculum-contents summary says 138 credits, but the requirement rows
add up to 136. The difference is the Humanities/Social Sciences group: the
summary says 15, while the loaded rows are 6 + 4 + 3 = 13. This is a
source-level inconsistency, not a loader loss.

### CSEC plan (`general`, 138 credits)

| Requirement | Rule | Credits |
| --- | --- | ---: |
| English | all_of | 6 |
| Humanities | choose_credits | 6 |
| Social Sciences | choose_credits | 6 |
| Social Science | all_of | 3 |
| Physics | all_of | 4 |
| Mathematics | all_of | 18 |
| Electrical and Computer Engineering | all_of | 3 |
| Basic Computing Sciences | all_of | 38 |
| Cybersecurity compulsory | all_of | 27 |
| Cybersecurity pools | choose_credits | 15 |
| Industrial/Research Training and Graduation Project | all_of | 12 |
| **Total** | | **138** |

- **CSEC compulsory 27:** `CSEC 211`, `CSEC 311`, `CSEC 312`, `CSEC 321`,
  `CSEC 341`, `CSEC 431`, `CSEC 432`, `CSEC 433`, `AIS 201`
- **Pool 1 — General Pool (6):** `AIS 301`, `AIS 331`, `CSC 306`, `CSC 361`,
  `CSC 442`
- **Pool 2 — Specialization Pool (9):** `CSEC 331`, `CSEC 413`, `CSEC 421`,
  `CSEC 422`, `CSEC 423`, `CSEC 441`, `CSEC 442`, `CSEC 443`, `CSEC 451`,
  `CSEC 461`, `CSEC 471`, `CSC 322`

## Pages deliberately outside the requirement ranges

| Pages | Content |
| --- | --- |
| 22–23 (CS), 37 (AI), 57 (CSEC) | Curriculum-contents summary tables (subject areas vs. credits), not course requirement tables |
| 46 (BMD) | Curriculum-contents summary table **and** the start of the general-education requirement table |
| 29 (CS), 41 (AI), 51 (BMD), 64 (CSEC) | Course-prerequisite charts |
| 30–32 | CS prerequisite chart pages with no extractable text |
| 33–34 (CS), 42–43 (AI), 52–54 (BMD) | Suggested study plans (skipped by the loader on purpose) |
| 61 (CSEC, after the requirement table)–63 | Suggested study plan (skipped by the loader on purpose) |
| 65–113 | Course-description blocks |

## Extraction note (resolved)

The first extraction of this file dropped two BMD tables because pdfplumber
also reported tiny 1-column header fragments inside them, and the overlap
filter kept the fragments instead of the real tables:

- **Page 46:** the general-education table (English courses, `HUMA 103`,
  `HUMA 111`).
- **Page 47:** the basic-sciences-and-mathematics table (`MATH 120`, `BMD 100`,
  `MATH 121`, `MATH 122`, `MATH 202`, `MATH 113`, `MATH 321`, `MATH 313`,
  `BMD 101`, `PHYS 101`).

This was fixed in `app/services/document_parser.py` by validating tables before
overlap resolution (`_valid_tables`). The markdown has been re-extracted and
both tables are now present; the BMD dry run no longer reports those courses as
missing/stubbed.

## PDF vs markdown audit

All 113 pages were compared against the extracted markdown (normalized
Latin/Arabic token multisets, valid-table cells, row counts, text bands, and
description-block order):

- 113/113 page markers present; no page silently dropped.
- No missing Latin or Arabic content on any page.
- No extra/duplicated content on any page.
- Every valid ruled-table cell appears in the markdown, and per-page table row
  counts match.
- Description blocks: 135 code-bearing blocks in the same order in both files,
  plus the `AIS 303` block whose code is missing from the PDF itself.
- Pages 30–32 contain only images and page numbers in the PDF, so their
  markdown sections are empty by design.
- Remaining differences are source-level inconsistencies between requirement
  tables and description blocks (for example `ECEN 111` and `BMD 100` titles),
  not extraction losses.

Two extraction artifacts found during this audit were fixed:

- Text between two tables on a plan-tree/description page is now preserved
  (page 67, `Humanities and Social Sciences`).
- Duplicate text from pdfplumber nested (merged) cells is now removed (for
  example `Prerequisite: | Prerequisite:` on 14 description pages).

## Loader continuation fixes (resolved)

The loader now handles four page-break shapes that previously split or lost
requirement rows:

- **Plain-text row at a page start** — `ECEN 111` sits above the first ruled
  table on page 39 (its table header is at the bottom of page 38). It is read
  as a course row and attached to the open
  `Electrical and Computer Engineering - 3 credit hours` requirement.
- **Header-only table fragment** — the AI elective table continues on page 40
  with header cells (`Credit`, `Lecture`, ...) before the course rows. It now
  continues the 12-credit `Intelligence` requirement instead of becoming a
  separate 48-credit `all_of` table.
- **Wrapped-cell fragment** — the CSEC compulsory table continues on page 60
  with `Operating Systems`, the tail of the previous page's `CSC 313 Operating
  Systems` prerequisite. It is dropped and the CSEC rows continue the 27-credit
  compulsory requirement.
- **Split code cells** — training-table codes extracted as `AIS | 291` or
  `CSEC 29 | 1` are rejoined before the row is read.
- **Curriculum-contents summaries** — subject-area/credit tables (for example
  the BMD summary on page 46) are skipped and counted as
  `summary_tables_skipped`; they are not requirement tables.

`--catalog-pages` reads extra pages for course rows only. CSEC uses
`--catalog-pages 24-26` so `CSC 331` (a prerequisite of `AIS 331`, taught in
the CS program) is loaded into the catalog without adding CS requirement tables
to the CSEC plan.

## Loader commands

The loader writes **one plan per track**. There is no `--track` flag: the
`--program` run reads every track table on the selected pages and creates a
plan for each slug found by `DEFAULT_TRACK_MAP`. In particular, **one CS run
creates all four CS track plans**.

Track slugs are:

| Program | Slugs produced by one loader run |
| --- | --- |
| CS | `data_engineering`, `media_informatics`, `software_engineering`, `quantum_computing` |
| AI | `general` (`--default-track`) |
| BMD | `general` (`--default-track`) |
| CSEC | `general` (`--default-track`) |

Add `--dry-run` to parse and validate only. Drop it to write to the database.
Use `--track-map REGEX=SLUG` to add a custom slug and `--default-track` to name
the single plan of a non-tracked program.

### Load each program

```bash
# CS — creates all four track plans in one run
docker compose exec backend python  -m app.ingestion.load_academic_plan \
  --input data/extracted/cs_new_bylaws_25.md --pages 24-28 \
  --program CS --program-name "Computer Science" --catalog-year 2025-2026 \
  --shared-pages 24-25,28 --dry-run

# AI — creates the single `general` plan
docker compose exec backend python  -m app.ingestion.load_academic_plan \
  --input data/extracted/cs_new_bylaws_25.md --pages 38-40 \
  --program AI --program-name "Artificial Intelligence" --catalog-year 2025-2026 \
  --default-track general --dry-run

# BMD — creates the single `general` plan
docker compose exec backend python  -m app.ingestion.load_academic_plan \
  --input data/extracted/cs_new_bylaws_25.md --pages 46-50 \
  --program BMD --program-name "Biomedical Informatics" --catalog-year 2025-2026 \
  --default-track general --dry-run

# CSEC — creates the single `general` plan
docker compose exec backend python  -m app.ingestion.load_academic_plan \
  --input data/extracted/cs_new_bylaws_25.md --pages 58-61 \
  --catalog-pages 24-26 \
  --program CSEC --program-name "Cybersecurity" --catalog-year 2025-2026 \
  --default-track general --dry-run
```

### Verify one plan at a time

`verify_academic` supports `--track` and `--check`, but **not**
`--catalog-pages`. For CSEC it therefore cannot resolve `CSC 331`; use the
loader dry run above to confirm that prerequisite.

```bash
# CS — Data Engineering and Analytics Track
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 24-28 --shared-pages 24-25,28 \
  --list --check --track data_engineering

# CS — Media Informatics Track
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 24-28 --shared-pages 24-25,28 \
  --list --check --track media_informatics

# CS — Software Engineering Track
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 24-28 --shared-pages 24-25,28 \
  --list --check --track software_engineering

# CS — Quantum Computing Track
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 24-28 --shared-pages 24-25,28 \
  --list --check --track quantum_computing

# AI — single `general` plan
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 38-40 \
  --list --check --track general

# BMD — single `general` plan
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 46-50 \
  --list --check --track general

# CSEC — single `general` plan
docker compose exec backend python  -m scripts.verify_academic \
  -i data/extracted/cs_new_bylaws_25.md \
  --pages 58-61 \
  --list --check --track general
```
