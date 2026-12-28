"""PTZ and backup action buttons for the QianNiao LAN-direct integration."""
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
    entities = [QianNiaoPTZButton(hub, key, name) for key, name in BUTTONS]
    entities.append(QianNiaoBackupNowButton(hub))
    entities.append(QianNiaoActionButton(hub, "刷新设备设置", "refresh_settings", "mdi:refresh"))
    entities.append(QianNiaoActionButton(hub, "查询今日回放", "playback_today", "mdi:clipboard-list"))
    entities.append(QianNiaoActionButton(hub, "停止回放并恢复直播", "playback_stop", "mdi:stop"))
    async_add_entities(entities)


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


class QianNiaoBackupNowButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_name = "立即上传当前备份片段"
    _attr_unique_id = "qianniao_cam_backup_now"
    _attr_device_info = DEVICE_INFO
    _attr_icon = "mdi:cloud-upload-outline"
    _attr_should_poll = False

    def __init__(self, hub: CameraHub):
        self.hub = hub

    async def async_press(self) -> None:
        await self.hass.async_add_executor_job(self.hub.backup_now)


class QianNiaoActionButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_device_info = DEVICE_INFO
    _attr_should_poll = False

    def __init__(self, hub: CameraHub, name: str, action: str, icon: str):
        self.hub = hub
        self._action = action
        self._attr_name = name
        self._attr_unique_id = f"qianniao_cam_{action}"
        self._attr_icon = icon

    async def async_press(self) -> None:
        if self._action == "refresh_settings":
            await self.hass.async_add_executor_job(self.hub.refresh_settings)
        elif self._action == "playback_today":
            import datetime as dt
            now = dt.datetime.now()
            days = await self.hass.async_add_executor_job(self.hub.playback_days, now.year, now.month)
            if now.day in days:
                await self.hass.async_add_executor_job(
                    self.hub.playback_events, now.year, now.month, now.day
                )
        elif self._action == "playback_stop":
            await self.hass.async_add_executor_job(self.hub.playback_stop)
