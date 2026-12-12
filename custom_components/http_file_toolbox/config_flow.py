from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import DOMAIN
from .inbound import CONF_LISTEN_HOST, CONF_PORT, DEFAULT_LISTEN_HOST
from .tls import CONF_CERTIFICATE_DIR, CONF_LETS_ENCRYPT, DEFAULT_CERTIFICATE_DIR


def _server_schema(settings):
    port_options = {}
    if CONF_PORT in settings:
        port_options["description"] = {"suggested_value": settings[CONF_PORT]}
    return vol.Schema(
        {
            vol.Optional(CONF_PORT, **port_options): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=65535, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                CONF_LISTEN_HOST,
                default=settings.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_LETS_ENCRYPT, default=settings.get(CONF_LETS_ENCRYPT, False)
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_CERTIFICATE_DIR,
                default=settings.get(CONF_CERTIFICATE_DIR, DEFAULT_CERTIFICATE_DIR),
            ): selector.TextSelector(),
        }
    )


def _server_settings(user_input):
    settings = dict(user_input)
    if CONF_PORT in settings:
        settings[CONF_PORT] = int(settings[CONF_PORT])
    settings[CONF_LISTEN_HOST] = settings[CONF_LISTEN_HOST].strip() or DEFAULT_LISTEN_HOST
    settings[CONF_CERTIFICATE_DIR] = (
        settings.get(CONF_CERTIFICATE_DIR, "").strip() or DEFAULT_CERTIFICATE_DIR
    )
    return settings


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is not None:
            return self.async_create_entry(
                title="HTTP File Toolbox", data=_server_settings(user_input)
            )

        return self.async_show_form(step_id="user", data_schema=_server_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return ServerOptionsFlow()


class ServerOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            entries = self.hass.config_entries
            if entries.async_update_entry(
                self.config_entry, options=_server_settings(user_input)
            ):
                entries.async_schedule_reload(self.config_entry.entry_id)
            return self.async_create_entry(title="", data=None)

        settings = self.config_entry.options or self.config_entry.data
        return self.async_show_form(step_id="init", data_schema=_server_schema(settings))
