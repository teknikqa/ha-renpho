"""Diagnostics download: each person's newest raw record, account details removed."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .coordinator import RenphoConfigEntry

# shortcut: ids are redacted by key name; add any other identifying field seen in a record.
_REDACT = {
    CONF_EMAIL,
    CONF_PASSWORD,
    "token",
    "user_id",
    "userId",
    "id",
    "uid",
    "bUserId",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: RenphoConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(dict(entry.data), _REDACT),
        "last_update_success": coordinator.last_update_success,
        "family_members": len(coordinator.family),
        # A list, not a dict: the keys would be user ids.
        "latest_records": [
            async_redact_data(record or {}, _REDACT)
            for record in (coordinator.data or {}).values()
        ],
    }
