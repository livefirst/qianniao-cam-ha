"""Number entities for device volume and HA-side alarm interval."""
from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DEVICE_INFO, DOMAIN, CameraHub


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    hub: CameraHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        QianNiaoNumber(hub, "设备音量", "volume", "set_volume", 0, 100, 1, "mdi:volume-high"),
        QianNiaoNumber(hub, "报警间隔（秒）", "alarm_interval", "set_alarm_interval",
                       0, 3600, 10, "mdi:timer-outline"),
    ])


class QianNiaoNumber(NumberEntity):
    _attr_has_entity_name = True
    _attr_device_info = DEVICE_INFO
    _attr_should_poll = False
    _attr_mode = NumberMode.SLIDER

    def __init__(self, hub: CameraHub, name: str, key: str, method: str,
                 min_value: float, max_value: float, step: float, icon: str):
        self.hub = hub
        self._key = key
        self._method = method
        self._attr_name = name
        self._attr_unique_id = f"qianniao_cam_{key}"
        self._attr_native_min_value = min_value
        self._attr_native_max_value = max_value
        self._attr_native_step = step
        self._attr_icon = icon
        self._state = float(hub.settings.get(key, min_value))
        hub.add_listener(self._on_update)

    def _on_update(self) -> None:
        state = float(self.hub.settings.get(self._key, self._attr_native_min_value))
        if state != self._state:
            self._state = state
            self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return float(self.hub.settings.get(self._key, self._attr_native_min_value))

    async def async_set_native_value(self, value: float) -> None:
        await self.hass.async_add_executor_job(getattr(self.hub, self._method), int(value))
        self._state = float(value)
        self.async_write_ha_state()
