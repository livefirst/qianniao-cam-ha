"""Select entities for sensitivity, night vision and alarm sound."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DEVICE_INFO, DOMAIN, CameraHub, controls


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    hub: CameraHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        QianNiaoSelect(hub, "侦测灵敏度", "sensitivity_level", "set_sensitivity",
                       list(controls.SENSITIVITY_LEVELS), "mdi:gauge"),
        QianNiaoSelect(hub, "灯光设置", "night_vision", "set_night_vision",
                       list(controls.NIGHT_VISION_MODES), "mdi:lightbulb-night"),
        QianNiaoSelect(hub, "报警音", "alarm_sound", "set_alarm_sound",
                       list(controls.ALARM_SOUNDS), "mdi:bell-ring"),
    ])


class QianNiaoSelect(SelectEntity):
    _attr_has_entity_name = True
    _attr_device_info = DEVICE_INFO
    _attr_should_poll = False

    def __init__(self, hub: CameraHub, name: str, key: str, method: str,
                 options: list[str], icon: str):
        self.hub = hub
        self._key = key
        self._method = method
        self._attr_name = name
        self._attr_unique_id = f"qianniao_cam_{key}"
        self._attr_options = options
        self._attr_icon = icon
        self._state = self._display(hub, key, options[0])
        hub.add_listener(self._on_update)

    @staticmethod
    def _display(hub, key: str, default: str) -> str:
        val = hub.settings.get(key, default)
        if key == "alarm_sound" and not isinstance(val, str):
            val = controls.ALARM_SOUND_BY_CODE.get(int(val), default)
        return str(val)

    def _on_update(self) -> None:
        state = self._display(self.hub, self._key, self._attr_options[0])
        if state != self._state:
            self._state = state
            self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        val = self._display(self.hub, self._key, self._attr_options[0])
        return val if val in self._attr_options else self._attr_options[0]

    async def async_select_option(self, option: str) -> None:
        value = option
        if self._key == "alarm_sound":
            value = controls.ALARM_SOUNDS.get(option, 0)
        await self.hass.async_add_executor_job(getattr(self.hub, self._method), value)
        self._state = option
        self.async_write_ha_state()
