"""HTTP endpoint trigger for automations."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HassJob, callback
from homeassistant.helpers import config_validation as cv

from . import DOMAIN
from .inbound import CONF_PATH, ENDPOINT_FIELDS, async_get_inbound

try:
    from homeassistant.helpers.trigger import Trigger
except ImportError:
    Trigger = None

if Trigger is None:
    TRIGGER_SCHEMA = cv.TRIGGER_BASE_SCHEMA.extend(
        {vol.Required("platform"): DOMAIN, **ENDPOINT_FIELDS}
    )

    async def async_attach_trigger(hass, config, action, trigger_info):
        job = HassJob(action)

        @callback
        def dispatch(payload):
            hass.async_run_hass_job(
                job,
                {
                    "trigger": {
                        **trigger_info["trigger_data"],
                        "platform": DOMAIN,
                        **payload,
                        "description": f"HTTP request to {config[CONF_PATH]}",
                    }
                },
            )

        return async_get_inbound(hass).async_register(config, dispatch)

else:
    import probatio

    OPTIONS_SCHEMA = vol.Schema(ENDPOINT_FIELDS)

    class HTTPRequestTrigger(Trigger):
        def __init__(self, hass, config):
            super().__init__(hass, config)
            self._options = config.options

        @classmethod
        async def async_validate_config(cls, hass, config):
            if config.keys() - {"options"}:
                raise probatio.Invalid("HTTP request trigger only accepts options")
            try:
                return {"options": OPTIONS_SCHEMA(config.get("options", {}))}
            except vol.Invalid as err:
                raise probatio.Invalid(str(err), path=err.path) from err

        async def async_attach_runner(self, run_action, did_not_trigger=None):
            description = f"HTTP request to {self._options[CONF_PATH]}"

            @callback
            def dispatch(payload):
                run_action(payload, description)

            return async_get_inbound(self._hass).async_register(self._options, dispatch)

    async def async_get_triggers(hass):
        return {"request_received": HTTPRequestTrigger}
