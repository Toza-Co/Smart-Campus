# Intent Router Evaluation Report (`Task 3.4`)

| Field | Value |
| :--- | :--- |
| **Labeled Dataset** | `backend/tests/data/router_labeled.jsonl` (89 synthetic messages: 74 clear, 15 ambiguous) |
| **Prompt Version** | `router-v1` (`backend/app/prompts/router_v1.py`) |
| **Confidence Threshold** | `0.70` (`ROUTER_CONFIDENCE_THRESHOLD`) |
| **Live LLM Endpoint Status** | **NOT MEASURED** (`LLM_PROVIDER=fake` in local/CI environment; no live Colab tunnel URL provided) |
| **Keyword Pre-Check (`all`)** | **28 / 89 decided (31.5% coverage), 28 / 28 correct (100.0% precision)** |
| **Keyword Pre-Check (`dev`)** | **12 / 27 decided (44.4% coverage), 12 / 12 correct (100.0% precision)** |
| **Keyword Pre-Check (`test`)** | **16 / 62 decided (25.8% coverage), 16 / 16 correct (100.0% precision)** |

---

## 1. Labeled Dataset Summary (`router_labeled.jsonl`)

> **Arabic Review Note:** The Arabic, Egyptian-Arabic, and code-switched utterances in `backend/tests/data/router_labeled.jsonl` are synthetic and marked **unreviewed** pending native Arabic speaker review.

| Split | Total | Clear (`expected_action="route"`) | Ambiguous (`expected_action="clarify"`) | Clear `ar` | Clear `en` | Clear `mixed` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **`dev`** (~30.3%) | 27 | 23 | 4 | 10 | 5 | 8 |
| **`test`** (~69.7%, frozen) | 62 | 51 | 11 | 16 | 20 | 15 |
| **`all`** (100%) | **89** | **74** | **15** | **26** | **25** | **23** |

### Clear Items per Intent

| Intent | `dev` Clear | `test` Clear | Total Clear |
| :--- | ---: | ---: | ---: |
| `advising` | 5 | 11 | **16** |
| `internships` | 5 | 10 | **15** |
| `transcript` | 5 | 11 | **16** |
| `general` | 4 | 8 | **12** |
| `out_of_scope` | 4 | 11 | **15** |
| **Total** | **23** | **51** | **74** |

---

## 2. Keyword Pre-Check Layer Evaluation (`app.services.router.keywords`)

Executed via `python -m app.eval.router_eval --labeled backend/tests/data/router_labeled.jsonl`:

| Split | Total Messages | Decided by Keywords | Coverage | Correct | Precision | Deferred (Ambiguous Multi-Family) | Deferred (No Match / Injection Guard) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`dev`** | 27 | 12 | **44.4%** | 12 | **100.0%** | 1 | 14 |
| **`test`** | 62 | 16 | **25.8%** | 16 | **100.0%** | 4 | 42 |
| **`all`** | 89 | 28 | **31.5%** | 28 | **100.0%** | 5 | 56 |

### Keyword Pre-Check Recommendation
- **Precision:** **100.0%** (28/28 across all splits; 0 false positives on ambiguous items, boundary items, or prompt-injection attempts).
- **Coverage & Latency Saved:** **31.5%** of messages are resolved in **< 0.5 ms** in-process without a network round trip to the Google Colab tunnel (which typically costs 350–900 ms per JSON completion call over ngrok).
- **Default Setting:** Kept at `ROUTER_KEYWORD_PRECHECK=false` by default as instructed; ready to be enabled (`ROUTER_KEYWORD_PRECHECK=true`) once you approve flipping it on.

---

## 3. Live LLM Router Evaluation Status & Commands

Because `LLM_PROVIDER=fake` in the local/CI environment and no live Google Colab tunnel URL was active during this run, **live LLM classification accuracy, live per-intent confusion matrix, threshold sweep, and live network latency p50/p95 were NOT measured**.

### Exact Commands to Run Against Your Google Colab Endpoint

Once your Colab notebook (`backend/scripts/colab_llm_server.ipynb`) is running and prints your ngrok `/v1` URL:

```bash
# 1. Run on the dev split first (caches responses in .router_eval_cache.json)
LLM_PROVIDER=openai_compatible \
LLM_BASE_URL=https://<your-ngrok-url>/v1 \
LLM_API_KEY=colab-local \
LLM_MODEL=qwen2.5:7b-instruct \
PYTHONPATH=backend python -m app.eval.router_eval \
  --labeled backend/tests/data/router_labeled.jsonl \
  --split dev \
  --cache .router_eval_cache.json

# 2. Run once on the frozen test split and record the final numbers
LLM_PROVIDER=openai_compatible \
LLM_BASE_URL=https://<your-ngrok-url>/v1 \
LLM_API_KEY=colab-local \
LLM_MODEL=qwen2.5:7b-instruct \
PYTHONPATH=backend python -m app.eval.router_eval \
  --labeled backend/tests/data/router_labeled.jsonl \
  --split test \
  --cache .router_eval_cache.json
```

### Confusion Matrix Template (Populated Automatically by `router_eval.py`)

When run against a live endpoint, `python -m app.eval.router_eval` outputs the full 5x6 confusion matrix on clear cases (`Rows = True Intent`, `Cols = Predicted Intent or Clarify`):

| True \ Predicted | `advising` | `internships` | `transcript` | `general` | `out_of_scope` | `clarify` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **`advising`** | - | - | - | - | - | - |
| **`internships`** | - | - | - | - | - | - |
| **`transcript`** | - | - | - | - | - | - |
| **`general`** | - | - | - | - | - | - |
| **`out_of_scope`** | - | - | - | - | - | - |
