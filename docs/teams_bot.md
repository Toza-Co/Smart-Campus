# Teams bot (Task 7.16)

A Microsoft Teams bot that answers **internship and internship-regulation
questions** from the official documents, with sources. It uses the existing
chat service (router, retrieval, prompts, LLM) with the domain fixed to
`internships`. It stores nothing.

Hosting, the Colab LLM and service hours are in
[docs/teams_bot_hosting.md](teams_bot_hosting.md). This page covers the bot
itself: setup, secrets, testing, permissions and troubleshooting.

## What it does

| Message | Reply | LLM call |
|---|---|---|
| A question, in a channel or a personal chat, with or without @mention | Typing indicator, then **one** answer in the same thread, with sources | Yes |
| The answer takes more than `TEAMS_ACK_AFTER_SECONDS` (4 s) | A short "Looking that up..." note first, then the answer | Yes |
| Empty, only an @mention, or only an attachment | Short help text | No |
| Longer than 1,000 characters | "Please shorten it" | No |
| Over the rate limit (per user or for everyone) | "Please wait a moment" | No |
| LLM off, rejecting the key, failing or slower than `TEAMS_ANSWER_TIMEOUT_SECONDS` | [Fallback](#fallback) | No / stopped |
| Written by this bot or any other bot, edits, deletions, reactions, members added, installs, events, invokes, typing | Nothing | No |
| The same activity delivered twice (Teams retries) | Answered once | Once |

- **No @mention is needed.** In a channel the bot answers every message,
  which needs the [`ChannelMessage.Read.Group`](#channel-messages-permission)
  permission. If the message mentions the bot, the mention is removed before
  the question goes to the chat service. Other people's mentions stay as
  their names.
- **Language** follows the Task 3.9 rules (`app/services/language.py`):
  Modern Standard Arabic or English, English on a tie, Arabizi answered in
  English, explicit requests ("answer in Arabic") honored. The fixed replies
  (help, too long, please wait, fallback) use the same rules.
- **Answer format:** plain text, then a `Sources:` list with one short line per
  source (`- file, section`), no snippets. If the documents do not cover the
  question, the chat service's own "not found in the official documents" text
  is sent, without sources.
- **Only internships.** Retrieval is pinned to the `internships` domain. The
  router's fixed replies (out of scope, clarify, greeting, "not supported
  yet") are passed on as they are. The bot never reads student data and has
  no access to transcripts, dashboard, degree audit or advising.

### What it stores and logs

- **Stored: nothing.** No chat session, no message text, no per-user history.
  The orchestrator runs with a repository that writes nothing
  (`NullChatRepository`); a test checks that the bot makes no database call
  for it and that `chat_sessions` and `chat_messages` do not change.
- **In memory only** (lost on restart): rate-limit counters keyed by a
  salted hash of the Teams user id (new random salt per process), and recent
  activity ids for the duplicate check (10 minutes).
- **Logged:** request id, outcome and latency, for example
  `teams reply sent: request_id=61aaecd50576 outcome=answered latency_ms=2140`.
  Never the message text, user ids, tokens, secrets or exception text. The
  Agents SDK and MSAL loggers are kept at `WARNING` because they log payloads
  at `DEBUG`. The query embedder now logs only the query length (it used to
  log the query text at `DEBUG`, for web chat too).

## Architecture

```
Teams -> Azure Bot Service -> tunnel -> bot process (app.teams_main, port 3978)
                                          POST /api/v1/teams/messages
                                            1. verify Azure token (401 otherwise)
                                            2. ignore / duplicate / empty / too long / rate limit
                                            3. answer 202 at once
                                            4. background turn: typing -> (note) -> answer
                                                 chat orchestrator, domain=internships, stores nothing
```

- Built on the **Microsoft 365 Agents SDK for Python** (`microsoft-agents-*`
  1.11.0, pinned in `backend/requirements.txt`). Not the old Bot Framework SDK
  (`botbuilder-*`), which is no longer serviced.
- Teams sends the activity again if the bot does not answer the HTTP request
  within 15 seconds. The route therefore answers `202` immediately and runs
  the turn (`CloudAdapter.process_activity`) in a background task. Replies
  are sent through the turn, so in a channel they land in the same thread.
- The SDK's default error handler would send `"Exception caught : <error>"`
  to Teams. It is replaced by one that only logs the exception type.
- **Bot-only process.** `app.teams_main` serves exactly one route,
  `POST /api/v1/teams/messages`: no docs, no OpenAPI, no health and no
  student-data route. The tunnel points at this process (port 3978), never at
  the main API (port 8000). The same route is also registered in the main API
  router, where it is off unless `TEAMS_BOT_ENABLED=true`; do not tunnel port
  8000.
- One worker only (`--workers 1`): limits and the duplicate check are in
  memory. The bot process loads the embedding model like the API does
  (about 2 GB of RAM more with `EMBEDDING_BACKEND=local`).

Code: [backend/app/api/v1/teams.py](../backend/app/api/v1/teams.py),
[backend/app/services/teams_bot/](../backend/app/services/teams_bot/),
[backend/app/teams_main.py](../backend/app/teams_main.py).
Tests: [backend/app/tests/api/test_teams_bot.py](../backend/app/tests/api/test_teams_bot.py).

## Settings

Environment variables only. Placeholders are in `.env.example`; real values
go in your local `.env` (never committed) or a Kubernetes Secret.

| Variable | Default | Meaning |
|---|---|---|
| `TEAMS_BOT_ENABLED` | `false` | Off switch. `false`: the route returns `200 {"status": "disabled"}` and does nothing else. |
| `BOT_APP_ID` | empty | Azure Bot app (client) id. |
| `BOT_APP_SECRET` | empty | Client secret of that app. **Secret.** |
| `BOT_TENANT_ID` | empty | Entra tenant id (single-tenant bot). |
| `BOT_AUTH_DISABLED` | `false` | Skip token verification, for the local Agents Playground only. |
| `TEAMS_SERVICE_HOURS_TEXT` | `The assistant is available during testing hours only.` | Sentence in the fallback reply. |
| `TEAMS_GUIDELINES_URL` | empty | Official internship guidelines link in the fallback reply (left out when empty). |
| `TEAMS_MAX_QUESTION_CHARS` | `1000` | Longer questions get "please shorten". |
| `TEAMS_USER_RATE_LIMIT` | `5` | Questions per user per window. |
| `TEAMS_GLOBAL_RATE_LIMIT` | `20` | Questions for all users together per window, so a busy channel cannot overload Colab. |
| `TEAMS_RATE_WINDOW_SECONDS` | `60` | Window for both limits. |
| `TEAMS_ACK_AFTER_SECONDS` | `4` | Send the "Looking that up..." note after this. |
| `TEAMS_ANSWER_TIMEOUT_SECONDS` | `90` | Give up and send the fallback after this. |
| `TEAMS_HEALTH_WAIT_SECONDS` | `2` | Wait this long for the LLM health check; a slower check counts as unknown and the question goes ahead. |

Startup guards (the app refuses to start, and the message never prints a
value):

- `BOT_AUTH_DISABLED=true` with `ENVIRONMENT=staging` or `production`, the
  same rule as `AUTH_MODE=dev`.
- `TEAMS_BOT_ENABLED=true` with authentication on and `BOT_APP_ID`,
  `BOT_APP_SECRET` or `BOT_TENANT_ID` missing. The message names the missing
  settings.

### Token checks

With authentication on, every request needs `Authorization: Bearer <token>`
from Azure Bot Service. The SDK's `JwtTokenValidator` checks the signature
against Microsoft's published keys, the expiry (5 minutes clock skew), the
audience (`BOT_APP_ID`) and the issuer (Bot Framework or this tenant's Entra
issuers; the SDK's opt-in issuer check is turned on). Anything missing,
unsigned, expired, for another audience or from another issuer gets `401`
and no work is done. The activity's `serviceUrl` must match the token's
`serviceurl` claim and be a Microsoft host (`smba.trafficmanager.net`,
`botframework.com`, ...), so replies carrying the bot's credentials can only
go to Microsoft.

## Setup

Replace every `<...>` with your own value. Never commit the values.

### 1. Register the Azure Bot (free tier)

1. In the Azure portal, create an **Azure Bot** resource. Pricing tier:
   **F0 (free)**. Type of app: **Single Tenant**. Creation type: create a new
   Microsoft App ID.
2. Open the bot's **Configuration** page. Copy the **Microsoft App ID**
   (`BOT_APP_ID`) and **App Tenant ID** (`BOT_TENANT_ID`).
3. Next to the App ID, open **Manage Password** and create a **client
   secret**. Copy its value once (`BOT_APP_SECRET`). Note its expiry date.
4. **Channels**: add **Microsoft Teams**.
5. **Messaging endpoint**: `https://<laptop-tunnel-host>/api/v1/teams/messages`
   (set it after the tunnel is up, step 4).

Whether the Nile email works with Azure for Students is still open
([hosting doc](teams_bot_hosting.md#azure)).

### 2. Put the secrets in your local `.env`

```
TEAMS_BOT_ENABLED=true
BOT_APP_ID=<app id>
BOT_APP_SECRET=<client secret>
BOT_TENANT_ID=<tenant id>
TEAMS_GUIDELINES_URL=<official internship guidelines link>
```

Only in `.env` (already in `.gitignore`) or a Kubernetes Secret. If a secret
is ever exposed, delete it in **Manage Password** and create a new one.

### 3. Run the bot process

The bot runs next to the API, with the same environment (database, LLM,
embedder settings). With the Compose stack running:

```bash
docker compose run --rm -p 127.0.0.1:3978:3978 backend \
  uvicorn app.teams_main:app --host 0.0.0.0 --port 3978 --workers 1
```

The port is bound to `127.0.0.1` so only the local tunnel can reach it.
It uses the `backend` service's image, `.env` and network, and the image's
config check runs first. (This command was not run.) Without Docker, from
`backend/`:

```bash
uvicorn app.teams_main:app --host 127.0.0.1 --port 3978 --workers 1
```

### 4. Start the tunnel to the bot process

There are **two tunnels** (details in
[teams_bot_hosting.md](teams_bot_hosting.md#architecture)):

1. **Colab tunnel**: the backend reaches the LLM through it (`LLM_BASE_URL`).
2. **Laptop tunnel**: Azure Bot reaches the bot through it. It points at the
   bot process on port **3978** and allows only `/api/v1/teams/messages`
   (path rule example in
   [teams_bot_hosting.md, step 3](teams_bot_hosting.md#3-start-the-laptop-tunnel-teams-route-only)).

Set the Azure Bot messaging endpoint to the tunnel URL plus
`/api/v1/teams/messages`. Check that nothing else is reachable (expect
`404`):

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://<laptop-tunnel-host>/docs
curl -s -o /dev/null -w '%{http_code}\n' https://<laptop-tunnel-host>/api/v1/students/me/degree-audit
# and 401 for the bot route without a token:
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://<laptop-tunnel-host>/api/v1/teams/messages
```

### 5. Build the Teams app package

1. Copy [docs/teams_manifest_template.json](teams_manifest_template.json)
   **outside the repository** as `manifest.json`.
2. Replace the placeholders: a new GUID for `id`, `<BOT_APP_ID>` (twice:
   `bots[0].botId` and `webApplicationInfo.id`), and the developer fields.
3. Add two icons: `color.png` (192x192) and `outline.png` (32x32, white on
   transparent).
4. Zip the three files (not the folder). Do not commit the package.

The template uses manifest schema 1.17. It was not checked with the Teams
validator (Developer Portal, **Apps -> Import app** shows errors) before a
real upload.

## Channel messages permission

To receive **every** channel message (not only messages that @mention it),
the app needs the resource-specific consent (RSC) permission
**`ChannelMessage.Read.Group`**. It is already in the manifest template:

```json
"webApplicationInfo": { "id": "<BOT_APP_ID>", "resource": "https://RscBasedStoreApp" },
"authorization": { "permissions": { "resourceSpecific": [
  { "name": "ChannelMessage.Read.Group", "type": "Application" } ] } }
```

- **Who consents:** a **team owner** approves it when adding the app to the
  team. The tenant admin can allow or block team owners from giving this
  consent. After changing permissions in the manifest, the app must be
  updated or reinstalled in the team.
- Without it the bot only receives messages that @mention it; it still
  answers those.
- Teams does not deliver messages written by other bots, and the bot ignores
  bot messages anyway.

**Open question for IT:** Is RSC consent for `ChannelMessage.Read.Group`
allowed in the university tenant, who must approve it (team owner or tenant
admin), and does it cover the **private** test channel? The Microsoft
documentation does not say clearly whether private channels are included.
This must be confirmed before the private-channel test.

## Testing

### Automated tests

```bash
pytest backend/app/tests/api/test_teams_bot.py
```

Everything is local: test RSA keys sign Azure-style tokens, a fake channel
client records replies, the fake LLM and a stub retriever answer. No Colab,
no Azure, no network. The only secret used is the fake `test-fake-secret-9f3a`.
One test needs a `*_test` database (it checks the chat tables do not change)
and is skipped otherwise.

### Agents Playground (local, no Teams, no Azure)

The Microsoft 365 Agents Playground replaces the old Teams App Test Tool. It
runs on your machine and talks to the bot directly: no tunnel, no tenant, no
Azure registration.

1. In your local `.env` (never in staging or production):

   ```
   ENVIRONMENT=development
   TEAMS_BOT_ENABLED=true
   BOT_AUTH_DISABLED=true
   ```

2. Start the bot process ([step 3](#3-run-the-bot-process)), with port 3978
   reachable from where the Playground runs.
3. Install and start the Playground (Node.js required):

   ```bash
   npm install -g @microsoft/m365agentsplayground@0.2.32
   agentsplayground start --app-endpoint "http://localhost:3978/api/v1/teams/messages" --channel-id msteams
   ```

   (`teamsapptester` is the same command under its old name. Option names
   checked in the 0.2.32 package; the browser UI itself was not run.)

Limits of the Playground: no real Azure token (hence `BOT_AUTH_DISABLED`), no
manifest features (so no RSC permission check), no typing indicator, no real
Teams threads, and the default channel is `emulator`. It does not replace the
private-channel test. Its generated files (`.m365agentsplayground.yml`,
`.env.playground*`, `devTools/`, ...) are in `.gitignore`; do not commit them.

Set `BOT_AUTH_DISABLED=false` again when done.

### Private channel test (first real test)

Needs IT to allow uploading custom apps
([open question 1](teams_bot_hosting.md#open-questions-for-the-doctor-and-it)).
Test data only.

1. Colab running, the stack and the bot process running, tunnel up, Azure
   messaging endpoint set ([setup](#setup)).
2. Create a **private channel** in a test team. Only test accounts.
3. Upload the app package to the team (**Apps -> Manage your apps -> Upload
   an app**). A team owner accepts the `ChannelMessage.Read.Group` consent.
4. In the channel, post a question without @mention, one with @mention, an
   empty mention, a very long text, and a few questions quickly in a row.
   Check that each answer is in the same thread, has sources, and that the
   bot ignores its own messages, edits, deletions and reactions.
5. Stop Colab and ask again: the fallback must appear.
6. Personal chat: open the app's chat and ask a question.

## Fallback

When the LLM is off (`down`), rejects the key (`unauthorized`), errors,
errors mid-answer or is slower than `TEAMS_ANSWER_TIMEOUT_SECONDS`, the bot
sends one short fixed message, for example:

```
Sorry, the assistant cannot answer right now. The assistant is available during testing hours only.
Official guidelines: <TEAMS_GUIDELINES_URL>
```

It never contains a server URL, the LLM key, the status word or error text.
The health check is the same as `GET /api/v1/health/llm` (cached 10 s).

## Turning the bot off

- **Stop answering at once:** set `TEAMS_BOT_ENABLED=false` and restart the
  bot process. The route then returns `200 {"status": "disabled"}` and does
  nothing, so Teams does not retry. Or stop the bot process or the tunnel
  (Teams then gets errors and gives up).
- **Remove it from Teams:** remove the app from the channel's team (**Manage
  team -> Apps -> uninstall**) and from personal chats. This also ends the
  `ChannelMessage.Read.Group` consent for that team.
- **For good:** delete the client secret (or the whole Azure Bot resource).

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| App does not start: `BOT_AUTH_DISABLED=true is forbidden ...` | Playground setting left on outside development. | Set `BOT_AUTH_DISABLED=false`. |
| App does not start: `TEAMS_BOT_ENABLED=true needs BOT_APP_SECRET ...` | Missing credentials. | Fill the named settings in `.env`, or set `TEAMS_BOT_ENABLED=false`. |
| Every request gets `401`; log `teams auth rejected: reason=...` | Wrong `BOT_APP_ID` / `BOT_TENANT_ID`, or the request is not from Azure Bot Service. | Compare with the Azure Bot **Configuration** page. |
| `200 {"status": "disabled"}` | `TEAMS_BOT_ENABLED=false`. | Enable it and restart the bot process. |
| Azure "Test in Web Chat" fails, no bot log line | Tunnel down, endpoint URL wrong, or tunnel points at port 8000. | Check the tunnel targets port 3978 and the endpoint path. |
| Bot answers only when @mentioned in a channel | No RSC consent for `ChannelMessage.Read.Group`. | Update/reinstall the app; a team owner accepts the consent. Ask IT if it is blocked. |
| Every answer is the fallback | Colab off or key mismatch. | `curl http://localhost:8000/api/v1/health/llm` ([hosting doc, step 4](teams_bot_hosting.md#4-check)). |
| Log `teams turn failed: ... error=ClientResponseError` | The reply could not be sent to Teams (secret expired, wrong tenant). | Renew the client secret; check `BOT_TENANT_ID`. |
| Log `teams activity rejected: reason=service_url` | `serviceUrl` not a Microsoft host or not matching the token. | Expected for forged requests. Report if it happens for real Teams traffic. |
| "Please wait a moment" too often | Rate limits too low for the channel. | Raise `TEAMS_USER_RATE_LIMIT` / `TEAMS_GLOBAL_RATE_LIMIT`. |
| Duplicate answers | More than one bot worker or process. | Run exactly one bot process with `--workers 1`. |

## Not verified

- A real Teams test (custom app upload, private channel, RSC consent,
  Azure token from Azure Bot Service). It needs IT approval first.
- The Compose `docker compose run` command above and the manifest against
  the Teams validator.
- The Agents Playground was run headless (its `@microsoft/m365agentsplayground-cli`
  runtime) against the real bot process with authentication disabled: personal
  chat worked end to end (question, Arabic question, too long). Channel and
  group chat through the Playground were **not verified**: that tool did not
  send channel messages in our setup. Channel threading is covered by the
  automated tests through the SDK's reply path.
