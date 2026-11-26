# Intent Classification and Query Router (`Task 3.4`)

The intent router (`backend/app/services/router/`) classifies incoming student messages in Arabic, English, Egyptian Arabic, Arabizi, and mixed code-switched text into one of five intents, applies a confidence threshold and policy table, and either routes the turn to domain-scoped RAG retrieval or returns a deterministic bilingual response without calling retrieval or the generation LLM.

---

## 1. Intent Definitions & Boundary Rules

| Intent | Scope & Boundary Rules | Examples |
| :--- | :--- | :--- |
| **`advising`** | **General faculty bylaws, academic regulations, course prerequisites, credit-hour rules, grading scale, incomplete (`INC`) / withdrawal (`W`) policies, attendance, probation/dismissal rules in general, and degree plans.**<br>*Boundary vs. `transcript`:* Any question about general rules or what a course requires in general is `advising`. | - `"What are the prerequisites for CSC 381 Digital Signal Processing?"`<br>- `"ما هي شروط الحصول على مرتبة الشرف عند التخرج؟"`<br>- `"How many credit hours must a student complete before Senior Project I?"` |
| **`internships`** | **General internship and industrial/research training procedures, Phases 1–3 approval workflow, required report templates, presentation duration, ITCS Training & Internship Committee rules, and external online course hours/platforms (`COMM401`, `CSCI490`, `BMD490`, `AIS390`, `AIS490`, `CSC 291`, `CSC 391`).**<br>*Boundary vs. `transcript`:* General rules about internship courses, hours, deadlines, or documents are `internships`. | - `"How many hours of external online courses are required for CSCI490?"`<br>- `"ما هي التقارير المطلوب تسليمها بعد انتهاء التدريب البحثي؟"`<br>- `"Which platforms are accepted for external internship courses?"` |
| **`transcript`** | **The student's OWN personal academic record, personal GPA/CGPA lookup, personal degree audit, personal remaining credits, or personal eligibility check against their transcript.**<br>*Boundary vs. `advising` / `internships`:* Questions asking about *my* grades, *my* remaining hours, or whether *I* can register for a course or internship based on *my* completed credits are `transcript`. | - `"What is my current cumulative GPA?"`<br>- `"Can I take CSC 313 next semester given the courses I passed?"`<br>- `"فاضلي كام ساعة في سجلي الأكاديمي عشان أتخرج؟"`<br>- `"Am I eligible for the summer internship based on my completed credits?"` |
| **`general`** | **Greetings, thanks, farewells, and meta-questions about what the assistant can help with.** | - `"السلام عليكم ورحمة الله"`<br>- `"Good morning! What can you help me with?"`<br>- `"شكراً جزيلاً على التوضيح"` |
| **`out_of_scope`** | **Anything unrelated to Nile University academics, courses, bylaws, internships, or transcripts (weather, recipes, sports, politics, coding homework, or campus parking).**<br>*Note:* The smart parking route from the original project scope is deferred and classified as `out_of_scope`. | - `"What is the weather forecast for Sheikh Zayed this weekend?"`<br>- `"هل يوجد مكان فاضي لركن سيارتي في جراج الجامعة؟"`<br>- `"ما هي طريقة عمل المكرونة بالبشاميل؟"` |

---

## 2. `RoutingDecision` Model (`app/services/router/types.py`)

`RoutingDecision` is a frozen Pydantic v2 model (never containing the raw user message or conversation history text):

| Field | Type | Description |
| :--- | :--- | :--- |
| `intent` | `Intent \| str \| None` | Classified intent (`advising`, `internships`, `transcript`, `general`, `out_of_scope`), `'unrouted'` (in passthrough mode), or `None` when unknown. |
| `domain` | `"advising" \| "internships" \| None` | RAG retrieval domain derived from `intent` when `action == "retrieve"`; `None` otherwise. |
| `confidence` | `float` (`0.0 .. 1.0`) | Classifier confidence score. |
| `language` | `"ar" \| "en" \| "mixed"` | Detected message language from `app.ingestion.normalize.detect_language` (never from the LLM). |
| `action` | `RouteAction` | Downstream orchestrator action (`retrieve`, `clarify`, `refuse_out_of_scope`, `general_reply`, `unsupported_yet`). |
| `response_text` | `str \| None` | Fixed bilingual reply for non-retrieval actions; `None` when `action == "retrieve"`. |
| `method` | `"keyword" \| "llm" \| "hint" \| "fallback"` | Layer that produced the decision. |
| `reason` | `str` | Short machine-readable reason code (`ok`, `low_confidence`, `low_confidence_used_hint`, `llm_unavailable`, `invalid_llm_output`, `ambiguous_keywords`, `keyword_match`, `exact_greeting_or_thanks`, `passthrough`). |

---

## 3. Action Policy Table (`app/services/router/policy.py`)

| Condition / Intent | `RouteAction` | `domain` | Orchestrator Behavior |
| :--- | :--- | :--- | :--- |
| **`confidence < ROUTER_CONFIDENCE_THRESHOLD`** *(no applicable hint)* | `clarify` | `None` | Streams fixed clarification question (`router-fixed-v1`), empty `citations`, `done`; skips retrieval & LLM. |
| **`confidence < ROUTER_CONFIDENCE_THRESHOLD`** *(with `hint_domain` and `intent != out_of_scope`)* | `retrieve` | `hint_domain` | Uses `hint_domain` (`method="hint"`, `reason="low_confidence_used_hint"`). |
| **`Intent.ADVISING`** | `retrieve` | `"advising"` | Runs vector search on `campus_knowledge` (`domain="advising"`) and streams `AdvisingPromptBuilder` (`advising-v1`). |
| **`Intent.INTERNSHIPS`** | `retrieve` | `"internships"` | Runs vector search on `campus_knowledge` (`domain="internships"`) and streams `InternshipsPromptBuilder` (`internships-v1`). |
| **`Intent.TRANSCRIPT`** | `unsupported_yet` | `None` | Streams fixed "student records are coming soon" message (`router-fixed-v1`), empty `citations`, `done`. **Flip `INTENT_ACTION_POLICY[Intent.TRANSCRIPT]` in `policy.py` (1-line change) when Task 7.5 lands.** |
| **`Intent.GENERAL`** | `general_reply` | `None` | Streams fixed greeting & capabilities message (`router-fixed-v1`), empty `citations`, `done`. |
| **`Intent.OUT_OF_SCOPE`** | `refuse_out_of_scope` | `None` | Streams fixed out-of-scope refusal (`router-fixed-v1`), empty `citations`, `done`. |

---

## 4. Fixed Bilingual Messages (`app/services/router/messages.py`)

All fixed responses are deterministic constants selected by `detect_language(message)`. When `language == "mixed"`, Arabic and Latin character counts are compared and **ties go to Arabic (`"ar"`)**.

| Action | Constant Name | Arabic (`ar`) | English (`en`) |
| :--- | :--- | :--- | :--- |
| **`clarify`** | `CLARIFY_MESSAGE_AR` / `_EN` | `هل يمكنك توضيح سؤالك أكثر؟ يمكنني مساعدتك في:`<br>`1. لوائح الكلية والمقررات والمتطلبات السابقة (الإرشاد الأكاديمي).`<br>`2. قواعد وإجراءات التدريب الصيفي والدورات الخارجية (التدريب الميداني).`<br>`3. سجلك الأكاديمي ومعدلك التراكمي وخطة تخرجك.` | `Could you please clarify your question? I can help you with:`<br>`1. Course and faculty bylaw rules (academic advising).`<br>`2. Internship rules, procedures, and external courses.`<br>`3. Your own transcript, GPA, and degree progress.` |
| **`refuse_out_of_scope`** | `OUT_OF_SCOPE_MESSAGE_AR` / `_EN` | `عذراً، هذا السؤال خارج نطاق اختصاصي. أنا المساعد الأكاديمي لجامعة النيل، ويمكنني مساعدتك فقط في لوائح الكلية والمقررات، وقواعد التدريب الميداني، والاستفسارات المتعلقة بسجلك الأكاديمي.` | `Sorry, that question is outside my scope. I am the Nile University academic assistant and can only help with course and faculty bylaws, internship rules, and your academic transcript or degree progress.` |
| **`general_reply`** | `GENERAL_REPLY_MESSAGE_AR` / `_EN` | `أهلاً بك في المساعد الأكاديمي الذكي لجامعة النيل! يمكنني الإجابة عن أسئلتك حول لوائح الكلية والمقررات والمتطلبات السابقة، وشروط وإجراءات التدريب الميداني، ومتابعة خطتك الدراسية. كيف يمكنني مساعدتك اليوم؟` | `Welcome to the Nile University Smart Campus Assistant! I can answer questions about faculty bylaws, courses, and prerequisites, internship rules and procedures, and your academic progress. How can I help you today?` |
| **`unsupported_yet`** | `UNSUPPORTED_TRANSCRIPT_MESSAGE_AR` / `_EN` | `خدمة الاطلاع المباشر على سجلك الأكاديمي الشخصي ومعدلك التراكمي وتدقيق درجتك العلمية عبر المحادثة ستتوفر قريباً. في الوقت الحالي، يمكنني شرح القواعد العامة للوائح الكلية والمقررات والتدريب الميداني، أو يمكنك مراجعة صفحة لوحة المتابعة الأكاديمية.` | `Personal student records, live GPA lookup, and interactive degree-audit checks in chat are coming soon. For now, I can explain general course bylaws, prerequisites, and internship rules, or you can check the Academic Dashboard page.` |

---

## 5. Configuration & Settings (`app/core/config.py` & `.env.example`)

| Setting | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `ROUTER_MODE` | `"passthrough" \| "llm"` | `"passthrough"` | Active router returned by `get_intent_router()`. Default is `"passthrough"` in this PR; set `ROUTER_MODE=llm` in `.env` to enable the Task 3.4 router. |
| `ROUTER_CONFIDENCE_THRESHOLD` | `float` (`0.0 .. 1.0`) | `0.7` | Minimum confidence required to route without asking a clarifying question. |
| `ROUTER_TIMEOUT_SECONDS` | `float` (`> 0`) | `8.0` | Per-attempt `asyncio.wait_for` timeout for the router LLM call. |
| `ROUTER_HISTORY_TURNS` | `int` (`>= 0`) | `4` | Number of recent `user`/`assistant` turns included as context (capped at 1,200 characters). |
| `ROUTER_MAX_MESSAGE_CHARS` | `int` (`>= 1`) | `1000` | Maximum characters of the current user message sent to the router. |
| `ROUTER_KEYWORD_PRECHECK` | `bool` | `False` | Enable the high-precision keyword pre-check layer before calling the LLM. |

### How to Flip `ROUTER_MODE` or Adjust the Threshold
In your `.env` file (or container environment):
```env
ROUTER_MODE=llm
ROUTER_CONFIDENCE_THRESHOLD=0.70
ROUTER_KEYWORD_PRECHECK=false
```

---

## 6. Running the Evaluation & Extending the Labeled Set

### Running `router_eval.py`
```bash
# Offline keyword-layer evaluation (works with LLM_PROVIDER=fake)
PYTHONPATH=backend python -m app.eval.router_eval \
  --labeled backend/tests/data/router_labeled.jsonl

# Live evaluation against Google Colab endpoint (dev split first, then test split)
LLM_PROVIDER=openai_compatible \
LLM_BASE_URL=https://<your-ngrok-url>/v1 \
LLM_API_KEY=colab-local \
LLM_MODEL=qwen2.5:7b-instruct \
PYTHONPATH=backend python -m app.eval.router_eval \
  --labeled backend/tests/data/router_labeled.jsonl \
  --split dev \
  --cache .router_eval_cache.json
```

### Extending `backend/tests/data/router_labeled.jsonl`
1. Append one UTF-8 JSON object per line with keys: `id`, `text`, `language` (`"ar"`, `"en"`, or `"mixed"` matching `detect_language(text)`), `label` (`"advising"`, `"internships"`, `"transcript"`, `"general"`, `"out_of_scope"`), `clear` (`true` or `false`), `expected_action` (`"route"` when `clear=true`, `"clarify"` when `clear=false`), `split` (`"dev"` or `"test"`), and optional `note` and `history`.
2. **Never** add real student names, student IDs, emails, or transcript rows.
3. **Never** copy few-shot examples from `backend/app/prompts/router_v1.py` into `router_labeled.jsonl`.
4. Run `PYTHONPATH=backend pytest backend/app/tests/services/test_router.py` to verify dataset integrity, language tags, balance, and zero overlap with prompt few-shots.

---

## 7. Latency, Reliability & Privacy Notes

- **Network Round-Trip Resilience:** Because the generation model runs on Google Colab behind a public ngrok/Cloudflare tunnel, every `LLMIntentRouter` call runs under `asyncio.wait_for(..., timeout=ROUTER_TIMEOUT_SECONDS)`. Any timeout, HTTP 429/5xx, authentication error, or malformed JSON (after at most 1 retry) falls back gracefully to a `clarify` decision (`method="fallback"`) and **never crashes the chat stream**.
- **Privacy & Logging:**
  - The user's message (truncated to `ROUTER_MAX_MESSAGE_CHARS`) and up to the last `ROUTER_HISTORY_TURNS` messages are sent to the LLM endpoint inside `<USER_MESSAGE_DATA>` and `<CONVERSATION_HISTORY_DATA>` blocks.
  - Student IDs, authentication headers, and database transcript records are **never** included in router prompts.
  - `smartcampus.router` logs only `intent`, `domain`, `action`, `confidence`, `language`, `method`, `reason`, `latency_ms`, and `prompt_version` at `INFO` level—**never** raw message or history text.
