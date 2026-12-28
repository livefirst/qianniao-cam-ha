"""PTZ button entities for the QianNiao LAN-direct integration."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DEVICE_INFO, DOMAIN, CameraHub

BUTTONS = [
    ("up", "云台上"),
    ("down", "云台下"),
    ("left", "云台左"),
    ("right", "云台右"),
    ("stop", "云台停止"),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    hub: CameraHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([QianNiaoPTZButton(hub, key, name) for key, name in BUTTONS])


class QianNiaoPTZButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_info = DEVICE_INFO

    def __init__(self, hub: CameraHub, direction: str, name: str):
        self.hub = hub
        self.direction = direction
        self._attr_name = name
        self._attr_unique_id = f"qianniao_cam_ptz_{direction}"

    async def async_press(self) -> None:
        duration = 0 if self.direction == "stop" else 0.6
        await self.hass.async_add_executor_job(self.hub.ptz, self.direction, duration)
