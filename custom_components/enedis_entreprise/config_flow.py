"""Config flow for the Enedis Entreprise integration."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    EnedisAuthError,
    EnedisClient,
    EnedisConnectionError,
    EnedisError,
    EnedisForbiddenError,
    EnedisNoDataError,
    EnedisUnknownPointError,
)
from .const import CONF_CLIENT_ID, CONF_CLIENT_SECRET, CONF_PRM, DOMAIN, ENEDIS_TZ

_LOGGER = logging.getLogger(__name__)

_PRM_RE = re.compile(r"^\d{14}$")

_SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CLIENT_ID): str,
        vol.Required(CONF_CLIENT_SECRET): _SECRET,
    }
)


def _enedis_message(err: EnedisError) -> str:
    """Enedis's own answer, safe to show in a form error."""
    text = " ".join((err.detail or str(err)).split())
    # Braces would be read as translation placeholders by the frontend.
    text = text.replace("{", "(").replace("}", ")")
    if err.status:
        text = f"{err.status} : {text}"
    return text[:300] or "réponse vide"


async def _validate(
    hass: Any, client_id: str, client_secret: str, prm: str | None
) -> tuple[str | None, dict[str, str]]:
    """Return an error key and its placeholders, or (None, {}) when it works."""
    client = EnedisClient(async_get_clientsession(hass), client_id, client_secret)
    try:
        await client.async_get_token(force=True)
        if prm:
            today = datetime.now(ENEDIS_TZ).date()
            await client.async_get(
                "consommation_quotidienne", prm, today - timedelta(days=10), today
            )
    except EnedisNoDataError:
        return None, {}
    except EnedisAuthError:
        return "invalid_auth", {}
    except EnedisForbiddenError as err:
        return "forbidden", {"enedis_message": _enedis_message(err)}
    except EnedisConnectionError:
        return "cannot_connect", {}
    except EnedisUnknownPointError as err:
        _LOGGER.warning("Enedis does not know PRM %s for this application: %s", prm, err)
        return "unknown_prm", {"enedis_message": _enedis_message(err)}
    except EnedisError as err:
        _LOGGER.warning("Enedis test call failed: %s", err)
        return "api_error", {"enedis_message": _enedis_message(err)}
    return None, {}


class EnedisEntrepriseConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """First step: credentials and meter."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            prm = re.sub(r"\s", "", user_input[CONF_PRM])
            client_id = user_input[CONF_CLIENT_ID].strip()
            client_secret = user_input[CONF_CLIENT_SECRET].strip()
            if not _PRM_RE.match(prm):
                errors[CONF_PRM] = "invalid_prm"
            else:
                await self.async_set_unique_id(prm)
                self._abort_if_unique_id_configured()
                error, placeholders = await _validate(
                    self.hass, client_id, client_secret, prm
                )
                if error:
                    errors["base"] = error
                else:
                    return self.async_create_entry(
                        title=f"Enedis {prm}",
                        data={
                            CONF_PRM: prm,
                            CONF_CLIENT_ID: client_id,
                            CONF_CLIENT_SECRET: client_secret,
                        },
                    )

        schema = CREDENTIALS_SCHEMA.extend({vol.Required(CONF_PRM): str})
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Credentials were refused: ask for new ones."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new application credentials."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        placeholders: dict[str, str] = {}
        if user_input is not None:
            client_id = user_input[CONF_CLIENT_ID].strip()
            client_secret = user_input[CONF_CLIENT_SECRET].strip()
            error, placeholders = await _validate(
                self.hass, client_id, client_secret, entry.data[CONF_PRM]
            )
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_CLIENT_ID: client_id,
                        CONF_CLIENT_SECRET: client_secret,
                    },
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=CREDENTIALS_SCHEMA,
            errors=errors,
            description_placeholders={**placeholders, "prm": entry.data[CONF_PRM]},
        )
