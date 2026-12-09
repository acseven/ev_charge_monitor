"""Admin gate for the edit actions and the phone notification actions (plan v0.3, section 3.2)."""

from __future__ import annotations

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized

from .const import DOMAIN


async def _is_admin(hass: HomeAssistant, user_id: str) -> bool:
    user = await hass.auth.async_get_user(user_id)
    return user is not None and user.is_admin


async def require_admin(hass: HomeAssistant, context: Context | None) -> None:
    """Allow a call without a user id (automation, script, system) or from an administrator.

    Any other user id (not an administrator, or unknown) raises ``Unauthorized``. An entity passes
    its ``_context`` (set by the entity action call; ``None`` when no call set it). The websocket
    API sends it as the error code ``unauthorized``; the UI shows ``exceptions.admin_required``.
    """
    if context is None or context.user_id is None or await _is_admin(hass, context.user_id):
        return
    err = Unauthorized(context=context)
    err.translation_domain, err.translation_key = DOMAIN, "admin_required"
    raise err


async def event_from_admin(hass: HomeAssistant, context: Context) -> bool:
    """A phone action event: only from an administrator. No user id is refused (fail closed)."""
    return context.user_id is not None and await _is_admin(hass, context.user_id)
