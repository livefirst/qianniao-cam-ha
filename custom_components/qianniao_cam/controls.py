"""Device IOCTRL settings and TF-card playback helpers for QianNiao / V360 Pro.

All command IDs and payload layouts were derived from the vendor PPCS SDK.
Only the Python standard library is used.
"""
from __future__ import annotations

import datetime as dt
import logging
import struct
import time

_LOGGER = logging.getLogger(__name__)

IOCTRL = {
    "GET_MOTION": 806,
    "SET_MOTION": 804,
    "GET_PERSON": 1544,
    "SET_PERSON": 1552,
    "GET_PERSON_SUB": 1800,
    "SET_PERSON_SUB": 1808,
    "GET_FACE": 1558,
    "SET_FACE": 1560,
    "GET_LINK_MOVE": 1812,
    "SET_LINK_MOVE": 1810,
    "GET_MONTH_FLAG": 1287,
    "LIST_EVENT": 792,
    "PLAY_CONTROL": 794,
    "SET_RECORD_MODE": 784,
    "GET_DOUBLE_LIGHT": 33124,
    "SET_DOUBLE_LIGHT": 33126,
    "GET_VOLUME": 33048,
    "SET_VOLUME": 33050,
    "GET_ALARM_SRC": 33166,
    "SET_ALARM_SRC": 33168,
    "GET_FLOW_MOTION": 33146,
    "SET_FLOW_MOTION": 33148,
    "GET_DEVICE_VOICE": 33228,
    "SET_DEVICE_VOICE": 33226,
    "GET_PTZ_INFO": 4112,
    "GET_VIDEO_MODE": 882,
    "SET_VIDEO_MODE": 880,
}

# IOCTRL_SPEAKER: START=6, STOP=7
SPEAKER_START = 6
SPEAKER_STOP = 7
# IOCTRL_USER_IPCAM_RECORD_PLAYCONTROL
PLAY_STOP = 1
PLAY_START = 16
PLAY_PAUSE = 0
PLAY_CONTINUE = 18

NIGHT_VISION_MODES = {
    "智能夜视": 1,
    "全彩夜视": 2,
    "黑白夜视": 3,
    "黑白低亮": 4,
    "关闭": 5,
}
NIGHT_VISION_BY_CODE = {v: k for k, v in NIGHT_VISION_MODES.items()}

SENSITIVITY_LEVELS = {"关闭": 0, "低": 20, "中": 40, "高": 75}
SENSITIVITY_BY_CODE = {0: "关闭"}
# Motion detect channel: 0=off, 1=enabled + speaker alarm, 2=enabled without alarm
MOTION_CHANNEL_OFF = 0
MOTION_CHANNEL_ALARM = 1
MOTION_CHANNEL_PLAIN = 2
ALARM_SOUNDS = {"关闭": 0, "提示音 1": 1, "提示音 2": 2, "提示音 3": 3}
ALARM_SOUND_BY_CODE = {v: k for k, v in ALARM_SOUNDS.items()}


def _u32(data: bytes | None, offset: int = 0, default: int = 0) -> int:
    if data is None or len(data) < offset + 4:
        return default
    return struct.unpack_from("<I", data, offset)[0]


def _sensitivity_name(value: int) -> str:
    if value <= 0:
        return "关闭"
    if value <= 25:
        return "低"
    if value <= 50:
        return "中"
    return "高"


def refresh_settings(hub) -> dict:
    """Read all supported settings from the camera (best effort)."""
    def get(cid: int, resp: int | None = None):
        for _ in range(3):
            try:
                data = hub.ioctrl(cid, b"", resp_cid=resp or cid + 1, timeout=0.7)
                if data is not None:
                    return data
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.2)
        return None

    motion = get(IOCTRL["GET_MOTION"], 807)
    volume = get(IOCTRL["GET_VOLUME"], 33049)
    alarm = get(IOCTRL["GET_ALARM_SRC"], 33167)
    light = get(IOCTRL["GET_DOUBLE_LIGHT"], 33125)
    person = get(IOCTRL["GET_PERSON"], 1545)
    flow = get(IOCTRL["GET_FLOW_MOTION"], 33147)
    link = get(IOCTRL["GET_LINK_MOVE"], 1813)
    voice = get(IOCTRL["GET_DEVICE_VOICE"], 33229)
    ptz = get(IOCTRL["GET_PTZ_INFO"], 4113)

    channel = _u32(motion, 0)
    sens = _u32(motion, 4)
    vol = _u32(volume, 0)
    vmax = _u32(volume, 4, 100)
    light_mode = _u32(light, 0)

    settings = {
        "sensitivity": sens,
        "sensitivity_level": _sensitivity_name(sens),
        "motion_detect": channel != MOTION_CHANNEL_OFF and sens > 0,
        "speaker_alarm": channel == MOTION_CHANNEL_ALARM,
        "alarm_channel": channel,
        "volume": vol,
        "volume_max": vmax or 100,
        "alarm_sound_count": _u32(alarm, 0, 3),
        "alarm_sound": _u32(alarm, 4),
        "night_vision": NIGHT_VISION_BY_CODE.get(light_mode, str(light_mode)),
        "night_vision_code": light_mode,
        "person_detect": _u32(person, 0) == 1,
        "motion_tracking": _u32(flow, 0) == 1,
        "link_tracking": _u32(link, 0) == 1,
        "voice_enabled": bool(voice and voice[:4] != b"\x00\x00\x00\x00"),
        "ptz_channels": _u32(ptz, 4),
    }
    hub.settings.update(settings)
    return settings


def set_motion(hub, sensitivity: int, speaker_alarm: bool | None = None) -> dict:
    """Set motion sensitivity (0=off, 1..25 low, 26..50 mid, >=51 high).

    Device payload is `<II channel, sensitivity>`: channel 0=off,
    1=motion+speaker alarm, 2=motion only.
    """
    sens = max(0, min(100, int(sensitivity)))
    if speaker_alarm is None:
        current = hub.ioctrl(IOCTRL["GET_MOTION"], b"", resp_cid=807, timeout=0.8)
        if current is not None:
            cur_channel = _u32(current, 0, MOTION_CHANNEL_PLAIN)
        elif "alarm_channel" in hub.settings:
            cur_channel = int(hub.settings["alarm_channel"])
        else:
            cur_channel = MOTION_CHANNEL_ALARM if hub.settings.get("speaker_alarm") else MOTION_CHANNEL_PLAIN
        channel = MOTION_CHANNEL_ALARM if cur_channel == MOTION_CHANNEL_ALARM else MOTION_CHANNEL_PLAIN
    else:
        channel = MOTION_CHANNEL_ALARM if speaker_alarm else MOTION_CHANNEL_PLAIN
    if sens == 0:
        channel = MOTION_CHANNEL_OFF
    payload = struct.pack("<II", channel, sens)
    hub.ioctrl(IOCTRL["SET_MOTION"], payload, resp_cid=805, timeout=1.0)
    hub.settings.update(
        sensitivity=sens,
        sensitivity_level=_sensitivity_name(sens),
        motion_detect=channel != MOTION_CHANNEL_OFF and sens > 0,
        speaker_alarm=channel == MOTION_CHANNEL_ALARM,
        alarm_channel=channel,
    )
    return hub.settings


def set_speaker_alarm(hub, enabled: bool) -> dict:
    sens = int(hub.settings.get("sensitivity") or 0)
    if sens <= 0:
        sens = SENSITIVITY_LEVELS["中"]
    return set_motion(hub, sens, speaker_alarm=enabled)


def set_night_vision(hub, mode: str) -> dict:
    code = NIGHT_VISION_MODES.get(str(mode))
    if code is None:
        raise ValueError(f"未知夜视模式: {mode}")
    brightness = int(hub.settings.get("brightness", 0)) & 0xFF
    payload = struct.pack("<IBB", code, 0, brightness)
    hub.ioctrl(IOCTRL["SET_DOUBLE_LIGHT"], payload, resp_cid=33127, timeout=1.0)
    hub.settings.update(night_vision=mode, night_vision_code=code)
    return hub.settings


def set_person_detect(hub, enabled: bool) -> dict:
    payload = struct.pack("<II", 1 if enabled else 0, 0)
    hub.ioctrl(IOCTRL["SET_PERSON"], payload, resp_cid=1553, timeout=1.0)
    hub.settings["person_detect"] = bool(enabled)
    return hub.settings


def set_motion_tracking(hub, enabled: bool) -> dict:
    payload = struct.pack("<IB", 1 if enabled else 0, 0)
    hub.ioctrl(IOCTRL["SET_FLOW_MOTION"], payload, resp_cid=33149, timeout=1.0)
    hub.settings["motion_tracking"] = bool(enabled)
    return hub.settings


def set_link_tracking(hub, enabled: bool) -> dict:
    hub.ioctrl(IOCTRL["SET_LINK_MOVE"], struct.pack("<I", 1 if enabled else 0), resp_cid=1813, timeout=1.0)
    hub.settings["link_tracking"] = bool(enabled)
    return hub.settings


def set_volume(hub, volume: int) -> dict:
    vmax = int(hub.settings.get("volume_max") or 100)
    vol = max(0, min(vmax, int(volume)))
    hub.ioctrl(IOCTRL["SET_VOLUME"], struct.pack("<II", vol, vmax), resp_cid=33051, timeout=1.0)
    hub.settings["volume"] = vol
    return hub.settings


def set_alarm_sound(hub, index: int) -> dict:
    count = int(hub.settings.get("alarm_sound_count") or 3)
    idx = max(0, min(count, int(index)))
    hub.ioctrl(IOCTRL["SET_ALARM_SRC"], struct.pack("<I", idx), resp_cid=33169, timeout=1.0)
    hub.settings["alarm_sound"] = idx
    return hub.settings


def set_talk(hub, enabled: bool) -> dict:
    """Start/stop device speaker talk channel (IOCTRL_SPEAKER)."""
    code = SPEAKER_START if enabled else SPEAKER_STOP
    payload = struct.pack("<IIII", code, 0, 82, 320) + bytes(4)
    hub._cmd(0x0006, payload)
    hub.settings["talk_active"] = bool(enabled)
    return hub.settings


def set_video_flip(hub, enabled: bool) -> dict:
    channel = int(hub.settings.get("ptz_channels") or 0)
    payload = struct.pack("<IBB", channel, 1 if enabled else 0, 0)
    hub.ioctrl(IOCTRL["SET_VIDEO_MODE"], payload, resp_cid=881, timeout=1.0)
    hub.settings["video_flip"] = bool(enabled)
    return hub.settings


def _stime_day(ts: dt.datetime) -> bytes:
    """STimeDay: <H year, B month, B day, B wday, B hour, B minute, B second (8 bytes)."""
    return struct.pack(
        "<HBBBBBB",
        ts.year, ts.month, ts.day, ts.isoweekday() % 7,
        ts.hour, ts.minute, ts.second,
    )


def get_month_flag(hub, year: int, month: int) -> list[int]:
    """Return the list of days in `month` that have TF-card recordings."""
    last = 31
    if month in (4, 6, 9, 11):
        last = 30
    elif month == 2:
        last = 29 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 28
    resp = hub.ioctrl(
        IOCTRL["GET_MONTH_FLAG"],
        struct.pack("<IIII", int(year), int(month), 1, last),
        resp_cid=1288,
        timeout=1.5,
    )
    if not resp:
        return []
    days = []
    for i in range(min(31, len(resp))):
        if resp[i]:
            days.append(i + 1)
    return days


def get_playback_events(hub, year: int, month: int, day: int, channel: int = 0) -> list[dict]:
    """Query recorded event list for one day via IOCTRL_USER_IPCAM_LISTEVENT (792)."""
    start = _stime_day(dt.datetime(year, month, day, 0, 0, 0))
    end = _stime_day(dt.datetime(year, month, day, 23, 59, 59))
    payload = struct.pack("<I", int(channel)) + start + end + struct.pack("<I", 0)
    resp = hub.ioctrl(IOCTRL["LIST_EVENT"], payload, resp_cid=793, timeout=2.0)
    if not resp or len(resp) < 8:
        return []
    count = min(_u32(resp, 0), 200)
    events = []
    for i in range(count):
        off = 4 + i * 8
        if off + 8 > len(resp):
            break
        y, mo, d, _wday, h, mi, se = struct.unpack_from("<HBBBBBB", resp, off)
        try:
            stamp = dt.datetime(y, mo, d, h, mi, se)
        except ValueError:
            continue
        events.append({"at": stamp.isoformat(timespec="seconds"), "start": stamp.timestamp()})
    return events


def playback_control(hub, action: str, event: dict | None = None, channel: int = 0) -> dict:
    """Start/pause/stop TF-card playback (IOCTRL 794)."""
    action = str(action).lower()
    code = {"start": PLAY_START, "stop": PLAY_STOP, "pause": PLAY_PAUSE,
            "continue": PLAY_CONTINUE}.get(action)
    if code is None:
        raise ValueError(f"未知回放动作: {action}")
    now = dt.datetime.now()
    if event and event.get("start"):
        start_ts = dt.datetime.fromtimestamp(float(event["start"]))
    else:
        start_ts = now
    payload = (
        struct.pack("<III", code, 0, 0)
        + _stime_day(start_ts)
        + struct.pack("<BBH", 0, 0, channel & 0xFFFF)
    )
    hub.ioctrl(IOCTRL["PLAY_CONTROL"], payload, resp_cid=795, timeout=1.5)
    hub.settings["playback"] = code == PLAY_START
    if code == PLAY_START:
        hub.status["playback"] = True
    elif code == PLAY_STOP:
        hub.status["playback"] = False
        hub._cmd(0x0001, struct.pack("<III", 1, 2, 0) + bytes(8))
    return hub.settings
