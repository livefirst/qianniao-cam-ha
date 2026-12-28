"""Self-contained LAN-direct integration for QianNiao / V360 Pro dual-lens PTZ camera.

Uses only the Python standard library plus PyAV/Pillow bundled with Home Assistant.
No external daemon, ffmpeg process, relay container or cloud access is required.
"""
from __future__ import annotations

import collections
import logging
import socket
import struct
import threading
import time

import av
import voluptuous as vol
from PIL import Image

from homeassistant.config_entries import ConfigEntry, SOURCE_IMPORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

_LOGGER = logging.getLogger(__name__)

DOMAIN = "qianniao_cam"
PLATFORMS = ("camera", "button")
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


def _command_frame(cid: int, payload: bytes = b"") -> bytes:
    return struct.pack("<IIIIII", MAGIC, len(payload), cid, 0, 0, 0) + payload


def _login_payload(password: str) -> bytes:
    out = bytearray(72)
    p = password.encode()
    out[: len(p)] = p
    struct.pack_into("<I", out, 68, 0)
    return bytes(out)


class CameraHub:
    """Owns the UDP PPCS LAN session, HEVC decoder and PTZ transport."""

    def __init__(self, hass: HomeAssistant, host: str, password: str, did: str = ""):
        self.hass = hass
        self.host = host
        self.password = password
        self.did = did
        self._stop = threading.Event()
        self._sock = None
        self._peer = None
        self._tx = 0
        self._send_lock = threading.Lock()
        self._buf = bytearray()
        self._seen = collections.deque(maxlen=256)
        self._listeners = []
        self._decoded_window = collections.deque(maxlen=100)
        self.jpeg = None
        self.status = {
            "online": False,
            "login": None,
            "frames": 0,
            "decoded": 0,
            "fps": 0.0,
            "last_pts": 0,
            "last_ptz": None,
            "errors": 0,
        }

    def start(self):
        threading.Thread(target=self._run, name="qianniao_ppcs", daemon=True).start()

    def stop(self):
        self._stop.set()
        if self._sock:
            try:
                self._sock.sendto(F1_F0, self._peer)
                self._sock.close()
            except Exception:
                pass

    def add_listener(self, cb):
        self._listeners.append(cb)

    def _notify(self):
        for cb in self._listeners:
            try:
                self.hass.loop.call_soon_threadsafe(cb)
            except RuntimeError:
                pass

    def _run(self):
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as ex:  # noqa: BLE001
                self.status["errors"] += 1
                _LOGGER.warning("千鸟物联 LAN 会话中断: %s", ex)
            self.status["online"] = False
            self._buf = bytearray()
            self._stop.wait(2)

    def _open_socket(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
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
        body = bytes([0xD1, 0]) + struct.pack(">H", self._tx & 0xFFFF) + _command_frame(cid, payload)
        self._tx += 1
        self._send(F1_D0 + struct.pack(">H", len(body)) + body)

    def _keepalive(self):
        while not self._stop.is_set() and self._sock:
            self._send(F1_E0)
            self._stop.wait(0.45)

    def _session(self):
        did = self._open_socket()
        self.status["login"] = None
        threading.Thread(target=self._keepalive, daemon=True).start()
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
        _LOGGER.info("千鸟物联 LAN 直连已建立: %s", self.host)

        ctx = av.codec.CodecContext.create("hevc", "r")
        while not self._stop.is_set():
            try:
                d, _ = self._sock.recvfrom(65536)
            except socket.timeout:
                continue
            self._handle(d, ctx=ctx)

    def ptz(self, direction: str, duration: float = 0.6):
        name = str(direction).lower().replace("_", "-")
        if name not in DIRECTIONS:
            raise ValueError("未知云台方向: %s" % direction)
        code = DIRECTIONS[name]
        self._cmd(0x1001, struct.pack("<BBBBBBBB", code, 0x08, 0, 0, 0, 0, 0, 0))
        self.status["last_ptz"] = {"direction": name, "at": time.time()}
        if code != 0 and duration > 0:
            time.sleep(min(max(duration, 0.05), 5.0))
            self._cmd(0x1001, struct.pack("<BBBBBBBB", 0, 0x08, 0, 0, 0, 0, 0, 0))
        return self.status["last_ptz"]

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
            return
        if ch == 2 and not login_only and ctx is not None:
            self._feed_stream(p, ctx)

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
            key = (flag, length, pts, ftype)
            if key in self._seen:
                continue
            self._seen.append(key)
            self.status["frames"] += 1
            self.status["last_pts"] = pts
            try:
                for pkt in ctx.parse(payload):
                    for frame in ctx.decode(pkt):
                        img = frame.to_image()
                        if img.width > 1280:
                            ratio = 1280 / img.width
                            img = img.resize((1280, int(img.height * ratio)), Image.Resampling.BILINEAR)
                        import io
                        out = io.BytesIO()
                        img.save(out, format="JPEG", quality=82)
                        self.jpeg = out.getvalue()
                        self.status["decoded"] += 1
                        now = time.monotonic()
                        self._decoded_window.append(now)
                        while self._decoded_window and now - self._decoded_window[0] > 5:
                            self._decoded_window.popleft()
                        self.status["fps"] = round(len(self._decoded_window) / 5.0, 1)
                        self._notify()
            except Exception as ex:  # noqa: BLE001
                self.status["errors"] += 1
                _LOGGER.debug("HEVC 解码异常: %s", ex)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Import local YAML credentials into a UI config entry (setup wizard)."""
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
        direction = call.data.get("direction", "stop")
        duration = float(call.data.get("duration", 0.6))
        await hass.async_add_executor_job(hub.ptz, direction, duration)

    if not hass.services.has_service(DOMAIN, "ptz"):
        hass.services.async_register(DOMAIN, "ptz", handle_ptz)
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
    return unloaded
