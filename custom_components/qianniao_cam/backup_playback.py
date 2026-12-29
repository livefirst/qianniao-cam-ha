"""Read-only WebDAV backup playback proxy for Home Assistant.

Credentials stay inside Home Assistant; the browser only talks to HA's own
authenticated API. Segments are cached locally (with optional HEVC -> H.264
transcoding for browser compatibility) and served with HTTP Range support so
the HTML5 video player can seek smoothly.

Uses only the Python standard library plus the ffmpeg/ffprobe binaries that
ship with Home Assistant.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from datetime import timedelta
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import xml.etree.ElementTree as ET

from aiohttp import web
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.http.view import HomeAssistantView

_LOGGER = logging.getLogger(__name__)

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAME_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})\.mp4$")
SAFE_REL_RE = re.compile(r"^[A-Za-z0-9_./-]+\.mp4$")
CACHE_MAX_BYTES = 300 * 1024 * 1024


def _parse_http_date(value: str) -> float | None:
    if not value:
        return None
    try:
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(value).timestamp()
    except Exception:  # noqa: BLE001
        return None


class BackupPlayback:
    """Builds a wall-clock timeline over WebDAV MP4 segments and serves them."""

    def __init__(
        self,
        hass,
        client,
        remote_dir: str,
        cache_name: str,
        default_duration: float = 30.0,
        transcode_hevc: bool = False,
    ) -> None:
        self.hass = hass
        self.client = client
        self.remote_dir = str(remote_dir).strip("/")
        self._client_none_msg = "WebDAV 备份尚未配置"
        self.default_duration = max(1.0, float(default_duration))
        self.transcode_hevc = transcode_hevc
        self.cache_dir = hass.config.path(".cache", cache_name)
        self.files_dir = os.path.join(self.cache_dir, "files")
        self._durations_path = os.path.join(self.cache_dir, "durations.json")
        self._durations: dict[str, float] = {}
        self._cache_ready = False
        self._lock = threading.RLock()
        self._days_cache: tuple[float, list[str]] = (0.0, [])
        self._timeline_cache: dict[str, tuple[float, dict]] = {}
        self._files: dict[str, tuple[str, float]] = {}
        self._lock_file = threading.Lock()

    def _ensure_cache(self) -> None:
        """Create cache dirs lazily (called only from executor threads)."""
        if self._cache_ready:
            return
        os.makedirs(self.files_dir, exist_ok=True)
        self._load_durations()
        self._cache_ready = True

    def _load_durations(self) -> None:
        try:
            with open(self._durations_path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._durations = {str(k): float(v) for k, v in data.items()}
        except (OSError, ValueError, TypeError):
            self._durations = {}

    def _save_durations(self) -> None:
        try:
            tmp = self._durations_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._durations, f)
            os.replace(tmp, self._durations_path)
        except OSError:
            pass

    def _probe_duration(self, path: str) -> float | None:
        try:
            proc = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", path,
                ],
                capture_output=True,
                timeout=20,
                check=False,
            )
            return max(0.5, float(proc.stdout.decode().strip()))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    def _get_client(self):
        self._ensure_cache()
        if self.client is None:
            raise RuntimeError(self._client_none_msg)
        return self.client

    def _day_start(self, day: str) -> float:
        y, m, d = (int(x) for x in day.split("-"))
        return dt.datetime(y, m, d).timestamp()

    def days(self, force: bool = False) -> list[str]:
        with self._lock:
            now = time.monotonic()
            if not force and now - self._days_cache[0] < 60:
                return list(self._days_cache[1])
        try:
            raw = self._get_client().request("PROPFIND", self.remote_dir + "/")
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                return []
            raise
        found = set()
        for resp in ET.fromstring(raw):
            href = ""
            is_dir = False
            for child in resp:
                tag = child.tag.split("}")[-1]
                if tag == "href":
                    href = child.text or ""
                elif tag == "resourcetype":
                    is_dir = any(g.tag.split("}")[-1] == "collection" for g in child)
            if is_dir or not href:
                continue
            rel = self._get_client().rel_from_href(href).rstrip("/")
            name = rel.rsplit("/", 1)[-1]
            if DAY_RE.fullmatch(name):
                found.add(name)
        days = sorted(found)
        with self._lock:
            self._days_cache = (time.monotonic(), days)
        return list(days)

    def timeline(self, day: str, force: bool = False) -> dict:
        if not DAY_RE.fullmatch(day):
            raise ValueError("日期格式须为 YYYY-MM-DD")
        with self._lock:
            cached = self._timeline_cache.get(day)
            if cached and not force and time.monotonic() - cached[0] < 45:
                return cached[1]
        rows = self._get_client().list_files(f"{self.remote_dir}/{day}")
        base = self._day_start(day)
        items = []
        for rel, modified in rows:
            name = rel.rsplit("/", 1)[-1]
            m = NAME_RE.fullmatch(name)
            if not m:
                continue
            hh, mm, ss = (int(x) for x in m.groups())
            t_name = base + hh * 3600 + mm * 60 + ss
            t_mod = _parse_http_date(modified)
            # The filename is the upload time, a few seconds after the content ended.
            t_end = t_name - 3.0
            if t_mod is not None:
                t_end = min(t_end, t_mod - 1.0)
            duration = self._durations.get(rel, self.default_duration)
            items.append({
                "p": rel,
                "name": name,
                "t0": round(t_end - duration, 1),
                "t1": round(t_end, 1),
                "dur": round(duration, 2),
                "approx": rel not in self._durations,
            })
        items.sort(key=lambda x: x["t1"])
        segments = []
        for i, it in enumerate(items):
            gap = round(it["t0"] - items[i - 1]["t1"], 1) if i else 0.0
            it["gap"] = gap
            segments.append(it)
        result = {
            "day": day,
            "start": round(base, 1),
            "end": round(base + 86400 - 1, 1),
            "count": len(segments),
            "segments": segments,
        }
        with self._lock:
            self._timeline_cache[day] = (time.monotonic(), result)
        return result

    def _validate(self, rel: str, day: str | None = None) -> str:
        rel = str(rel or "").lstrip("/")
        if not SAFE_REL_RE.fullmatch(rel) or ".." in rel:
            raise ValueError("非法片段路径")
        prefix = self.remote_dir + "/"
        if not rel.startswith(prefix):
            raise ValueError("片段不属于本备份目录")
        if day and not rel.startswith(f"{prefix}{day}/"):
            raise ValueError("片段与所选日期不符")
        return rel

    def _cache_path(self, rel: str, h264: bool) -> str:
        digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()
        suffix = ".h264.mp4" if h264 else ".mp4"
        return os.path.join(self.files_dir, digest + suffix)

    def _prune_cache(self) -> None:
        try:
            entries = []
            total = 0
            for name in os.listdir(self.files_dir):
                path = os.path.join(self.files_dir, name)
                if os.path.isfile(path):
                    st = os.stat(path)
                    entries.append((st.st_mtime, st.st_size, path))
                    total += st.st_size
            if total <= CACHE_MAX_BYTES:
                return
            entries.sort()
            for _, size, path in entries:
                if total <= CACHE_MAX_BYTES * 0.8:
                    break
                try:
                    os.remove(path)
                except OSError:
                    continue
                total -= size
        except OSError:
            pass

    def local_file(self, rel: str, h264: bool = False) -> str:
        """Return a local cached MP4 path, downloading (and transcoding) on demand."""
        rel = self._validate(rel)
        h264 = bool(h264 and self.transcode_hevc)
        dest = self._cache_path(rel, h264)
        with self._lock_file:
            if os.path.isfile(dest) and os.path.getsize(dest) > 1024:
                return dest
            src = self._cache_path(rel, False)
            if not os.path.isfile(src) or os.path.getsize(src) <= 1024:
                data = self._get_client().request("GET", rel)
                tmp = src + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, src)
                dur = self._probe_duration(src)
                if dur:
                    self._durations[rel] = dur
                    self._save_durations()
                    with self._lock:
                        for ts, tl in list(self._timeline_cache.values()):
                            for seg in tl["segments"]:
                                if seg["p"] == rel:
                                    seg["dur"] = round(dur, 2)
                                    seg["t0"] = round(seg["t1"] - dur, 1)
                                    seg["approx"] = False
            if not h264:
                self._prune_cache()
                return src
            proc = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", src,
                    "-vf", "scale='min(960,iw)':-2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    dest,
                ],
                capture_output=True,
                timeout=180,
                check=False,
            )
            if proc.returncode != 0 or not os.path.isfile(dest):
                try:
                    if os.path.exists(dest):
                        os.remove(dest)
                except OSError:
                    pass
                raise RuntimeError(proc.stderr.decode(errors="replace")[:200] or "H.264 转码失败")
            self._prune_cache()
            return dest


def register_playback_views(hass, playback: BackupPlayback, url_prefix: str) -> None:
    """Register authenticated HA HTTP views under ``/api/<url_prefix>/...``."""

    class DaysView(HomeAssistantView):
        url = f"/api/{url_prefix}/backup/days"
        name = f"{url_prefix}:backup:days"
        requires_auth = True

        async def get(self, request: web.Request) -> web.Response:
            try:
                days = await hass.async_add_executor_job(playback.days, False)
            except Exception as ex:  # noqa: BLE001
                _LOGGER.warning("读取 WebDAV 日期目录失败: %s", ex)
                return self.json({"days": [], "error": str(ex)}, status_code=502)
            return self.json({"days": days})

    class TimelineView(HomeAssistantView):
        url = f"/api/{url_prefix}/backup/timeline"
        name = f"{url_prefix}:backup:timeline"
        requires_auth = True

        async def get(self, request: web.Request) -> web.Response:
            day = request.query.get("day", "")
            try:
                data = await hass.async_add_executor_job(playback.timeline, day, False)
            except ValueError as ex:
                return self.json({"error": str(ex)}, status_code=400)
            except Exception as ex:  # noqa: BLE001
                _LOGGER.warning("读取 WebDAV 时间轴失败: %s", ex)
                return self.json({"error": str(ex)}, status_code=502)
            return self.json(data)

    class SegmentView(HomeAssistantView):
        url = f"/api/{url_prefix}/backup/segment"
        name = f"{url_prefix}:backup:segment"
        requires_auth = True

        async def get(self, request: web.Request) -> web.Response:
            rel = request.query.get("p", "")
            day = request.query.get("day")
            h264 = request.query.get("h264", "1") not in ("0", "false", "False")
            try:
                path = await hass.async_add_executor_job(playback.local_file, rel, h264)
            except ValueError as ex:
                return self.json({"error": str(ex)}, status_code=400)
            except Exception as ex:  # noqa: BLE001
                _LOGGER.warning("读取 WebDAV 片段失败 %s: %s", rel, ex)
                return self.json({"error": str(ex)}, status_code=502)
            # web.FileResponse natively supports HTTP Range requests (206).
            return web.FileResponse(path, headers={"Content-Type": "video/mp4", "Cache-Control": "private, max-age=300"})

    class SignView(HomeAssistantView):
        url = f"/api/{url_prefix}/backup/sign"
        name = f"{url_prefix}:backup:sign"
        requires_auth = True

        async def get(self, request: web.Request) -> web.Response:
            rel = request.query.get("p", "")
            day = request.query.get("day", "")
            h264 = request.query.get("h264", "1") not in ("0", "false", "False")
            try:
                playback._validate(rel, day or None)
            except ValueError as ex:
                return self.json({"error": str(ex)}, status_code=400)
            path = f"/api/{url_prefix}/backup/segment?day={day}&p={rel}&h264={1 if h264 else 0}"
            signed = async_sign_path(hass, path, timedelta(hours=8))
            return self.json({"url": signed})

    hass.http.register_view(DaysView())
    hass.http.register_view(TimelineView())
    hass.http.register_view(SegmentView())
    hass.http.register_view(SignView())
