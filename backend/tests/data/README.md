# Router Labeled Dataset (`router_labeled.jsonl`)

This directory contains the synthetic, bilingual (Arabic, English, and mixed/code-switched) labeled evaluation dataset for **Task 3.4: Intent classification and query router**.

> **Arabic Review Status:** The Arabic and Egyptian-Arabic utterances and labels in `router_labeled.jsonl` are currently **unreviewed** by a native Arabic reviewer and are marked for human linguistic review.

## Safety & Privacy
- 100% synthetic utterances; **zero** real student names, IDs, emails, or transcript data.
- Covers all five intents (`advising`, `internships`, `transcript`, `general`, `out_of_scope`) plus ambiguous messages (`clear: false`, `expected_action: "clarify"`).
- Split into ~30% `dev` (for prompt/threshold tuning) and ~70% `test` (**frozen** evaluation split).
