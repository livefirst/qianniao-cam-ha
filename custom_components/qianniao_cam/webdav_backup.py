"""WebDAV client and HEVC -> MP4 short-segment recorder.

Uses only the Python standard library and the ffmpeg binary bundled with
Home Assistant. HEVC packets are stream-copied into MP4 (no transcoding).
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

_LOGGER = logging.getLogger(__name__)


class WebDAVClient:
    """Minimal WebDAV client (MKCOL / PUT / PROPFIND / DELETE)."""

    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        verify_ssl: bool = True,
        timeout: int = 90,
    ) -> None:
        self.base = str(url).rstrip("/") + "/"
        self.username = username
        self.password = password
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._opener = self._build_opener()

    def _build_opener(self):
        ctx = None if self.verify_ssl else ssl._create_unverified_context()
        pm = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        pm.add_password(None, self.base, self.username, self.password)
        handlers = [urllib.request.HTTPBasicAuthHandler(pm)]
        if ctx is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        return urllib.request.build_opener(*handlers)

    def request(self, method: str, rel_path: str, data: bytes | None = None, content_type: str | None = None):
        url = self.base + str(rel_path).lstrip("/")
        headers = {}
        if content_type:
            headers["Content-Type"] = content_type
        if method == "PROPFIND":
            headers["Depth"] = "1"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        with self._opener.open(req, timeout=self.timeout) as resp:
            return resp.read()

    def test(self) -> bool:
        self.request("PROPFIND", "")
        return True

    def ensure_dir(self, rel_dir: str) -> None:
        parts = [p for p in str(rel_dir).strip("/").split("/") if p]
        cur = []
        for part in parts:
            cur.append(part)
            try:
                self.request("MKCOL", "/".join(cur) + "/")
            except urllib.error.HTTPError as ex:
                if ex.code not in (405, 301, 302):
                    raise

    def put(self, rel_path: str, data: bytes, content_type: str = "video/mp4") -> None:
        parent = str(rel_path).rsplit("/", 1)[0] if "/" in str(rel_path) else ""
        if parent:
            self.ensure_dir(parent)
        self.request("PUT", rel_path, data=data, content_type=content_type)

    def rel_from_href(self, href: str) -> str:
        """Convert a WebDAV href to a path relative to the configured base."""
        path = urllib.parse.unquote(urllib.parse.urlparse(href).path)
        base_path = urllib.parse.urlparse(self.base).path.rstrip("/")
        if base_path and (path == base_path or path.startswith(base_path + "/")):
            path = path[len(base_path):]
        return path.lstrip("/")

    def list_files(self, rel_dir: str) -> list[tuple[str, str]]:
        """Return (relative_path, lastmodified) for files directly under rel_dir."""
        try:
            raw = self.request("PROPFIND", rel_dir.rstrip("/") + "/")
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                return []
            raise
        root = ET.fromstring(raw)
        out = []
        for resp in root:
            href = ""
            modified = ""
            is_dir = False
            for child in resp:
                tag = child.tag.split("}")[-1]
                if tag == "href":
                    href = child.text or ""
                elif tag == "propstat":
                    for prop in child:
                        for item in prop:
                            ptag = item.tag.split("}")[-1]
                            if ptag in ("getlastmodified", "lastmodified"):
                                modified = item.text or ""
                            elif ptag == "resourcetype":
                                is_dir = any(g.tag.split("}")[-1] == "collection" for g in item)
            if href and not is_dir and not href.endswith("/"):
                out.append((self.rel_from_href(href), modified))
        return out

    def delete(self, rel_path: str) -> None:
        self.request("DELETE", rel_path)


def _parse_http_date(value: str) -> float | None:
    if not value:
        return None
    try:
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(value).timestamp()
    except Exception:  # noqa: BLE001
        return None


class HEVESegmentRecorder:
    """Collect raw HEVC access units and upload short MP4 segments to WebDAV."""

    def __init__(
        self,
        client: WebDAVClient,
        work_dir: str,
        remote_dir: str,
        segment_seconds: int = 30,
        retention_days: int = 7,
        ffmpeg: str = "ffmpeg",
    ) -> None:
        self.client = client
        self.work_dir = work_dir
        self.remote_dir = str(remote_dir).strip("/") or "qianniao_cam"
        self.segment_seconds = max(5, int(segment_seconds))
        self.retention_days = max(1, int(retention_days))
        self.ffmpeg = ffmpeg
        self.enabled = False
        self._lock = threading.Lock()
        self._raw = None
        self._raw_path = None
        self._frames = 0
        self._started = 0.0
        self._stop = threading.Event()
        self._upload_now = threading.Event()
        self.status = {
            "enabled": False,
            "segments": 0,
            "last_upload": None,
            "last_error": None,
            "pending_frames": 0,
        }
        os.makedirs(self.work_dir, exist_ok=True)
        threading.Thread(target=self._worker, name="qianniao_webdav", daemon=True).start()

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            if self.enabled == enabled:
                return
            self.enabled = enabled
            self.status["enabled"] = enabled
            if not enabled:
                self._close_raw()
            else:
                self._started = time.monotonic()
        if enabled:
            self._upload_now.set()

    def stop(self) -> None:
        self._stop.set()
        self._upload_now.set()

    def flush(self) -> None:
        self._upload_now.set()

    def feed(self, payload: bytes) -> None:
        if not payload or not self.enabled:
            return
        with self._lock:
            if self._raw is None:
                self._start_raw()
            try:
                self._raw.write(payload)
                self._frames += 1
                self.status["pending_frames"] = self._frames
            except OSError as ex:
                self.status["last_error"] = str(ex)
                self._close_raw()

    def _start_raw(self) -> None:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        self._raw_path = os.path.join(self.work_dir, f"seg_{stamp}_{os.getpid()}.hevc")
        self._raw = open(self._raw_path, "wb")
        self._frames = 0
        self._started = time.monotonic()

    def _close_raw(self) -> None:
        if self._raw:
            try:
                self._raw.close()
            except OSError:
                pass
            self._raw = None

    def _rotate(self, force: bool = False):
        if not force and time.monotonic() - self._started < self.segment_seconds:
            return None
        with self._lock:
            if self._raw is None or self._frames == 0:
                return None
            self._close_raw()
            path = self._raw_path
            frames = self._frames
            elapsed = max(0.5, time.monotonic() - self._started)
            self._raw_path = None
            self._frames = 0
            self.status["pending_frames"] = 0
            self._started = time.monotonic()
            if self.enabled:
                self._start_raw()
            return path, frames, elapsed

    def _worker(self) -> None:
        while not self._stop.is_set():
            wait = min(1.0, max(0.2, self.segment_seconds / 4))
            manual = self._upload_now.wait(wait)
            self._upload_now.clear()
            try:
                item = self._rotate(force=manual)
                if item:
                    self._finalize_and_upload(*item)
                if self.enabled and time.time() - self.status.get("_last_prune", 0) > 3600:
                    self.status["_last_prune"] = time.time()
                    self._prune()
            except Exception as ex:  # noqa: BLE001
                self.status["last_error"] = str(ex)
                _LOGGER.warning("千鸟 WebDAV 备份失败: %s", ex)

    def _finalize_and_upload(self, raw_path: str, frames: int, elapsed: float) -> None:
        mp4_path = raw_path[:-5] + ".mp4"
        fps = max(1, min(30, round(frames / elapsed)))
        try:
            proc = subprocess.run(
                [
                    self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-r", str(fps), "-i", raw_path,
                    "-c", "copy", "-movflags", "+faststart", mp4_path,
                ],
                capture_output=True,
                timeout=120,
                check=False,
            )
            if proc.returncode != 0 or not os.path.exists(mp4_path):
                raise RuntimeError(proc.stderr.decode(errors="replace")[:300] or "ffmpeg 封装失败")
            with open(mp4_path, "rb") as f:
                data = f.read()
            if len(data) < 1024:
                raise RuntimeError("生成的 MP4 过小，跳过上传")
            now = dt.datetime.now()
            rel = f"{self.remote_dir}/{now:%Y-%m-%d}/{now:%H%M%S}.mp4"
            self.client.put(rel, data)
            self.status["segments"] += 1
            self.status["last_upload"] = now.isoformat(timespec="seconds")
            self.status["last_error"] = None
            _LOGGER.debug("已备份 %s (%d 字节)", rel, len(data))
        finally:
            for p in (raw_path, mp4_path):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass

    def _prune(self) -> None:
        cutoff = time.time() - self.retention_days * 86400
        root = self.remote_dir.rstrip("/")
        try:
            date_dirs = self.client.request("PROPFIND", root + "/")
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                return
            raise
        for resp in ET.fromstring(date_dirs):
            href = ""
            for child in resp:
                if child.tag.split("}")[-1] == "href":
                    href = child.text or ""
                    break
            if not href or not href.endswith("/"):
                continue
            name = href.rstrip("/").rsplit("/", 1)[-1]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
                continue
            try:
                day = dt.datetime.strptime(name, "%Y-%m-%d").timestamp()
            except ValueError:
                continue
            if day < cutoff:
                try:
                    self.client.request("DELETE", self.client.rel_from_href(href))
                except Exception as ex:  # noqa: BLE001
                    _LOGGER.debug("清理远端旧目录失败 %s: %s", href, ex)
