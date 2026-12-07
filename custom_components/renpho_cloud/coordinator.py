"""Polls the Renpho cloud for the latest measurement."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import RenphoAuthError, RenphoClient, RenphoConnectionError, RenphoError
from .const import (
    CONF_POLL_MINUTES,
    CONF_TOKEN,
    CONF_USER_ID,
    DEFAULT_POLL_MINUTES,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

type RenphoConfigEntry = ConfigEntry[RenphoCoordinator]


class RenphoCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any] | None]]):
    """Newest raw measurement per person, keyed by Renpho user id.

    The owner and each family member get an entry; None before their first weigh-in.
    """

    config_entry: RenphoConfigEntry

    def __init__(self, hass: HomeAssistant, entry: RenphoConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                minutes=entry.options.get(CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES)
            ),
        )
        self.client = RenphoClient(
            async_get_clientsession(hass),
            entry.data[CONF_EMAIL],
            entry.data[CONF_PASSWORD],
            entry.data.get(CONF_TOKEN),
            entry.data.get(CONF_USER_ID),
        )
        self.family: dict[str, str] = {}  # family member user id -> name

    async def _async_update_data(self) -> dict[str, dict[str, Any] | None]:
        try:
            await self._refresh_family()
            data = await self.client.latest_measurements(self.family)
        except RenphoAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except RenphoError as err:
            raise UpdateFailed(str(err)) from err
        self._save_token()
        return data

    async def _refresh_family(self) -> None:
        try:
            self.family = await self.client.family()
        except (RenphoAuthError, RenphoConnectionError):
            raise
        except RenphoError as err:
            # Keep the last known members so their sensors keep updating.
            _LOGGER.debug("Could not read family members: %s", err)

    def _save_token(self) -> None:
        """Keep the session token so a restart does not log in again."""
        saved = {CONF_TOKEN: self.client.token, CONF_USER_ID: self.client.user_id}
        if any(self.config_entry.data.get(k) != v for k, v in saved.items()):
            self.hass.config_entries.async_update_entry(
                self.config_entry, data={**self.config_entry.data, **saved}
            )
