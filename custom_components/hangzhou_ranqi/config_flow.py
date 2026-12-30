"""Config flow for Hangzhou Ranqi."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    HangzhouRanqiAuthError,
    HangzhouRanqiClient,
    HangzhouRanqiError,
    normalize_logged_in_user,
)
from .const import (
    CONF_ADDRESS,
    CONF_BACKFILL_DAYS,
    CONF_LOGGED_IN_USER,
    CONF_USER_NUMBER,
    DEFAULT_BACKFILL_DAYS,
    DOMAIN,
    MAX_BACKFILL_DAYS,
    MIN_BACKFILL_DAYS,
)


class HangzhouRanqiConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hangzhou Ranqi."""

    VERSION = 1

    async def _async_validate_credentials(
        self,
        user_number: str,
        address: str,
        logged_in_user: str,
    ) -> dict[str, str]:
        """Validate credentials against the API and return form errors."""
        client = HangzhouRanqiClient(
            async_get_clientsession(self.hass),
            user_number,
            address,
            logged_in_user=logged_in_user,
        )
        try:
            await client.async_validate()
        except HangzhouRanqiAuthError:
            return {"base": "invalid_auth"}
        except HangzhouRanqiError:
            return {"base": "cannot_connect"}
        return {}

    def _get_context_entry(self) -> config_entries.ConfigEntry | None:
        """Return the config entry referenced by the current flow context."""
        entry_id = self.context.get("entry_id")
        if not entry_id:
            return None
        return self.hass.config_entries.async_get_entry(entry_id)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            user_number = user_input[CONF_USER_NUMBER].strip()
            address = user_input[CONF_ADDRESS].strip()
            logged_in_user = normalize_logged_in_user(user_input[CONF_LOGGED_IN_USER])
            backfill_days = int(user_input.get(CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS))

            errors = await self._async_validate_credentials(
                user_number,
                address,
                logged_in_user,
            )
            if not errors:
                await self.async_set_unique_id(user_number)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"杭州燃气 {address}",
                    data={
                        CONF_USER_NUMBER: user_number,
                        CONF_ADDRESS: address,
                        CONF_LOGGED_IN_USER: logged_in_user,
                        CONF_BACKFILL_DAYS: backfill_days,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USER_NUMBER): str,
                    vol.Required(CONF_ADDRESS): str,
                    vol.Required(CONF_LOGGED_IN_USER): str,
                    vol.Required(
                        CONF_BACKFILL_DAYS,
                        default=DEFAULT_BACKFILL_DAYS,
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=MIN_BACKFILL_DAYS, max=MAX_BACKFILL_DAYS),
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Handle reauthentication when the cookie is missing or expired."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Prompt the user to enter a fresh logged_in_user cookie."""
        entry = self._get_context_entry()
        if entry is None:
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}
        user_number = entry.data[CONF_USER_NUMBER]
        address = entry.data[CONF_ADDRESS]

        if user_input is not None:
            logged_in_user = normalize_logged_in_user(user_input[CONF_LOGGED_IN_USER])
            errors = await self._async_validate_credentials(
                user_number,
                address,
                logged_in_user,
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    data={
                        **entry.data,
                        CONF_LOGGED_IN_USER: logged_in_user,
                    },
                    reason="reauth_successful",
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_LOGGED_IN_USER): str}),
            description_placeholders={"user_number": user_number},
            errors=errors,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle reconfiguration of address and logged_in_user cookie."""
        entry = self._get_context_entry()
        if entry is None:
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}
        user_number = entry.data[CONF_USER_NUMBER]
        current_address = entry.data[CONF_ADDRESS]
        current_cookie = entry.data.get(CONF_LOGGED_IN_USER, "")
        current_backfill_days = int(entry.data.get(CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS))

        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip()
            logged_in_user = normalize_logged_in_user(user_input[CONF_LOGGED_IN_USER])
            backfill_days = int(user_input.get(CONF_BACKFILL_DAYS, current_backfill_days))
            errors = await self._async_validate_credentials(
                user_number,
                address,
                logged_in_user,
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    title=f"杭州燃气 {address}",
                    data={
                        **entry.data,
                        CONF_ADDRESS: address,
                        CONF_LOGGED_IN_USER: logged_in_user,
                        CONF_BACKFILL_DAYS: backfill_days,
                    },
                    reason="reconfigure_successful",
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS, default=current_address): str,
                    vol.Required(CONF_LOGGED_IN_USER, default=current_cookie): str,
                    vol.Required(
                        CONF_BACKFILL_DAYS,
                        default=current_backfill_days,
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=MIN_BACKFILL_DAYS, max=MAX_BACKFILL_DAYS),
                    ),
                }
            ),
            description_placeholders={"user_number": user_number},
            errors=errors,
        )
