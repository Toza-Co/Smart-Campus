"""Microsoft Teams bot messaging endpoint: ``POST /api/v1/teams/messages`` (Task 7.16).

Azure Bot Service posts every Teams activity here. The route verifies the
Azure token, then hands the activity to :class:`TeamsBotRuntime`, which
answers internship and regulation questions without storing anything.

Run it on its own with ``app.teams_main:app``: the public tunnel must point
at that bot-only process, never at the main API. See ``docs/teams_bot.md``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.config import settings
from app.services.teams_bot.runtime import TeamsBotRuntime, disabled_response

router = APIRouter(tags=["teams"])


def get_teams_runtime(request: Request) -> TeamsBotRuntime:
    """The app's bot runtime, built on first use (only while enabled)."""
    state = request.app.state
    runtime: TeamsBotRuntime | None = getattr(state, "teams_bot_runtime", None)
    if runtime is None:
        runtime = TeamsBotRuntime.for_app(request.app, settings)
        state.teams_bot_runtime = runtime
    return runtime


@router.post(
    "/teams/messages",
    summary="Microsoft Teams bot messaging endpoint (Azure Bot Service)",
    status_code=202,
    responses={
        200: {"description": "Bot disabled (`TEAMS_BOT_ENABLED=false`); nothing done."},
        202: {
            "description": "Activity accepted; any reply is sent to Teams separately."
        },
        400: {"description": "Body is not a valid activity (`invalid_activity`)."},
        401: {
            "description": "Missing or invalid Azure Bot Service token (`unauthorized`)."
        },
    },
)
async def teams_messages(request: Request) -> Response:
    """Receive one Teams activity. The reply is sent in a background turn."""
    if not settings.TEAMS_BOT_ENABLED:
        return disabled_response()
    return await get_teams_runtime(request).handle(request)
