"""Guided config and options flow for the QianNiao LAN-direct integration."""
from __future__ import annotations

import socket
import struct
import time

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from . import (
    DEFAULT_WEBDAV_FOLDER,
    DOMAIN,
    F1_30,
    F1_41,
    F1_42,
    F1_D0,
    MAGIC,
    _login_payload,
    discover_cameras,
)


def verify_login(host: str, password: str) -> tuple[bool, str]:
    """Verify device password over LAN PPCS; return (ok, did)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", 0))
    s.settimeout(0.25)
    peer = None
    did = ""
    raw_did = b""
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and peer is None:
        try:
            s.sendto(F1_30, (host.rsplit(".", 1)[0] + ".255", 32108))
        except OSError:
            pass
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            try:
                d, a = s.recvfrom(2048)
            except socket.timeout:
                break
            if d[:2] == F1_41 and a[0] == host:
                peer = (a[0], a[1])
                raw_did = d[4:24]
                did = raw_did.decode("ascii", errors="ignore").strip("\x00 ")
                break
    if peer is None:
        s.close()
        return False, ""
    s.sendto(F1_42 + raw_did, peer)
    tx = 0
    body = (
        bytes([0xD1, 0])
        + struct.pack(">H", tx)
        + struct.pack("<IIIIII", MAGIC, 72, 0x0010, 0, 0, 0)
        + _login_payload(password)
    )
    time.sleep(0.25)
    s.sendto(F1_D0 + struct.pack(">H", len(body)) + body, peer)
    deadline = time.monotonic() + 2.5
    ok = False
    while time.monotonic() < deadline:
        try:
            r, _ = s.recvfrom(65536)
        except socket.timeout:
            continue
        if r[:2] != F1_D0:
            continue
        ln = struct.unpack(">H", r[2:4])[0]
        p = r[8:4 + ln]
        if len(p) >= 24 and p[:4] == struct.pack("<I", MAGIC):
            plen, cid = struct.unpack_from("<II", p, 4)
            cp = p[24:24 + plen]
            if cid == 0x0010 and len(cp) >= 4:
                ok = struct.unpack_from("<I", cp, 0)[0] == 0
                break
    s.close()
    return ok, did


def _test_webdav(url: str, user: str, password: str, verify_ssl: bool) -> None:
    from .webdav_backup import WebDAVClient

    WebDAVClient(url, user, password, verify_ssl=verify_ssl, timeout=10).test()


def _webdav_schema(current: dict | None = None):
    cur = current or {}
    return vol.Schema(
        {
            vol.Required("webdav_url", default=cur.get("webdav_url", "")): str,
            vol.Required("webdav_user", default=cur.get("webdav_user", "")): str,
            vol.Required("webdav_password", default=cur.get("webdav_password", "")): str,
            vol.Optional("webdav_folder", default=cur.get("webdav_folder", DEFAULT_WEBDAV_FOLDER)): str,
            vol.Optional("segment_seconds", default=cur.get("segment_seconds", 30)): vol.All(
                vol.Coerce(int), vol.Range(min=5, max=600)
            ),
            vol.Optional("retention_days", default=cur.get("retention_days", 7)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=365)
            ),
            vol.Optional("verify_ssl", default=cur.get("verify_ssl", False)): bool,
            vol.Optional("backup_enabled", default=cur.get("backup_enabled", True)): bool,
        }
    )


class QianNiaoConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._host = ""
        self._did = ""
        self._password = ""

    async def async_step_user(self, user_input=None) -> FlowResult:
        return await self.async_step_intro()

    async def async_step_intro(self, user_input=None) -> FlowResult:
        """Explain how to obtain IP, DID and device password before setup."""
        if user_input is not None:
            if user_input.get("action") == "scan":
                return await self.async_step_discover()
            return await self.async_step_manual()
        return self.async_show_form(
            step_id="intro",
            data_schema=vol.Schema(
                {
                    vol.Required("action", default="scan"): vol.In(
                        {
                            "scan": "自动扫描局域网（推荐，自动获取 IP 与 DID）",
                            "manual": "手动填写 IP、DID 与密码",
                        }
                    )
                }
            ),
        )

    async def async_step_discover(self, user_input=None) -> FlowResult:
        """Discover cameras on the LAN and auto-fill IP + DID."""
        errors = {}
        devices = await self.hass.async_add_executor_job(discover_cameras, 2.5)
        if user_input is not None and devices:
            host, did = str(user_input["device"]).split("|", 1)
            password = str(user_input["password"]).strip()
            ok, _ = await self.hass.async_add_executor_job(verify_login, host, password)
            if not ok:
                errors["password"] = "invalid_auth"
            else:
                await self.async_set_unique_id(f"{DOMAIN}_{host}")
                self._abort_if_unique_id_configured()
                self._host, self._did, self._password = host, did, password
                if user_input.get("configure_webdav"):
                    return await self.async_step_webdav_setup()
                return self._create_entry({})
        if not devices:
            return self.async_show_form(
                step_id="discover",
                errors={"base": "no_devices"},
                data_schema=vol.Schema({vol.Optional("retry", default=True): bool}),
                description_placeholders={"count": "0"},
            )
        options = {f"{d['ip']}  (DID: {d['did']})": f"{d['ip']}|{d['did']}" for d in devices}
        return self.async_show_form(
            step_id="discover",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("device"): vol.In(options),
                    vol.Required("password"): str,
                    vol.Optional("configure_webdav", default=False): bool,
                }
            ),
            description_placeholders={"count": str(len(devices))},
        )

    async def async_step_manual(self, user_input=None) -> FlowResult:
        errors = {}
        if user_input is not None:
            host = str(user_input["host"]).strip()
            did = str(user_input.get("did", "")).strip()
            password = str(user_input["password"]).strip()
            ok, found_did = await self.hass.async_add_executor_job(verify_login, host, password)
            if not ok:
                errors["password"] = "invalid_auth"
            else:
                await self.async_set_unique_id(f"{DOMAIN}_{host}")
                self._abort_if_unique_id_configured()
                self._host, self._did, self._password = host, did or found_did, password
                if user_input.get("configure_webdav"):
                    return await self.async_step_webdav_setup()
                return self._create_entry({})
        return self.async_show_form(
            step_id="manual",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("host"): str,
                    vol.Optional("did", default=""): str,
                    vol.Required("password"): str,
                    vol.Optional("configure_webdav", default=False): bool,
                }
            ),
        )

    async def async_step_webdav_setup(self, user_input=None) -> FlowResult:
        if user_input is not None:
            return self._create_entry(dict(user_input))
        return self.async_show_form(step_id="webdav_setup", data_schema=_webdav_schema())

    def _create_entry(self, extra: dict) -> FlowResult:
        data = {
            "host": self._host,
            "did": self._did,
            "password": self._password,
            **extra,
        }
        return self.async_create_entry(title=f"千鸟物联摄像头 ({self._host})", data=data)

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


WEBDAV_KEYS = (
    "webdav_url", "webdav_user", "webdav_password", "webdav_folder",
    "segment_seconds", "retention_days", "verify_ssl", "backup_enabled",
)


class QianNiaoOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, entry):
        self._entry = entry
        self._device = {}

    def _current(self) -> dict:
        return {**self._entry.data, **self._entry.options}

    def _current_webdav(self) -> dict:
        cur = self._current()
        return {k: cur[k] for k in WEBDAV_KEYS if k in cur}

    async def async_step_init(self, user_input=None) -> FlowResult:
        if user_input is not None:
            self._device = {
                "host": str(user_input["host"]).strip(),
                "did": str(user_input.get("did", "")).strip(),
                "password": str(user_input["password"]),
            }
            if user_input.get("edit_webdav"):
                return await self.async_step_webdav()
            return self.async_create_entry(title="", data={**self._device, **self._current_webdav()})
        cur = self._current()
        schema = vol.Schema(
            {
                vol.Required("host", default=cur.get("host", "")): str,
                vol.Optional("did", default=cur.get("did", "")): str,
                vol.Required("password", default=cur.get("password", "")): str,
                vol.Optional("edit_webdav", default=False): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_webdav(self, user_input=None) -> FlowResult:
        errors = {}
        if user_input is not None:
            if user_input.get("webdav_url") and user_input.get("backup_enabled"):
                try:
                    await self.hass.async_add_executor_job(
                        _test_webdav,
                        str(user_input["webdav_url"]),
                        str(user_input["webdav_user"]),
                        str(user_input["webdav_password"]),
                        bool(user_input.get("verify_ssl", False)),
                    )
                except Exception:  # noqa: BLE001
                    errors["base"] = "webdav_error"
            if not errors:
                return self.async_create_entry(title="", data={**self._device, **dict(user_input)})
        return self.async_show_form(
            step_id="webdav",
            errors=errors,
            data_schema=_webdav_schema(self._current_webdav()),
        )
