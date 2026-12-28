"""Config and options flow for the QianNiao LAN-direct integration."""
from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from . import DOMAIN

STEP_SCHEMA = vol.Schema(
    {
        vol.Required("host"): str,
        vol.Optional("did", default=""): str,
        vol.Required("password"): str,
    }
)


class QianNiaoConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None) -> FlowResult:
        errors = {}
        if user_input is not None:
            host = str(user_input["host"]).strip()
            did = str(user_input.get("did", "")).strip()
            password = str(user_input["password"])
            await self.async_set_unique_id(f"{DOMAIN}_{host}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"千鸟物联摄像头 ({host})",
                data={"host": host, "did": did, "password": password},
            )
        return self.async_show_form(step_id="user", data_schema=STEP_SCHEMA, errors=errors)

    async def async_step_import(self, user_input) -> FlowResult:
        host = str(user_input["host"]).strip()
        await self.async_set_unique_id(f"{DOMAIN}_{host}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"千鸟物联摄像头 ({host})",
            data={
                "host": host,
                "did": str(user_input.get("did", "")).strip(),
                "password": str(user_input["password"]),
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return QianNiaoOptionsFlow(config_entry)


class QianNiaoOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, entry):
        self._entry = entry

    async def async_step_init(self, user_input=None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    "host": str(user_input["host"]).strip(),
                    "did": str(user_input.get("did", "")).strip(),
                    "password": str(user_input["password"]),
                },
            )
        current = {**self._entry.data, **self._entry.options}
        schema = vol.Schema(
            {
                vol.Required("host", default=current.get("host", "")): str,
                vol.Optional("did", default=current.get("did", "")): str,
                vol.Required("password", default=current.get("password", "")): str,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
