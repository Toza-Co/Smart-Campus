# Turn the re-ranker off by default, and stop it from downloading inside a request

Smart Campus backend (FastAPI, local bge-m3 embedder, Colab-hosted LLM). Task 3.8 added a cross-encoder re-ranker (`BAAI/bge-reranker-v2-m3`) that is **enabled by default**. A benchmark on the test branch with the real Colab LLM showed it is far too slow on CPU.

## Evidence (from the benchmark report, not yet verified by you)
| | Re-ranking on (current default) | Re-ranking off |
|---|---|---|
| Time to first words (median) | 50.7 s (range 11-56 s) | 5.6 s (range 3.8-10.3 s) |
| Time to full answer (median) | 54.4 s | 11.9 s |
| Very first question after startup | 56 s | 8 s |
| 4 simultaneous questions | last answered at 107 s | 44 s |

- Re-ranking 20 passages took 40-55 s per question.
- The re-ranker download was stuck at 0 bytes. The first question that needs it would start the 2.27 GB download **inside the request**.
- Task 3.8's own rule was: keep the re-ranker only if it measurably helps within the CPU latency budget. It fails that rule, so it must default to off. The interface, the config option and the "not found" signal stay.

## Rules
- Do not delete the re-ranker code or its tests. Only change defaults and loading behavior.
- Run `git status` and `git fetch origin` first. Do not discard or stash existing changes.
- Read `CLAUDE.md` and the contributing docs if they exist.
- Branch hierarchy: `test` -> AI track branch -> task branch. Find the AI track branch and the branch that contains the re-ranker code. Create `fix/reranker-default-off` from the AI track branch. If the re-ranker code is not in it, or the branches have diverged, stop and ask. Do not merge or rebase shared branches.
- Save this prompt unchanged as `docs/prompts/reranker-default-off.md` (or the repo's prompt folder) and commit it first.
- Open a pull request into the AI track branch. Do not merge, force-push, or push to `test` or a track branch.
- Never invent a measurement or a result. Write "not verified" with the reason.
- Do not commit `.env`, secrets, model files or caches. Do not delete any data.

## Phase A (required)

### A1. Find every default
Search the whole repo, including settings, `.env.example`, Docker Compose, Dockerfiles, Kubernetes manifests, CI, docs and tests, for `RERANKER_ENABLED` and every other re-ranker setting. Report where the value is set and where it is read.

### A2. Change the defaults
- `RERANKER_ENABLED` defaults to `false` in settings, `.env.example`, Compose and Kubernetes.
- Anything else that assumes the re-ranker is on must follow (candidate count, thresholds, startup warm-up, readiness). When it is disabled, retrieval must use the dense search path with its own dense threshold. Do not apply a re-ranker threshold to a dense score.
- Keep the candidate and result counts configurable. Do not change them.

### A3. Disabled means untouched
When disabled:
- The model is not loaded and not downloaded.
- It is not part of startup warm-up or readiness.
- No import or construction step triggers network access.

### A4. Never download inside a request
When enabled:
- The model loads **only during warm-up** (reuse the existing warm-up and readiness mechanism, including the "warming up" state).
- A request must never load or download the model. If it is enabled but not ready, the request falls back to dense results and marks the result as degraded (or returns 503 if that is the documented behavior for early requests). Report which one the code does, and follow the existing design.
- Document `HF_HUB_OFFLINE=1` for use after the first download, and how to pre-download the model into the cache volume once, outside the request path. Do not download it yourself unless I ask.

### A5. Tests
Use fakes. Tests must not download or load a real model. Cover:
- The default configuration has the re-ranker disabled, and the model constructor is never called.
- Disabled: retrieval returns dense results with the dense threshold, and out-of-scope questions still produce the explicit "not found" signal.
- Enabled with a fake re-ranker: the previous behavior still works.
- Enabled but not warmed up: a request does not trigger a load or download.
- Readiness does not wait for the re-ranker when it is disabled.
Run the existing tests, lint and type checks.

### A6. Check locally
- Start the backend with default settings. Check that readiness passes without waiting for any re-ranker download, and that the model cache did not change (compare the cache directory before and after).
- Ask a question through the retrieval path (use the fake LLM if the Colab endpoint is not configured). Report retrieval-only time. Do not claim end-to-end times without the real LLM.
- Try one out-of-scope question and one in-scope question and report the results.

### A7. Documentation
Add a short note in the existing docs: why it is off (the table above, labeled as an external benchmark), how to enable it, and the conditions for turning it on again: at least 0.05 better MRR@5 or Recall@5 on the held-out set, and 95% of queries within the agreed time budget on the target CPU limits. List the speed options to try first: fewer candidates (8 to 10) with a dense-score floor, a shorter maximum input length (256), an int8-quantized model, or running it on the Colab GPU. Say these have not been tested.

### Stop here
Report your findings and the diff summary, then wait for my approval before Phase B.

## Phase B (optional, only after I approve, one commit each)
1. **Colab retries.** Retry only connection errors before any text has streamed (up to 3 attempts, short growing delay, a total time cap). Never retry after streaming has started. Return the existing clear "model temporarily unavailable" message on failure. Test with the fake client.
2. **Answer language.** Detect the question's language in code and end the prompt with an explicit instruction to answer in that language. Test with fake clients, English and Arabic.
3. **Prompt size.** Make the number of chunks sent to the LLM configurable. Do not change the default without evidence.
4. **Startup LLM warm-up.** An optional, non-blocking tiny request to Colab at startup. Its failure must not fail readiness.
Do not change the intent router in this task.

## Existing test data
The benchmark left 32 chat sessions with sample questions in the dev database (created from about 18:39 on 2026-12-05, Africa/Cairo time). **Do not delete anything.** Report the table and a read-only query that lists them, so I can decide.

## Final report
PR link, files changed, where defaults were found and changed, test results, local check results, anything not verified, and the Phase B status.
