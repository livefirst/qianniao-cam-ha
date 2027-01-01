"""Self-contained LAN-direct integration for QianNiao / V360 Pro dual-lens PTZ camera.

Uses only the Python standard library plus PyAV/Pillow bundled with Home Assistant.
No external daemon, ffmpeg service, relay container or cloud access is required for
live viewing and PTZ. Optional WebDAV backup uses the ffmpeg binary bundled with HA.
"""
from __future__ import annotations

import collections
import datetime as dt
import io
import logging
import os
import subprocess
import queue
import socket
import struct
import threading
import time

import av
import voluptuous as vol
from PIL import Image

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, SOURCE_IMPORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from . import controls
from .backup_playback import BackupPlayback, register_playback_views
from .webdav_backup import HEVESegmentRecorder, WebDAVClient

_LOGGER = logging.getLogger(__name__)

DOMAIN = "qianniao_cam"
PLATFORMS = ("camera", "button", "switch", "select", "number")
CONFIG_SCHEMA = vol.Schema(
    {
        vol.Optional(DOMAIN): vol.Schema(
            {
                vol.Required("host"): str,
                vol.Optional("did", default=""): str,
                vol.Required("password"): str,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)
DEVICE_INFO = {
    "identifiers": {(DOMAIN, "lan_direct_camera")},
    "name": "千鸟物联摄像头",
    "manufacturer": "千鸟物联 / Dayun Links",
    "model": "双镜头云台摄像头",
    "configuration_url": "https://github.com/livefirst/qianniao-cam-ha",
}

F1_30 = bytes.fromhex("f1300000")
F1_41 = bytes.fromhex("f141")
F1_42 = bytes.fromhex("f1420014")
F1_D0 = bytes.fromhex("f1d0")
F1_D1 = bytes.fromhex("f1d1")
F1_E0 = bytes.fromhex("f1e00000")
F1_E1 = bytes.fromhex("f1e10000")
F1_F0 = bytes.fromhex("f1f00000")
MAGIC = 0x76768888

START_FRAME_FLAG = 0x19860518
VIDEO_FRAME_FLAG = 0x19860FF1
AUDIO_FRAME_FLAG = 0x19860FF2
END_FRAME_FLAG = 0x21000518
TARGET_FRAME_FLAG = 0x19860520
KNOWN_FLAGS = {START_FRAME_FLAG, VIDEO_FRAME_FLAG, AUDIO_FRAME_FLAG, END_FRAME_FLAG, TARGET_FRAME_FLAG}
VIDEO_FLAGS = {START_FRAME_FLAG, VIDEO_FRAME_FLAG, TARGET_FRAME_FLAG}

DIRECTIONS = {
    "stop": 0, "up": 1, "down": 2, "left": 3, "up-left": 4,
    "down-left": 5, "right": 6, "up-right": 7, "down-right": 8,
}

DEFAULT_WEBDAV_FOLDER = "qianniao_cam"
CARD_PATH = "/qianniao_ptz_card.js"
_CARD_REGISTERED = False


def _command_frame(cid: int, payload: bytes = b"") -> bytes:
    return struct.pack("<IIIIII", MAGIC, len(payload), cid, 0, 0, 0) + payload


def _login_payload(password: str) -> bytes:
    out = bytearray(72)
    p = password.encode()
    out[: len(p)] = p
    struct.pack_into("<I", out, 68, 0)
    return bytes(out)


def discover_cameras(timeout: float = 2.5) -> list[dict[str, str]]:
    """Broadcast PPCS discovery on local subnets; return [{ip, did}]."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", 0))
    s.settimeout(0.2)
    targets = {("255.255.255.255", 32108)}
    try:
        local_ip = socket.gethostbyname(socket.gethostname())
        if not local_ip.startswith("127."):
            targets.add((local_ip.rsplit(".", 1)[0] + ".255", 32108))
    except OSError:
        pass
    try:
        for addr in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = addr[4][0]
            if not ip.startswith("127."):
                targets.add((ip.rsplit(".", 1)[0] + ".255", 32108))
    except OSError:
        pass
    found: dict[str, str] = {}
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for target in targets:
            try:
                s.sendto(F1_30, target)
            except OSError:
                pass
        try:
            d, a = s.recvfrom(2048)
            if d[:2] == F1_41:
                did = d[4:24].decode("ascii", errors="ignore").strip("\x00 ")
                if did:
                    found[a[0]] = did
        except socket.timeout:
            continue
    s.close()
    return [{"ip": ip, "did": did} for ip, did in sorted(found.items())]


class CameraHub:
    """Owns the UDP PPCS LAN session, HEVC decoder, PTZ and WebDAV backup."""

    def __init__(self, hass: HomeAssistant, host: str, password: str, did: str = ""):
        self.hass = hass
        self.host = host
        self.password = password
        self.did = did
        self._stop = threading.Event()
        self._ka_stop = threading.Event()
        self._last_live_retry = 0.0
        self._sock = None
        self._peer = None
        self._tx = 0
        self._send_lock = threading.Lock()
        self._tx_lock = threading.Lock()
        self._pending: dict[int, list[bytes]] = {}
        self._resp_cond = threading.Condition()
        self._ptz_timer = None
        self._buf = bytearray()
        self._q: queue.Queue = queue.Queue(maxsize=200)
        self._dec_thread = None
        self._seen = collections.deque(maxlen=256)
        self._listeners = []
        self._decoded_window = collections.deque(maxlen=100)
        self.recorder: HEVESegmentRecorder | None = None
        self.webdav: WebDAVClient | None = None
        self.webdav_options: dict = {}
        self.jpeg = None
        self.settings: dict = {
            "sensitivity": 75,
            "sensitivity_level": "高",
            "motion_detect": True,
            "speaker_alarm": False,
            "alarm_channel": 0,
            "volume": 100,
            "volume_max": 100,
            "alarm_sound": 1,
            "night_vision": "黑白夜视",
            "night_vision_code": 3,
            "person_detect": False,
            "motion_tracking": False,
            "link_tracking": False,
            "talk_active": False,
            "playback": False,
            "alarm_interval": 0,
            "last_alarm_at": 0.0,
        }
        self.status = {
            "online": False,
            "login": None,
            "frames": 0,
            "q_drops": 0,
            "q_size": 0,
            "last_frame_ms": 0,
            "src_res": None,
            "decoded": 0,
            "fps": 0.0,
            "last_pts": 0,
            "last_frame_at": 0,
            "last_ptz": None,
            "ptz_active": None,
            "errors": 0,
            "backup_enabled": False,
            "backup_segments": 0,
            "backup_last_upload": None,
            "backup_error": None,
            "playback": False,
            "alarm_interval": 0,
        }

    def start(self):
        threading.Thread(target=self._run, name="qianniao_ppcs", daemon=True).start()

    def stop(self):
        self._stop.set()
        if self._ptz_timer:
            self._ptz_timer.cancel()
        if self.recorder:
            self.recorder.stop()
        if self._sock:
            try:
                self._sock.sendto(F1_F0, self._peer)
                self._sock.close()
            except Exception:
                pass

    def add_listener(self, cb):
        self._listeners.append(cb)

    def _notify(self):
        self.status["playback"] = bool(self.settings.get("playback"))
        self.status["alarm_interval"] = int(self.settings.get("alarm_interval") or 0)
        for cb in self._listeners:
            try:
                self.hass.loop.call_soon_threadsafe(cb)
            except RuntimeError:
                pass

    # ---- Device settings & playback (delegated to controls.py) ----

    def refresh_settings(self):
        result = controls.refresh_settings(self)
        self._notify()
        return result

    def set_sensitivity(self, level: str):
        sens = controls.SENSITIVITY_LEVELS.get(str(level))
        if sens is None:
            raise ValueError(f"未知侦测灵敏度: {level}")
        result = controls.set_motion(self, sens)
        self._notify()
        return result

    def set_motion_detect(self, enabled: bool):
        sens = self.settings.get("sensitivity") or 0 if enabled else 0
        if enabled and sens <= 0:
            sens = controls.SENSITIVITY_LEVELS["中"]
        result = controls.set_motion(self, sens)
        self._notify()
        return result

    def set_speaker_alarm(self, enabled: bool):
        result = controls.set_speaker_alarm(self, enabled)
        self._notify()
        return result

    def set_night_vision(self, mode: str):
        result = controls.set_night_vision(self, mode)
        self._notify()
        return result

    def set_person_detect(self, enabled: bool):
        result = controls.set_person_detect(self, enabled)
        self._notify()
        return result

    def set_motion_tracking(self, enabled: bool):
        result = controls.set_motion_tracking(self, enabled)
        self._notify()
        return result

    def set_link_tracking(self, enabled: bool):
        result = controls.set_link_tracking(self, enabled)
        self._notify()
        return result

    def set_volume(self, volume: int):
        result = controls.set_volume(self, volume)
        self._notify()
        return result

    def set_alarm_sound(self, index: int):
        result = controls.set_alarm_sound(self, index)
        self._notify()
        return result

    def set_talk(self, enabled: bool):
        result = controls.set_talk(self, enabled)
        self._notify()
        return result

    def set_video_flip(self, enabled: bool):
        result = controls.set_video_flip(self, enabled)
        self._notify()
        return result

    def set_alarm_interval(self, seconds: int):
        """HA-side notification cooldown (device has no interval IOCTRL)."""
        secs = max(0, min(3600, int(seconds)))
        self.settings["alarm_interval"] = secs
        self.settings["last_alarm_at"] = 0.0
        self._notify()
        return self.settings

    def allow_alarm_now(self) -> bool:
        interval = int(self.settings.get("alarm_interval") or 0)
        if interval <= 0:
            return True
        now = time.time()
        if now - float(self.settings.get("last_alarm_at") or 0) < interval:
            return False
        self.settings["last_alarm_at"] = now
        return True

    def playback_days(self, year: int, month: int):
        days = controls.get_month_flag(self, year, month)
        self.settings["playback_days"] = days
        self._notify()
        return days

    def playback_events(self, year: int, month: int, day: int, channel: int = 0):
        events = controls.get_playback_events(self, year, month, day, channel)
        self.settings["playback_events"] = events
        self._notify()
        return events

    def playback_start(self, event: dict | None = None):
        result = controls.playback_control(self, "start", event)
        self._notify()
        return result

    def playback_stop(self):
        result = controls.playback_control(self, "stop")
        self._notify()
        return result

    def configure_backup(self, options: dict, enable: bool = False):
        """Create/reconfigure the WebDAV recorder (credentials stay local)."""
        if self.recorder:
            self.recorder.stop()
            self.recorder = None
        self.webdav_options = dict(options or {})
        url = self.webdav_options.get("webdav_url", "")
        user = self.webdav_options.get("webdav_user", "")
        pwd = self.webdav_options.get("webdav_password", "")
        if not (url and user and pwd):
            self.webdav = None
            self.status["backup_enabled"] = False
            self._notify()
            return False
        self.webdav = WebDAVClient(
            url,
            user,
            pwd,
            verify_ssl=bool(self.webdav_options.get("verify_ssl", False)),
        )
        folder = str(self.webdav_options.get("webdav_folder") or DEFAULT_WEBDAV_FOLDER)
        self.recorder = HEVESegmentRecorder(
            self.webdav,
            work_dir=self.hass.config.path("tmp_backups", "qianniao_cam"),
            remote_dir=folder,
            segment_seconds=int(self.webdav_options.get("segment_seconds", 30)),
            retention_days=int(self.webdav_options.get("retention_days", 7)),
        )
        playback = self.hass.data.get(DOMAIN, {}).get("playback")
        if playback:
            playback.client = self.webdav
            playback.remote_dir = folder
            playback.default_duration = self.recorder.segment_seconds
            with playback._lock:
                playback._days_cache = (0.0, [])
                playback._timeline_cache.clear()
        if enable:
            self.recorder.set_enabled(True)
        self.status["backup_enabled"] = enable
        self._notify()
        return True

    def set_backup_enabled(self, enabled: bool):
        if enabled and self.recorder is None:
            if not self.configure_backup(self.webdav_options, False):
                raise HomeAssistantError("请先在集成选项里配置 WebDAV 地址、账号和密码")
        if self.recorder:
            self.recorder.set_enabled(enabled)
        self.status["backup_enabled"] = enabled
        self._notify()

    def backup_now(self):
        if self.recorder is None:
            raise HomeAssistantError("WebDAV 备份未配置")
        self.recorder.flush()

    def _sync_backup_status(self):
        if self.recorder:
            st = self.recorder.status
            self.status["backup_enabled"] = st["enabled"]
            self.status["backup_segments"] = st["segments"]
            self.status["backup_last_upload"] = st["last_upload"]
            self.status["backup_error"] = st["last_error"]

    def _run(self):
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as ex:  # noqa: BLE001
                self.status["errors"] += 1
                _LOGGER.warning("千鸟物联 LAN 会话中断: %s", ex)
            self.status["online"] = False
            self._buf = bytearray()
            while True:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break
            self._stop.wait(2)

    def _open_socket(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
        except OSError:
            pass
        s.bind(("0.0.0.0", 0))
        s.settimeout(0.25)
        deadline = time.time() + 6
        while time.time() < deadline and not self._stop.is_set():
            try:
                s.sendto(F1_30, (self.host.rsplit(".", 1)[0] + ".255", 32108))
            except OSError:
                pass
            end = time.time() + 0.8
            while time.time() < end:
                try:
                    d, a = s.recvfrom(2048)
                except socket.timeout:
                    break
                if d[:2] == F1_41 and a[0] == self.host:
                    self._sock = s
                    self._peer = (a[0], a[1])
                    did = d[4:24]
                    s.sendto(F1_42 + did, self._peer)
                    self._tx = 0
                    return did
        s.close()
        raise RuntimeError("局域网发现摄像头失败")

    def _send(self, data: bytes):
        with self._send_lock:
            if self._sock and self._peer:
                self._sock.sendto(data, self._peer)

    def _cmd(self, cid: int, payload: bytes = b""):
        with self._tx_lock:
            tx = self._tx & 0xFFFF
            self._tx += 1
        body = bytes([0xD1, 0]) + struct.pack(">H", tx) + _command_frame(cid, payload)
        self._send(F1_D0 + struct.pack(">H", len(body)) + body)

    def ioctrl(self, cid: int, payload: bytes = b"", resp_cid: int | None = None, timeout: float = 1.5):
        """Send an IOCTRL command and wait for its response payload."""
        # Tolerate a numeric response CID passed as the second positional argument.
        if isinstance(payload, int):
            resp_cid = payload if resp_cid is None else resp_cid
            payload = b""
        elif not isinstance(payload, (bytes, bytearray, memoryview)):
            raise TypeError("IOCTRL payload 必须是 bytes")
        resp_id = cid + 1 if resp_cid is None else resp_cid
        with self._resp_cond:
            self._pending.pop(resp_id, None)
        self._cmd(cid, payload)
        end = time.monotonic() + max(0.05, timeout)
        with self._resp_cond:
            while time.monotonic() < end:
                items = self._pending.get(resp_id)
                if items:
                    return items[0]
                self._resp_cond.wait(max(0.01, end - time.monotonic()))
        return None

    def _keepalive(self):
        while not self._stop.is_set() and not self._ka_stop.is_set() and self._sock:
            self._send(F1_E0)
            self._stop.wait(0.45)

    def _session(self):
        old = self._sock
        self._sock = None
        self._ka_stop.set()
        if old:
            try:
                old.close()
            except OSError:
                pass
        did = self._open_socket()
        self.status["login"] = None
        self.status["last_frame_at"] = time.time()
        self._last_live_retry = 0.0
        self._ka_stop = threading.Event()
        ka_stop = self._ka_stop
        threading.Thread(target=self._keepalive, daemon=True).start()
        try:
            time.sleep(0.35)
            self._cmd(0x0010, _login_payload(self.password))
            deadline = time.time() + 3
            while time.time() < deadline and self.status["login"] is None:
                try:
                    d, _ = self._sock.recvfrom(65536)
                except socket.timeout:
                    continue
                self._handle(d, login_only=True)
            if self.status["login"] != 0:
                raise RuntimeError("PPCS 登录被拒绝 (ret=%s)" % self.status["login"])
            self.status["online"] = True
            self._cmd(0x0001, struct.pack("<III", 1, 2, 0) + bytes(8))

            def _delayed_refresh():
                time.sleep(1.5)
                controls.refresh_settings(self)

            threading.Thread(target=_delayed_refresh, daemon=True).start()
            _LOGGER.info("千鸟物联 LAN 直连已建立: %s", self.host)

            self._ff = subprocess.Popen(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-threads", "4",
                 "-f", "hevc", "-i", "pipe:0",
                 "-vf", "fps=10,scale=1280:-2", "-q:v", "5",
                 "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
            threading.Thread(target=self._ff_reader, args=(self._ff,),
                             name="qianniao_ffreader", daemon=True).start()

            def _decoder():
                while not self._stop.is_set() and not ka_stop.is_set():
                    try:
                        p = self._q.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    self._feed_stream(p, None)

            self._dec_thread = threading.Thread(target=_decoder, name="qianniao_decode", daemon=True)
            self._dec_thread.start()

            while not self._stop.is_set() and not ka_stop.is_set():
                try:
                    d, _ = self._sock.recvfrom(65536)
                except socket.timeout:
                    idle = time.time() - float(self.status.get("last_frame_at") or 0)
                    if idle > 15:
                        now = time.time()
                        if now - self._last_live_retry > 10:
                            self._last_live_retry = now
                            self._cmd(0x0001, struct.pack("<III", 1, 2, 0) + bytes(8))
                            _LOGGER.debug("千鸟视频流无新帧 %.1fs，重新请求直播", idle)
                    if idle > 35:
                        raise RuntimeError("视频流持续无新帧，重连 PPCS 会话")
                    continue
                self._handle(d, ctx=True)
                if self._ff.poll() is not None:
                    raise RuntimeError("ffmpeg 解码进程退出，重连")
        finally:
            ka_stop.set()
            ff = getattr(self, "_ff", None)
            if ff:
                try:
                    ff.stdin.close()
                except Exception:
                    pass
                ff.terminate()
                self._ff = None
            sock = self._sock
            self._sock = None
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass

    def _ff_reader(self, proc):
        """从 ffmpeg stdout 读取 JPEG 流，按 SOI/EOI 切帧。"""
        buf = bytearray()
        last = None
        try:
            while True:
                chunk = proc.stdout.read(16384)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        del buf[:-1]
                        break
                    end = buf.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        if start > 0:
                            del buf[:start]
                        break
                    self.jpeg = bytes(buf[start:end + 2])
                    del buf[:end + 2]
                    now = time.monotonic()
                    self._decoded_window.append(now)
                    while self._decoded_window and now - self._decoded_window[0] > 5:
                        self._decoded_window.popleft()
                    self.status["decoded"] += 1
                    self.status["fps"] = round(len(self._decoded_window) / 5.0, 1)
                    self.status["last_frame_at"] = time.time()
                    if last is not None:
                        self.status["last_frame_ms"] = round((now - last) * 1000)
                    last = now
                    self._notify()
        except Exception:
            pass

    def ptz_start(self, direction: str):
        """Start continuous PTZ movement without blocking the video loop."""
        name = str(direction).lower().replace("_", "-")
        if name not in DIRECTIONS:
            raise ValueError("未知云台方向: %s" % direction)
        code = DIRECTIONS[name]
        self._cmd(0x1001, struct.pack("<BBBBBBBB", code, 0x08, 0, 0, 0, 0, 0, 0))
        self.status["last_ptz"] = {"direction": name, "at": time.time()}
        self.status["ptz_active"] = None if code == 0 else name
        self._notify()
        return self.status["last_ptz"]

    def ptz_stop(self):
        self._cmd(0x1001, struct.pack("<BBBBBBBB", 0, 0x08, 0, 0, 0, 0, 0, 0))
        self.status["ptz_active"] = None
        self._notify()

    def ptz(self, direction: str, duration: float = 0.6):
        """Move for `duration` seconds; returns immediately (auto-stop timer)."""
        if self._ptz_timer:
            self._ptz_timer.cancel()
            self._ptz_timer = None
        result = self.ptz_start(direction)
        if result["direction"] != "stop" and duration > 0:
            self._ptz_timer = threading.Timer(
                min(max(float(duration), 0.05), 10.0), self.ptz_stop
            )
            self._ptz_timer.daemon = True
            self._ptz_timer.start()
        return result

    def _ack(self, d: bytes):
        if len(d) < 8:
            return
        ch, sq = d[5], struct.unpack(">H", d[6:8])[0]
        self._send(F1_D1 + struct.pack(">H", 6) + bytes([0xD1, ch]) + struct.pack(">HH", 1, sq))

    def _handle(self, d: bytes, login_only: bool = False, ctx=None):
        if d[:2] == F1_E0[:2]:
            self._send(F1_E1)
            return
        if d[:2] != F1_D0:
            return
        if not login_only:
            self._ack(d)
        ln = struct.unpack(">H", d[2:4])[0]
        ch = d[5]
        p = d[8:4 + ln]
        if ch == 0 and p[:4] == struct.pack("<I", MAGIC):
            plen, cid = struct.unpack_from("<II", p, 4)
            cp = p[24:24 + plen]
            if cid == 0x0010 and len(cp) >= 4:
                self.status["login"] = struct.unpack_from("<I", cp, 0)[0]
            with self._resp_cond:
                self._pending.setdefault(cid, []).append(cp)
                self._resp_cond.notify_all()
            return
        if ch == 2 and not login_only and ctx is not None:
            _is_i = p[:4] == struct.pack("<I", START_FRAME_FLAG)
            if not _is_i and self._q.qsize() > 40:
                # 拥塞时优先丢弃 P 块（丢 P 只损失流畅度，丢 I 会断参考链）
                self.status["q_drops"] = self.status.get("q_drops", 0) + 1
                return
            try:
                self._q.put_nowait(p)
                self.status["q_size"] = self._q.qsize()
            except queue.Full:
                self.status["q_drops"] = self.status.get("q_drops", 0) + 1
                if not _is_i:
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        pass
                try:
                    self._q.put_nowait(p)
                except queue.Full:
                    pass

    def _feed_stream(self, chunk: bytes, ctx):
        buf = self._buf
        buf.extend(chunk)
        while True:
            pos = -1
            limit = min(len(buf) - 32, 8192)
            for i in range(limit + 1):
                if struct.unpack_from("<I", buf, i)[0] in KNOWN_FLAGS:
                    pos = i
                    break
            if pos < 0:
                if len(buf) > 64:
                    del buf[:-32]
                return
            if pos:
                del buf[:pos]
            if len(buf) < 32:
                return
            flag, length, pts, ftype, fcount, online, codec, res = struct.unpack_from("<IIIIIIII", buf, 0)
            if length == 0 or length > 4_000_000:
                del buf[:4]
                continue
            if len(buf) < 32 + length:
                return
            payload = bytes(buf[32:32 + length])
            del buf[:32 + length]
            if flag not in VIDEO_FLAGS or codec not in (3, 5):
                continue
            key = (flag, length, pts, ftype, fcount)
            if key in self._seen:
                continue
            self._seen.append(key)
            self.status["frames"] += 1
            self.status["last_frame_at"] = time.time()
            self.status["last_pts"] = pts
            if self.recorder is not None:
                self.recorder.feed(payload)
                self._sync_backup_status()
            try:
                self._ff.stdin.write(payload)
            except Exception as ex:  # noqa: BLE001
                self.status["errors"] += 1
                _LOGGER.debug("ffmpeg 管道写入失败: %s", ex)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the PTZ panel card and import local YAML credentials."""
    global _CARD_REGISTERED
    if not _CARD_REGISTERED and hasattr(hass, "http") and hass.http:
        card_file = os.path.join(os.path.dirname(__file__), "www", "qianniao_ptz_card.js")
        if os.path.isfile(card_file):
            await hass.http.async_register_static_paths(
                [StaticPathConfig(CARD_PATH, card_file, False)]
            )
            _CARD_REGISTERED = True
    opts = config.get(DOMAIN)
    if opts:
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(opts)
            )
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = {**entry.data, **entry.options}
    host = data.get("host")
    password = data.get("password")
    if not host or not password:
        _LOGGER.error("请在集成设置中填写 host 与 password")
        return False
    hub = CameraHub(hass, str(host), str(password), str(data.get("did", "")))
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub
    hass.data[DOMAIN]["hub"] = hub
    if "playback" not in hass.data[DOMAIN]:
        playback = BackupPlayback(
            hass,
            None,
            str(data.get("webdav_folder") or DEFAULT_WEBDAV_FOLDER),
            cache_name="qianniao_playback",
            default_duration=float(data.get("segment_seconds", 30)),
            transcode_hevc=True,
        )
        hass.data[DOMAIN]["playback"] = playback
        register_playback_views(hass, playback, DOMAIN)
    if data.get("webdav_url"):
        hub.configure_backup(data, enable=bool(data.get("backup_enabled", False)))
    hub.start()

    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=DEVICE_INFO["identifiers"],
        name=DEVICE_INFO["name"],
        manufacturer=DEVICE_INFO["manufacturer"],
        model=DEVICE_INFO["model"],
        configuration_url=DEVICE_INFO["configuration_url"],
    )

    async def handle_ptz(call):
        duration = float(call.data.get("duration", 0.6))
        await hass.async_add_executor_job(hub.ptz, call.data.get("direction", "stop"), duration)

    async def handle_ptz_start(call):
        await hass.async_add_executor_job(hub.ptz_start, call.data.get("direction", "stop"))

    async def handle_ptz_stop(call):
        await hass.async_add_executor_job(hub.ptz_stop)

    async def handle_backup_now(call):
        await hass.async_add_executor_job(hub.backup_now)

    async def handle_refresh_settings(call):
        await hass.async_add_executor_job(hub.refresh_settings)

    async def handle_set_settings(call):
        key = str(call.data.get("key", ""))
        value = call.data.get("value")
        mapping = {
            "sensitivity": "set_sensitivity",
            "motion_detect": "set_motion_detect",
            "speaker_alarm": "set_speaker_alarm",
            "night_vision": "set_night_vision",
            "person_detect": "set_person_detect",
            "motion_tracking": "set_motion_tracking",
            "link_tracking": "set_link_tracking",
            "volume": "set_volume",
            "alarm_sound": "set_alarm_sound",
            "talk": "set_talk",
            "video_flip": "set_video_flip",
            "alarm_interval": "set_alarm_interval",
        }
        method = mapping.get(key)
        if not method:
            raise HomeAssistantError(f"未知设置项: {key}")
        await hass.async_add_executor_job(getattr(hub, method), value)

    async def handle_playback_days(call):
        now = dt.datetime.now()
        days = await hass.async_add_executor_job(
            hub.playback_days,
            int(call.data.get("year", now.year)),
            int(call.data.get("month", now.month)),
        )
        return {"days": days}

    async def handle_playback_events(call):
        now = dt.datetime.now()
        events = await hass.async_add_executor_job(
            hub.playback_events,
            int(call.data.get("year", now.year)),
            int(call.data.get("month", now.month)),
            int(call.data.get("day", now.day)),
            int(call.data.get("channel", 0)),
        )
        return {"events": events}

    async def handle_playback_start(call):
        await hass.async_add_executor_job(hub.playback_start, dict(call.data.get("event") or {}))

    async def handle_playback_stop(call):
        await hass.async_add_executor_job(hub.playback_stop)

    async def handle_playback_today(call):
        now = dt.datetime.now()
        days = await hass.async_add_executor_job(hub.playback_days, now.year, now.month)
        if now.day in days:
            await hass.async_add_executor_job(
                hub.playback_events, now.year, now.month, now.day
            )
        return {"days": days}

    for name, handler, schema in (
        ("ptz", handle_ptz, vol.Schema({vol.Required("direction"): str, vol.Optional("duration", default=0.6): vol.Coerce(float)})),
        ("ptz_start", handle_ptz_start, vol.Schema({vol.Required("direction"): str})),
        ("ptz_stop", handle_ptz_stop, vol.Schema({})),
        ("backup_now", handle_backup_now, vol.Schema({})),
        ("refresh_settings", handle_refresh_settings, vol.Schema({})),
        ("set_settings", handle_set_settings, vol.Schema({vol.Required("key"): str, vol.Required("value"): vol.Any(str, int, bool)})),
        ("playback_days", handle_playback_days, vol.Schema({vol.Optional("year"): int, vol.Optional("month"): int})),
        ("playback_events", handle_playback_events, vol.Schema({vol.Optional("year"): int, vol.Optional("month"): int, vol.Optional("day"): int, vol.Optional("channel", default=0): int})),
        ("playback_start", handle_playback_start, vol.Schema({vol.Optional("event"): dict})),
        ("playback_stop", handle_playback_stop, vol.Schema({})),
        ("playback_today", handle_playback_today, vol.Schema({})),
    ):
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, handler, schema=schema)
    await hass.config_entries.async_forward_entry_setups(entry, list(PLATFORMS))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, list(PLATFORMS))
    if unloaded:
        hub = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if hub:
            hub.stop()
        if hass.data.get(DOMAIN, {}).get("hub") is hub:
            hass.data[DOMAIN].pop("hub", None)
    return unloaded
