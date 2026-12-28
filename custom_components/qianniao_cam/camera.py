"""Camera entity for the QianNiao LAN-direct integration."""
from __future__ import annotations

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DEVICE_INFO, DOMAIN, CameraHub


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    hub: CameraHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([QianNiaoCamera(hub)])


class QianNiaoCamera(Camera):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_unique_id = "qianniao_cam_lan_direct"
    _attr_should_poll = False
    _attr_device_info = DEVICE_INFO

    def __init__(self, hub: CameraHub):
        super().__init__()
        self.hub = hub

    async def async_added_to_hass(self) -> None:
        self.hub.add_listener(self._on_frame)

    @callback
    def _on_frame(self) -> None:
        self.async_write_ha_state()

    async def async_camera_image(self, width=None, height=None) -> bytes | None:
        return self.hub.jpeg

    @property
    def extra_state_attributes(self):
        return dict(self.hub.status)
