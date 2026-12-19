"""Wires the Teams bot to the Microsoft 365 Agents SDK (Task 7.16).

Request flow for ``POST /api/v1/teams/messages``:

1. Verify the Azure Bot Service token (``JwtTokenValidator``); anything
   unsigned or invalid gets 401 and nothing else happens. Only with
   ``ENVIRONMENT=development`` and ``BOT_AUTH_DISABLED=true`` (local Agents
   Playground) is the check skipped.
2. Parse the activity and apply the cheap rules synchronously: ignored
   activities, duplicate deliveries, empty, too long, rate limits.
3. Run the SDK turn (``CloudAdapter.process_activity``) in a background task
   and answer 202 at once. Teams retries any activity not acknowledged within
   15 seconds, and an LLM answer can take longer than that.

The SDK's default ``on_turn_error`` sends ``"Exception caught : <error>"`` to
the user; it is replaced by a handler that logs only the exception type.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from urllib.parse import urlsplit
from typing import Any, Callable, Optional, Set

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from microsoft_agents.activity import Activity
from microsoft_agents.activity.config import load_configuration_from_env
from microsoft_agents.authentication.msal import MsalConnectionManager
from microsoft_agents.hosting.core import (
    ChannelServiceClientFactoryBase,
    ClaimsIdentity,
    JwtTokenValidator,
    OutboundHostValidator,
    RestChannelServiceClientFactory,
    TurnContext,
)
from microsoft_agents.hosting.fastapi import CloudAdapter
from starlette.requests import Request as StarletteRequest

from app.core.config import Settings
from app.core.errors import AppError
from app.llm.factory import get_llm_client
from app.llm.health import current_llm_status
from app.services.chat.defaults import (
    get_context_retriever,
    get_intent_router,
    get_prompt_builder,
)
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import ChatOrchestrator
from app.services.reranker import get_reranker
from app.services.teams_bot.answer import (
    AnswerService,
    InternshipsOnlyRouter,
    NullChatRepository,
)
from app.services.teams_bot.bot import Question, ReplyPlan, TeamsBot
from app.services.teams_bot.limits import (
    ActivityDedup,
    SlidingWindowLimiter,
    UserKeyHasher,
)
from app.services.teams_bot.policy import (
    FixedReply,
    help_message,
    ignore_reason,
    question_text,
    rate_limited_message,
    reply_language,
    too_long_message,
)

logger = logging.getLogger("smartcampus.teams")

DISABLED_BODY = {"status": "disabled"}
_BEARER = "bearer "

# The SDK and MSAL log activity payloads, URLs and token details at DEBUG.
# Keep their warnings and errors only, like httpx in app.main.
for _noisy in ("microsoft_agents", "msal"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)


class TeamsUnauthorizedError(AppError):
    """401 for a missing, unsigned, expired or wrong-audience token."""

    status_code = 401
    code = "unauthorized"
    message = "Unauthorized."


class TeamsBadRequestError(AppError):
    status_code = 400
    code = "invalid_activity"
    message = "The request body is not a valid activity."


class _NoCredentials:
    """Connection manager for the Playground mode: no credentials exist.

    With anonymous claims the SDK uses its anonymous token provider and never
    asks for a connection; if it ever did, this fails loudly instead of
    sending an unauthenticated request somewhere unexpected.
    """

    def _refuse(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Teams bot credentials are not configured")

    get_connection = _refuse
    get_default_connection = _refuse
    get_token_provider = _refuse
    get_token_provider_from_activity = _refuse
    get_default_connection_configuration = _refuse


def sdk_configuration(app_settings: Settings) -> Any:
    """SDK ``Configuration`` for the single-tenant Azure Bot (client secret).

    Built from our settings only; the SDK never reads the process environment.
    """
    prefix = "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__"
    return load_configuration_from_env(
        {
            prefix + "AUTHTYPE": "ClientSecret",
            prefix + "CLIENTID": app_settings.BOT_APP_ID,
            prefix + "CLIENTSECRET": app_settings.BOT_APP_SECRET.get_secret_value(),
            prefix + "TENANTID": app_settings.BOT_TENANT_ID,
            # Opt-in SDK check: accept only the Bot Framework issuer and this
            # tenant's Entra issuers.
            prefix + "VALIDATEISSUER": "true",
        }
    )


def app_orchestrator_factory(app: FastAPI) -> Callable[[], ChatOrchestrator]:
    """Build the chat orchestrator from ``app.state``, as ``POST /chat`` does.

    Same router (pinned to ``internships``), retriever, prompt builder and LLM
    client; the repository stores nothing.
    """

    def factory() -> ChatOrchestrator:
        request = StarletteRequest({"type": "http", "app": app, "headers": []})
        reranker = getattr(app.state, "reranker", None) or get_reranker()
        return DefaultChatOrchestrator(
            router=InternshipsOnlyRouter(get_intent_router(request)),
            retriever=get_context_retriever(request, reranker),
            prompt_builder=get_prompt_builder(),
            llm_client=get_llm_client(request),
            repository=NullChatRepository(),
        )

    return factory


class TeamsBotRuntime:
    """One per app: the SDK adapter, the bot and the in-memory guards."""

    def __init__(
        self,
        *,
        app_settings: Settings,
        adapter: CloudAdapter,
        bot: TeamsBot,
        token_validator: Optional[JwtTokenValidator],
        host_validator: OutboundHostValidator,
        limiter: SlidingWindowLimiter,
        dedup: ActivityDedup,
        hasher: UserKeyHasher,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = app_settings
        self.adapter = adapter
        self.bot = bot
        self._token_validator = token_validator
        self._host_validator = host_validator
        self._limiter = limiter
        self._dedup = dedup
        self._hash = hasher
        self._clock = clock
        self._tasks: Set["asyncio.Task[None]"] = set()
        adapter.on_turn_error = self._on_turn_error

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #
    @classmethod
    def build(
        cls,
        app_settings: Settings,
        *,
        answer_service: AnswerService,
        channel_client_factory: Optional[ChannelServiceClientFactoryBase] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> "TeamsBotRuntime":
        auth_disabled = app_settings.BOT_AUTH_DISABLED
        if auth_disabled and app_settings.ENVIRONMENT != "development":
            # Settings already refuse this; kept as a second lock.
            raise RuntimeError("BOT_AUTH_DISABLED is only allowed in development")

        token_validator: Optional[JwtTokenValidator]
        if auth_disabled:
            # Playground runs on localhost; no outbound host restriction.
            host_validator = OutboundHostValidator(enabled=False)
            token_validator = None
            factory = channel_client_factory or RestChannelServiceClientFactory(
                _NoCredentials(),
                validator=host_validator,
            )
            adapter = CloudAdapter(
                channel_service_client_factory=factory, host_validator=host_validator
            )
        else:
            # Replies (with our bot token) may only go to Microsoft hosts.
            host_validator = OutboundHostValidator(
                enabled=True, include_default_microsoft_hosts=True
            )
            config = sdk_configuration(app_settings)
            token_validator = JwtTokenValidator(config)
            if channel_client_factory is not None:
                adapter = CloudAdapter(
                    channel_service_client_factory=channel_client_factory,
                    host_validator=host_validator,
                )
            else:
                adapter = CloudAdapter(
                    connection_manager=MsalConnectionManager(config=config),
                    host_validator=host_validator,
                )

        bot = TeamsBot(
            answer_service=answer_service,
            ack_after_seconds=app_settings.TEAMS_ACK_AFTER_SECONDS,
            service_hours_text=app_settings.TEAMS_SERVICE_HOURS_TEXT,
            guidelines_url=app_settings.TEAMS_GUIDELINES_URL,
        )
        return cls(
            app_settings=app_settings,
            adapter=adapter,
            bot=bot,
            token_validator=token_validator,
            host_validator=host_validator,
            limiter=SlidingWindowLimiter(
                per_user=app_settings.TEAMS_USER_RATE_LIMIT,
                global_limit=app_settings.TEAMS_GLOBAL_RATE_LIMIT,
                window_seconds=app_settings.TEAMS_RATE_WINDOW_SECONDS,
                clock=clock,
            ),
            dedup=ActivityDedup(clock=clock),
            hasher=UserKeyHasher(),
            clock=clock,
        )

    @classmethod
    def for_app(cls, app: FastAPI, app_settings: Settings) -> "TeamsBotRuntime":
        """Production wiring from the running app's state."""

        async def health() -> Any:
            return await current_llm_status(
                getattr(app.state, "llm_client", None),
                getattr(app.state, "llm_health_cache", None),
            )

        answers = AnswerService(
            orchestrator_factory=app_orchestrator_factory(app),
            health_check=health,
            answer_timeout_seconds=app_settings.TEAMS_ANSWER_TIMEOUT_SECONDS,
            health_wait_seconds=app_settings.TEAMS_HEALTH_WAIT_SECONDS,
        )
        return cls.build(app_settings, answer_service=answers)

    # ------------------------------------------------------------------ #
    # Request handling
    # ------------------------------------------------------------------ #
    async def _authenticate(self, request: Request) -> ClaimsIdentity:
        if self._token_validator is None:
            return ClaimsIdentity()  # anonymous: Playground mode only
        header = request.headers.get("authorization", "")
        if not header.lower().startswith(_BEARER):
            raise TeamsUnauthorizedError()
        token = header[len(_BEARER) :].strip()
        if not token:
            raise TeamsUnauthorizedError()
        try:
            return await self._token_validator.validate_token(token)
        except Exception as exc:  # noqa: BLE001 - every failure is a plain 401
            logger.info("teams auth rejected: reason=%s", type(exc).__name__)
            raise TeamsUnauthorizedError() from None

    def _service_url_allowed(self, claims: ClaimsIdentity, activity: Activity) -> bool:
        url = activity.service_url or ""
        if not url:
            return False
        if self._host_validator.enabled and not self._host_validator.is_allowed(url):
            return False
        claimed = claims.get_claim_value("serviceurl")
        if claimed:
            # Same check as the SDK's HTTP adapter: scheme, host and port.
            a, b = urlsplit(claimed), urlsplit(url)
            if (a.scheme.lower(), a.netloc.lower()) != (
                b.scheme.lower(),
                b.netloc.lower(),
            ):
                return False
        return True

    async def handle(self, request: Request) -> Response:
        """Authenticate, triage and schedule one incoming activity."""
        received_at = self._clock()
        request_id = uuid.uuid4().hex[:12]
        claims = await self._authenticate(request)
        try:
            activity = Activity.model_validate(await request.json())
        except Exception:  # noqa: BLE001 - body text is never echoed
            raise TeamsBadRequestError() from None

        reason = ignore_reason(activity)
        if reason is not None:
            logger.info(
                "teams activity ignored: request_id=%s reason=%s", request_id, reason
            )
            return Response(status_code=202)
        if not self._service_url_allowed(claims, activity):
            logger.warning(
                "teams activity rejected: request_id=%s reason=service_url", request_id
            )
            raise TeamsUnauthorizedError()
        assert activity.conversation is not None  # checked by ignore_reason
        if activity.id and not self._dedup.first_time(
            f"{activity.conversation.id}|{activity.id}"
        ):
            logger.info(
                "teams activity ignored: request_id=%s reason=duplicate", request_id
            )
            return Response(status_code=202)

        plan = self._plan(activity)
        self._spawn(claims, activity, plan, request_id, received_at)
        return Response(status_code=202)

    def _plan(self, activity: Activity) -> ReplyPlan:
        text = question_text(activity)
        language = reply_language(text)
        if not text:
            return FixedReply("help", help_message(language))
        limit = self._settings.TEAMS_MAX_QUESTION_CHARS
        if len(text) > limit:
            return FixedReply("too_long", too_long_message(limit, language))
        sender = activity.from_property
        assert sender is not None  # checked by ignore_reason
        user_key = self._hash(sender.aad_object_id or sender.id)
        decision = self._limiter.check(user_key)
        if decision != "ok":
            return FixedReply(f"rate_{decision}", rate_limited_message(language))
        return Question(text=text, language=language)

    def _spawn(
        self,
        claims: ClaimsIdentity,
        activity: Activity,
        plan: ReplyPlan,
        request_id: str,
        received_at: float,
    ) -> None:
        async def callback(context: TurnContext) -> None:
            await self.bot.respond(
                context, plan, request_id=request_id, received_at=received_at
            )

        async def run() -> None:
            try:
                await self.adapter.process_activity(claims, activity, callback)
            except Exception as exc:  # noqa: BLE001 - only the type is logged
                logger.warning(
                    "teams turn failed: request_id=%s error=%s",
                    request_id,
                    type(exc).__name__,
                )

        task = asyncio.create_task(run(), name=f"teams-turn-{request_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _on_turn_error(self, context: TurnContext, error: Exception) -> None:
        """Replaces the SDK default, which would send the exception text to Teams."""
        _ = context
        logger.warning("teams turn error: error=%s", type(error).__name__)

    async def drain(self, timeout: Optional[float] = None) -> None:
        """Wait for running turns (tests and shutdown)."""
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=timeout)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


def disabled_response() -> JSONResponse:
    """Fixed reply while ``TEAMS_BOT_ENABLED=false``; no other work is done."""
    return JSONResponse(status_code=200, content=DISABLED_BODY)
