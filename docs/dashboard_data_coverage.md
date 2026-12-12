# Dashboard Data Coverage & Quality Report (Task 2.14)

> Aggregate report over the imported student records. **No student IDs** are included in this document.

## Summary

| Field | Value |
| --- | --- |
| Total students | **1,005** |
| Total enrollment rows | **70,353** |
| Catalog-mapped rows | **23,137 / 70,353** (32.89%) |
| Unmapped (stub) course codes | **179** |
| Unknown grade values (raw `.xlsx` audit) | **0** |
| Multi-credit `(course, sub_type)` pairs | **22** |
| Synthetic `seed_demo` filter | Excluded IDs `990000001`–`990000099` |
| Reproduce command | `python -m scripts.dashboard_coverage_report --xlsx data/raw/ActiveStudentsAllProg_Anonymized.xlsx --output ../docs/dashboard_data_coverage.md` |

## Coverage by Curriculum

| Curriculum | Students | Rows | Catalog Mapped | Primary Mapped | Unmapped Codes | Unknown Grades | Multi-Credit Courses | No Completed Term | Confirmed Study Plan |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- |
| `Computer Science` | 725 | 49,783 | 33.4% (16,630/49,783) | 37.2% | 146 | 0 | 17 | 0 | Yes (`CS` 2025-2026, 4 track(s)) |
| `Artificial Intelligence` | 187 | 13,498 | 32.0% (4,315/13,498) | 34.0% | 55 | 0 | 10 | 0 | Yes (`AI` 2025-2026, 1 track(s)) |
| `Biomedical Informatics` | 92 | 7,012 | 31.0% (2,172/7,012) | 32.9% | 63 | 0 | 11 | 0 | Yes (`BMD` 2025-2026, 1 track(s)) |
| `CS-BigData&DataScience` | 1 | 60 | 33.3% (20/60) | 30.4% | 35 | 0 | 0 | 0 | Yes (`CS` 2025-2026, 4 track(s)) |

_Notes: **Catalog Mapped** counts rows whose course exists in the loaded bylaws catalog (`courses.is_stub = FALSE`). **Primary Mapped** restricts to credit-bearing components (`LECT`, `PRAC`, `PROJ`). **No Completed Term** counts students whose enrollments are all ungraded (`grade IS NULL`, e.g. Fall 2026-only students)._

## Unmapped Course Codes & Decisions

| Canonical Code | Raw Export Spelling(s) | Rows | Curricula | Decision | Reason |
| --- | --- | ---: | --- | --- | --- |
| `PHYS 101C` | `PHYS 101C` | 3,918 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws ITCS physics/circuits course not in 2025 catalog; do not alias without registrar equivalence confirmation |
| `ECEN 101C` | `ECEN 101C` | 3,134 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws ITCS physics/circuits course not in 2025 catalog; do not alias without registrar equivalence confirmation |
| `MATH 111` | `MATH 111`, `MATH 111I` | 2,612 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 207` | `CSCI 207` | 2,358 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 201` | `MATH 201` | 2,249 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 112` | `CSCI 112` | 2,187 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 112` | `MATH 112`, `MATH 112I` | 2,166 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 217` | `CSCI 217` | 2,155 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 211` | `MATH 211` | 2,131 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 205` | `CSCI 205` | 2,050 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 208` | `CSCI 208` | 1,848 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 301` | `MATH 301`, `MATH 301I` | 1,720 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 311` | `CSCI 311` | 1,555 | `Artificial Intelligence`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 203` | `MATH 203`, `MATH 203I` | 1,522 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MATH 100` | `MATH 100` | 1,407 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 305` | `CSCI 305` | 1,339 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 210` | `MATH 210` | 1,249 | `Artificial Intelligence`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 419` | `CSCI 419` | 1,031 | `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 315` | `CSCI 315` | 1,020 | `Artificial Intelligence`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 417` | `CSCI 417` | 953 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `ARTS 201` | `ARTS 201` | 704 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CSC 415` | `CSCI 415` | 675 | `Artificial Intelligence`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 451` | `CSCI 451` | 478 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `ARTS 205` | `ARTS 205` | 420 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `NSCI 102` | `NSCI 102` | 417 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CSC 495` | `CSCI 495` | 356 | `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `COMM 401` | `COMM 401` | 347 | `CS-BigData&DataScience`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CSC 363` | `CSCI 363` | 328 | `Artificial Intelligence`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 490` | `CSCI 490` | 271 | `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `AIS 411` | `AIS 411` | 228 | `Artificial Intelligence`, `Computer Science` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 410` | `CSCI 410` | 206 | `Artificial Intelligence`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `AIS 412` | `AIS 412` | 186 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `ARTS 105` | `ARTS 105` | 186 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `AIS 302` | `AIS 302` | 180 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 211` | `BMD 211` | 175 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 212` | `BMD 212` | 172 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `HUMA 002` | `HUMA 002` | 170 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `AIS 477` | `AIS 477` | 168 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 302` | `BMD 302` | 160 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 301` | `BMD 301` | 156 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 482` | `CSCI 482` | 136 | `Artificial Intelligence`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `PSCI 201` | `PSCI 201` | 130 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `AIS 390` | `AIS 390` | 129 | `Artificial Intelligence`, `Computer Science` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 303` | `MATH 303` | 114 | `Biomedical Informatics` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CSC 452` | `CSCI 452` | 104 | `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `SSCI 201` | `SSCI 201` | 104 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `BMD 303` | `BMD 303` | 102 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 407` | `BMD 407` | 96 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 496` | `CSCI 496` | 94 | `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `SPAN 101` | `SPAN 101` | 94 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `AIS 495` | `AIS 495` | 91 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 201` | `CSCI 201` | 90 | `Artificial Intelligence`, `Biomedical Informatics`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 409` | `BMD 409` | 86 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `SSCI 001` | `SSCI 001` | 76 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CSC 469` | `CSCI 469` | 66 | `Artificial Intelligence`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `AIS 490` | `AIS 490` | 65 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 479` | `CSCI 479` | 57 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 490` | `BMD 490` | 54 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `BMD 495` | `BMD 495` | 52 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `PHYS 001` | `PHYS 001` | 51 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `BMD 427` | `BMD 427` | 48 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `AIS 431` | `AIS 431` | 39 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `PSYC 201` | `PSYC 201` | 38 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CSCE 001` | `CSCE 001` | 35 | `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 111` | `CSC 111`, `CSCI 111` | 32 | `Artificial Intelligence`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `MATH 001` | `MATH 001` | 32 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `PHYS 002` | `PHYS 002` | 27 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `SSCI 103` | `SSCI 103` | 27 | `Artificial Intelligence`, `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CHEM 001` | `CHEM 001` | 26 | `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `ECEN 101` | `ECEN 101` | 26 | `CS-BigData&DataScience`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ENGR 001` | `ENGR 001` | 26 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `BMD 404` | `BMD 404` | 22 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `AIS 421` | `AIS 421` | 20 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `AIS 496` | `AIS 496` | 18 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSCE 002` | `CSCE 002` | 18 | `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `HUMA 010` | `HUMA 010` | 18 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `AIS 462` | `AIS 462` | 16 | `Artificial Intelligence` | Accept & document | Old-bylaws AI course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `PHY 101` | `PHY 101` | 16 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ENGR 002` | `ENGR 002` | 15 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `PHY 111` | `PHY 111` | 15 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MENG 101` | `MENG 101` | 14 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MTH 111` | `MTH 111` | 14 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MATH 103` | `MATH 103` | 12 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MEC 111` | `MEC 111` | 11 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `BMD 496` | `BMD 496` | 10 | `Biomedical Informatics` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `NSCI 103` | `NSCI 103` | 10 | `Biomedical Informatics`, `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `BMD 001` | `BMD 001` | 9 | `Biomedical Informatics`, `Computer Science` | Accept & document | Old-bylaws BMD course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CHM 101` | `CHM 101` | 9 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MATH 002` | `MATH 002` | 9 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `ECEN 203` | `ECEN 203` | 8 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MATH 104` | `MATH 104` | 8 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MATH 205` | `MATH 205` | 8 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `ECEN 305` | `ECEN 305` | 7 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `INT 111` | `INT 111` | 7 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `BIO 102` | `BIO 102` | 6 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `CBIO 101` | `CBIO 101` | 6 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CHIN 101` | `CHIN 101` | 6 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CSC 304` | `CSCI 304` | 6 | `Artificial Intelligence`, `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `ECEN 302` | `ECEN 302` | 5 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECON 201` | `ECON 201` | 5 | `Artificial Intelligence`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `INT 121` | `INT 121` | 5 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `SSCI 104` | `SSCI 104` | 5 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CBIO 202` | `CBIO 202` | 4 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CSC 122` | `CSCI 122` | 4 | `Artificial Intelligence` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSC 404` | `CSCI 404` | 4 | `CS-BigData&DataScience`, `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `CSCE 101` | `CSCE 101` | 4 | `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `ECE 151` | `ECE 151` | 4 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MATH 003` | `MATH 003` | 4 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MATH 201B` | `MATH 201B` | 4 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MATH 206` | `MATH 206` | 4 | `Biomedical Informatics` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MENG 102` | `MENG 102` | 4 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MGMT 201` | `MGMT 201` | 4 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MTH 113` | `MTH 113` | 4 | `Biomedical Informatics`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ACCT 201` | `ACCT 201` | 3 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECE 121` | `ECE 121` | 3 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 313` | `ECEN 313` | 3 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 424` | `ECEN 424` | 3 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MKTG 301` | `MKTG 301` | 3 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `PHY 112` | `PHY 112` | 3 | `Biomedical Informatics` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ARUD 001` | `ARUD 001` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ARUD 011` | `ARUD 011` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ARUD 031` | `ARUD 031` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CBIO 204` | `CBIO 204` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CHM 102` | `CHM 102` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CHM 203` | `CHM 203` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 202` | `ECEN 202` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 303` | `ECEN 303` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 401` | `ECEN 401` | 2 | `CS-BigData&DataScience`, `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 409` | `ECEN 409` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 521` | `ECEN 521` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ENGR 101` | `ENGR 101` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `HUMA 003` | `HUMA 003` | 2 | `Artificial Intelligence`, `Biomedical Informatics` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `HUMA 003A` | `HUMA 003A` | 2 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `MAT 111` | `MAT 111` | 2 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MATH 204` | `MATH 204` | 2 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MATH 302` | `MATH 302` | 2 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `MTH 216` | `MTH 216` | 2 | `Biomedical Informatics` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `NSCI 102B` | `NSCI 102B` | 2 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `SSCI 001A` | `SSCI 001A` | 2 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `SSCI 002` | `SSCI 002` | 2 | `Artificial Intelligence`, `Biomedical Informatics` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `SSCI 002A` | `SSCI 002A` | 2 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `APBI 101` | `APBI 101` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `APBI 102` | `APBI 102` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ARTS 108` | `ARTS 108` | 1 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `CBIO 203` | `CBIO 203` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CIT 650` | `CIT 650` | 1 | `CS-BigData&DataScience` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `CSCE 201` | `CSCE 201` | 1 | `Computer Science` | Accept & document | Old-bylaws CS course not in 2025 bylaws catalog; kept as stub until old-bylaws catalog is loaded |
| `ECEN 301` | `ECEN 301` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 306` | `ECEN 306` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 307` | `ECEN 307` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 308` | `ECEN 308` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 310` | `ECEN 310` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 402` | `ECEN 402` | 1 | `CS-BigData&DataScience` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 403` | `ECEN 403` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 404` | `ECEN 404` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 406` | `ECEN 406` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 411` | `ECEN 411` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 412` | `ECEN 412` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 413` | `ECEN 413` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 504` | `ECEN 504` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 510` | `ECEN 510` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECEN 540` | `ECEN 540` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ECON 202` | `ECON 202` | 1 | `CS-BigData&DataScience` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `EGR 111` | `EGR 111` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `EGR 121` | `EGR 121` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ENGR 201` | `ENGR 201` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `ENTR 301` | `ENTR 301` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `IENG 301` | `IENG 301` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `IENG 302` | `IENG 302` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MENG 202` | `MENG 202` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MENG 391` | `MENG 391` | 1 | `Biomedical Informatics` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MGMT 303` | `MGMT 303` | 1 | `CS-BigData&DataScience` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MNG 111` | `MNG 111` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MOIT 301` | `MOIT 301` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MSD 610` | `MSD 610` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `MSD 630` | `MSD 630` | 1 | `Computer Science` | Accept & document | External-school (Engineering/Business/Biotech/Graduate) or transfer course outside 2025 ITCS catalog |
| `NSCI 102A` | `NSCI 102A` | 1 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |
| `PHYS 102` | `PHYS 102` | 1 | `Computer Science` | Accept & document | Old-bylaws math/science course not in 2025 bylaws catalog; do not alias without registrar equivalence confirmation |
| `SSCI 102A` | `SSCI 102A` | 1 | `Computer Science` | Accept & document | University general-education / humanities / language elective outside 2025 ITCS requirement tables |

## Unknown Grade Values

None — every non-empty grade value in the workbook exists in `grade_scale`.

## Courses with Multiple Credit Values

_Grouped by `(canonical_code, sub_type)` so expected Lecture (`3 cr`) vs Lab/Tutorial (`0 cr`) component splits are excluded._

| Canonical Code | Sub-Type | Observed Credits | Rows |
| --- | --- | --- | ---: |
| `MATH 111` | `LECT` | 3, 4 | 1,326 |
| `CSC 102` | `LECT` | 3, 4 | 1,189 |
| `ENGL 101` | `LECT` | 0, 3, 6 | 1,181 |
| `ENGL 102` | `LECT` | 0, 3 | 1,104 |
| `MATH 112` | `LECT` | 3, 4 | 1,088 |
| `CSC 101` | `LAB` | 0, 3 | 991 |
| `CSC 101` | `TUT` | 0, 3 | 990 |
| `MATH 301` | `LECT` | 0, 3, 4 | 864 |
| `MATH 203` | `LECT` | 3, 4 | 764 |
| `MATH 100` | `LECT` | 0, 3 | 714 |
| `ARTS 201` | `LECT` | 2, 3 | 704 |
| `ARTS 205` | `LECT` | 2, 3 | 420 |
| `ENGL 103` | `LECT` | 0, 3 | 318 |
| `ARTS 105` | `LECT` | 2, 3 | 186 |
| `PSCI 201` | `LECT` | 2, 3 | 130 |
| `SPAN 101` | `LECT` | 2, 3 | 94 |
| `SSCI 001` | `LECT` | 2, 3 | 76 |
| `PSYC 201` | `LECT` | 2, 3 | 38 |
| `SSCI 103` | `LECT` | 2, 3 | 27 |
| `BMD 001` | `LECT` | 0, 3 | 9 |
| `MENG 101` | `LECT` | 2, 4 | 8 |
| `CSC 496` | `LECT` | 2, 3 | 3 |

## Demo-Student Edge-Case Coverage

_Selected student IDs are kept outside Git (local environment file / team notes)._

| Edge Case | Covered |
| --- | --- |
| `repeat` | Yes |
| `withdrawal` | Yes |
| `transfer` | Yes |
| `zero_credit` | Yes |
| `only_fall_2026` | No |
| `ai_student` | Yes |
| `bi_student` | Yes |
| `typical_cs` | Yes |
