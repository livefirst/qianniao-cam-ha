"""Runtime switches for backup and device settings."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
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
    entities = [QianNiaoBackupSwitch(hub)]
    for name, key, method, icon in (
        ("移动侦测", "motion_detect", "set_motion_detect", "mdi:motion-sensor"),
        ("扬声器报警", "speaker_alarm", "set_speaker_alarm", "mdi:volume-high"),
        ("人形监测", "person_detect", "set_person_detect", "mdi:human-male"),
        ("运动跟踪", "motion_tracking", "set_motion_tracking", "mdi:target-account"),
        ("联动跟踪", "link_tracking", "set_link_tracking", "mdi:link-variant"),
        ("对讲模式", "talk_active", "set_talk", "mdi:microphone"),
        ("画面翻转", "video_flip", "set_video_flip", "mdi:flip-horizontal"),
    ):
        entities.append(QianNiaoSettingSwitch(hub, name, key, method, icon))
    async_add_entities(entities)


class QianNiaoBackupSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_name = "WebDAV 实时备份"
    _attr_unique_id = "qianniao_cam_webdav_backup"
    _attr_device_info = DEVICE_INFO
    _attr_icon = "mdi:cloud-upload"
    _attr_should_poll = False

    def __init__(self, hub: CameraHub):
        self.hub = hub
        self._state = bool(hub.status.get("backup_enabled"))
        hub.add_listener(self._on_update)

    def _on_update(self) -> None:
        state = bool(self.hub.status.get("backup_enabled"))
        self._state = state
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return bool(self.hub.status.get("backup_enabled"))

    async def async_turn_on(self, **kwargs) -> None:
        await self.hass.async_add_executor_job(self.hub.set_backup_enabled, True)
        self._state = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.hass.async_add_executor_job(self.hub.set_backup_enabled, False)
        self._state = False
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self):
        return {
            "segments": self.hub.status["backup_segments"],
            "last_upload": self.hub.status["backup_last_upload"],
            "last_error": self.hub.status["backup_error"],
            "folder": self.hub.webdav_options.get("webdav_folder", "qianniao_cam"),
            "segment_seconds": self.hub.webdav_options.get("segment_seconds", 30),
            "retention_days": self.hub.webdav_options.get("retention_days", 7),
        }


class QianNiaoSettingSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_device_info = DEVICE_INFO
    _attr_should_poll = False

    def __init__(self, hub: CameraHub, name: str, key: str, method: str, icon: str):
        self.hub = hub
        self._key = key
        self._method = method
        self._attr_name = name
        self._attr_unique_id = f"qianniao_cam_{key}"
        self._attr_icon = icon
        self._state = bool(hub.settings.get(key))
        hub.add_listener(self._on_update)

    def _on_update(self) -> None:
        state = bool(self.hub.settings.get(self._key))
        if state != self._state:
            self._state = state
            self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return bool(self.hub.settings.get(self._key))

    async def async_turn_on(self, **kwargs) -> None:
        await self.hass.async_add_executor_job(getattr(self.hub, self._method), True)
        self._state = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.hass.async_add_executor_job(getattr(self.hub, self._method), False)
        self._state = False
        self.async_write_ha_state()
