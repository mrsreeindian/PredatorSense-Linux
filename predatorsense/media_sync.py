"""Linux MPRIS2 media monitor and multi-tier album art color extraction."""

from __future__ import annotations

import base64
from collections import OrderedDict
import colorsys
import http.client
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

_STDLIB_URLOPEN = urllib.request.urlopen
_IPV6_CONNECT_TIMEOUT_S = 0.6
_ipv6_broken_until: float = 0.0


def _create_fast_connection(
    address: Tuple[str, int],
    timeout: float = 4.0,
    source_address: Optional[Tuple[str, int]] = None,
) -> socket.socket:
    """Connect with a short IPv6 probe (~0.6s) and immediate IPv4 fallback."""
    global _ipv6_broken_until
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    v4_infos = [i for i in infos if i[0] == socket.AF_INET]
    v6_infos = [i for i in infos if i[0] == socket.AF_INET6]

    now = time.monotonic()
    if now < _ipv6_broken_until and v4_infos:
        ordered = v4_infos
    else:
        ordered = v6_infos + v4_infos if (v6_infos or v4_infos) else infos

    last_err: Optional[OSError] = None
    for family, socktype, proto, _canon, sockaddr in ordered:
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(family, socktype, proto)
            hop_timeout = min(timeout, _IPV6_CONNECT_TIMEOUT_S) if (family == socket.AF_INET6 and v4_infos) else timeout
            sock.settimeout(hop_timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(timeout)
            return sock
        except OSError as exc:
            last_err = exc
            if family == socket.AF_INET6 and v4_infos:
                _ipv6_broken_until = time.monotonic() + 60.0
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    if last_err is not None:
        raise last_err
    raise OSError(f"No addresses resolved for {host}:{port}")


class _FastHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = _create_fast_connection((self.host, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()


class _FastHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        raw_sock = _create_fast_connection((self.host, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = raw_sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        ctx = getattr(self, "_context", None) or ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw_sock, server_hostname=server_hostname)


class _FastHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_FastHTTPConnection, req)


class _FastHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_FastHTTPSConnection, req)


_FAST_OPENER = urllib.request.build_opener(_FastHTTPHandler(), _FastHTTPSHandler())


def _http_get_bytes(url: str, headers: Dict[str, str], timeout: float) -> bytes:
    """Fetch URL bytes, using fast IPv4 fallback in production while honoring mocked urlopen in tests."""
    req = urllib.request.Request(url, headers=headers)
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    with _FAST_OPENER.open(req, timeout=timeout) as resp:
        return resp.read()

try:
    from PIL import Image as _PilImage
except Exception:  # pragma: no cover - optional dependency
    _PilImage = None  # type: ignore[assignment]

try:
    from PySide6.QtGui import QImage as _QtImage
except Exception:  # pragma: no cover - optional headless fallback
    _QtImage = None  # type: ignore[assignment]

RGBTuple = Tuple[int, int, int]

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "image/*",
}
_HTTP_TIMEOUT_S = 4.0
_OEMBED_TIMEOUT_S = 4.0
_MAX_CACHE_ENTRIES = 32
_MIN_DIST_SQ = 36 * 36  # 1296

_YT_WATCH_RE = re.compile(
    r"(?:https?://)?(?:(?:www|m|music)\.)?(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/)|youtu\.be/)([A-Za-z0-9_-]{6,15})"
)
_SPOTIFY_TRACK_URL_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z-]+/)?track/([A-Za-z0-9]+)"
)
_SPOTIFY_TRACK_URI_RE = re.compile(r"^spotify:track:([A-Za-z0-9]+)$")


def enhance_rgb_for_leds(r: int, g: int, b: int) -> RGBTuple:
    """Boost saturation and floor value slightly so album colors pop on keyboard LEDs."""
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    s_b = min(1.0, s * 1.15 + 0.05) if s > 0.05 else s
    v_b = min(1.0, max(0.35, v * 1.10))
    rn, gn, bn = colorsys.hsv_to_rgb(h, s_b, v_b)
    return (
        max(0, min(255, round(rn * 255))),
        max(0, min(255, round(gn * 255))),
        max(0, min(255, round(bn * 255))),
    )


def _prettify_player_name(bus_name: str) -> str:
    low = bus_name.lower()
    known = (
        ("spicetify", "Spicetify"),
        ("spotify", "Spotify"),
        ("cider", "Cider"),
        ("rhythmbox", "Rhythmbox"),
        ("strawberry", "Strawberry"),
        ("elisa", "Elisa"),
        ("amberol", "Amberol"),
        ("lollypop", "Lollypop"),
        ("deadbeef", "DeaDBeeF"),
        ("audacious", "Audacious"),
        ("vlc", "VLC"),
        ("mpv", "MPV"),
        ("firefox", "Firefox"),
        ("zen", "Zen"),
        ("chromium", "Chromium"),
        ("chrome", "Chrome"),
        ("brave", "Brave"),
        ("vivaldi", "Vivaldi"),
        ("edge", "Edge"),
        ("opera", "Opera"),
    )
    for key, label in known:
        if key in low:
            return label
    suffix = bus_name.replace("org.mpris.MediaPlayer2.", "")
    base = suffix.split(".")[0].strip()
    return base.capitalize() if base else "Media Player"


def resolve_fallback_art_url(track_url: str) -> str:
    """Derive a deterministic cover URL from YouTube or Spotify track URLs when mpris:artUrl is missing."""
    if not track_url:
        return ""
    yt_m = _YT_WATCH_RE.search(track_url)
    if yt_m:
        vid = yt_m.group(1)
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    sp_uri = _SPOTIFY_TRACK_URI_RE.match(track_url.strip())
    if sp_uri:
        return f"https://open.spotify.com/track/{sp_uri.group(1)}"
    sp_url = _SPOTIFY_TRACK_URL_RE.search(track_url)
    if sp_url:
        return f"https://open.spotify.com/track/{sp_url.group(1)}"
    return ""


class LinuxMprisMonitor:
    """Query active MPRIS2 media players over session D-Bus / playerctl and extract 4-zone album palettes."""

    _DEDICATED_PLAYERS = (
        "spotify",
        "spicetify",
        "cider",
        "vlc",
        "mpv",
        "rhythmbox",
        "strawberry",
        "elisa",
        "amberol",
        "lollypop",
        "deadbeef",
        "audacious",
    )
    _BROWSER_PLAYERS = (
        "firefox",
        "zen",
        "chrome",
        "chromium",
        "brave",
        "vivaldi",
        "edge",
        "opera",
    )

    def __init__(
        self,
        on_palette_ready: Optional[Callable[[List[RGBTuple]], None]] = None,
    ) -> None:
        self._art_cache: "OrderedDict[str, List[RGBTuple]]" = OrderedDict()
        self._oembed_cache: Dict[str, str] = {}
        self._pending_urls: set[str] = set()
        self._failed_urls: Dict[str, Tuple[int, float]] = {}
        self._cache_lock = threading.Lock()
        self._last_track = "No Media Playing"
        self._last_art_url = ""
        self._last_track_url = ""
        self._last_palette: Optional[List[RGBTuple]] = None
        self._on_palette_ready = on_palette_ready
        self._signal_sub_id: Optional[int] = None
        self._signal_conn: Any = None
        self._dirty_from_signal: bool = False

        self.last_source: str = ""
        self.last_art_status: str = "No media art — using theme"
        self.last_error: str = ""

    @property
    def last_track(self) -> str:
        return self._last_track

    @classmethod
    def _score_player(cls, bus_name: str, status: str, title: str, art_url: str) -> int:
        low = bus_name.lower()
        is_dedicated = any(p in low for p in cls._DEDICATED_PLAYERS)
        is_browser = any(p in low for p in cls._BROWSER_PLAYERS)
        is_playerctld = "playerctld" in low

        if not title:
            if status == "Playing" and art_url:
                score = 120
                if is_dedicated:
                    score += 20
                elif is_browser:
                    score += 5
                if is_playerctld:
                    score -= 15
                return score
            return -1

        score = 200 if status == "Playing" else (40 if status == "Paused" else 10)
        if art_url:
            score += 50
        if is_dedicated:
            score += 20
        elif is_browser:
            score += 5
        if is_playerctld:
            score -= 15
        return score

    def _ensure_signal_subscription(self, conn: Any) -> None:
        if self._signal_sub_id is not None or not hasattr(conn, "signal_subscribe"):
            return
        try:
            def _on_props_changed(*_args: Any) -> None:
                self._dirty_from_signal = True

            self._signal_conn = conn
            self._signal_sub_id = conn.signal_subscribe(
                None,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player",
                0,
                _on_props_changed,
            )
        except Exception:
            self._signal_sub_id = None

    def get_cached_palette(self) -> Optional[List[RGBTuple]]:
        if not self._last_art_url:
            return None
        with self._cache_lock:
            pal = self._art_cache.get(self._last_art_url)
            if pal is not None:
                self._art_cache.move_to_end(self._last_art_url)
                self._last_palette = pal
                src = self.last_source or "Media"
                self.last_art_status = f"{src} • Album art synced"
            return pal

    def _can_attempt_fetch(self, key: str) -> bool:
        now = time.monotonic()
        with self._cache_lock:
            if key in self._art_cache or key in self._pending_urls:
                return False
            fail_info = self._failed_urls.get(key)
            if fail_info is not None:
                _attempts, retry_after = fail_info
                if now < retry_after:
                    return False
        return True

    def _record_failure(self, key: str, err: str) -> None:
        now = time.monotonic()
        self.last_error = err
        with self._cache_lock:
            attempts, _ = self._failed_urls.get(key, (0, 0.0))
            attempts += 1
            backoff = min(30.0, 1.5 * (2 ** min(attempts - 1, 4)))
            self._failed_urls[key] = (attempts, now + backoff)

    def _clear_failure(self, key: str) -> None:
        with self._cache_lock:
            self._failed_urls.pop(key, None)

    def _fetch_spotify_oembed_url(self, track_url: str) -> str:
        with self._cache_lock:
            cached = self._oembed_cache.get(track_url)
        if cached:
            return cached
        oembed_api = f"https://open.spotify.com/oembed?url={urllib.parse.quote(track_url, safe='')}"
        raw = _http_get_bytes(
            oembed_api,
            {"User-Agent": _HTTP_HEADERS["User-Agent"], "Accept": "application/json"},
            _OEMBED_TIMEOUT_S,
        )
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        thumb = str(payload.get("thumbnail_url") or "").strip()
        if thumb:
            with self._cache_lock:
                self._oembed_cache[track_url] = thumb
        return thumb

    def _fetch_art_async(self, art_url: str, fallback_track_url: str = "") -> None:
        if not self._can_attempt_fetch(art_url):
            return
        with self._cache_lock:
            if art_url in self._art_cache or art_url in self._pending_urls:
                return
            self._pending_urls.add(art_url)

        def _worker() -> None:
            pal: Optional[List[RGBTuple]] = None
            try:
                effective_url = art_url
                if _SPOTIFY_TRACK_URL_RE.match(art_url):
                    try:
                        thumb = self._fetch_spotify_oembed_url(art_url)
                        if thumb:
                            effective_url = thumb
                    except Exception as exc:
                        self._record_failure(art_url, f"oEmbed error: {exc}")
                        return

                pal = self._extract_palette(effective_url)
                if pal is None and fallback_track_url and fallback_track_url != effective_url:
                    fb = resolve_fallback_art_url(fallback_track_url)
                    if fb and _SPOTIFY_TRACK_URL_RE.match(fb):
                        try:
                            fb = self._fetch_spotify_oembed_url(fb)
                        except Exception:
                            fb = ""
                    if fb:
                        pal = self._extract_palette(fb)

                if pal is not None:
                    with self._cache_lock:
                        self._art_cache[art_url] = pal
                        self._art_cache.move_to_end(art_url)
                        while len(self._art_cache) > _MAX_CACHE_ENTRIES:
                            self._art_cache.popitem(last=False)
                        self._failed_urls.pop(art_url, None)
                    if art_url == self._last_art_url:
                        self._last_palette = pal
                        src = self.last_source or "Media"
                        self.last_art_status = f"{src} • Album art synced"
                    if self._on_palette_ready is not None:
                        try:
                            self._on_palette_ready(pal)
                        except Exception:
                            pass
                else:
                    self._record_failure(art_url, self.last_error or "Art fetch/decode returned None")
                    if art_url == self._last_art_url:
                        src = self.last_source or "Media"
                        self.last_art_status = f"{src} • Art unavailable (retrying)"
            finally:
                with self._cache_lock:
                    self._pending_urls.discard(art_url)

        threading.Thread(target=_worker, daemon=True).start()

    def _resolve_candidates(
        self,
        candidates: List[Tuple[int, str, str, str, str, str]],
    ) -> Tuple[str, Optional[List[RGBTuple]]]:
        # Candidate tuple: (score, track_lbl, art_url, status, source_name, track_url)
        candidates.sort(key=lambda item: item[0], reverse=True)
        _sc, track_lbl, art_url, _status, source_name, track_url = candidates[0]

        if not art_url:
            for _sc2, _lbl2, alt_art, alt_st, _src2, alt_url in candidates[1:]:
                if alt_art and alt_st == "Playing":
                    art_url = alt_art
                    if not track_url:
                        track_url = alt_url
                    break

        if not art_url and track_url:
            art_url = resolve_fallback_art_url(track_url)

        self._last_track = track_lbl
        self.last_source = source_name
        self._last_track_url = track_url

        if art_url:
            self._last_art_url = art_url
            with self._cache_lock:
                cached = self._art_cache.get(art_url)
                if cached is not None:
                    self._art_cache.move_to_end(art_url)
            if cached is not None:
                self._last_palette = cached
                self.last_art_status = f"{source_name} • Album art synced"
                return track_lbl, cached

            if art_url.startswith(("http://", "https://")):
                self.last_art_status = f"{source_name} • Fetching art..."
                self._fetch_art_async(art_url, fallback_track_url=track_url)
                return track_lbl, self._last_palette

            pal = self._extract_palette(art_url)
            if pal is not None:
                self._last_palette = pal
                self.last_art_status = f"{source_name} • Album art synced"
                return track_lbl, pal

            # Local file failed (e.g. deleted Chromium temp file) -> try track_url fallback if any
            fb_url = resolve_fallback_art_url(track_url)
            if fb_url and fb_url != art_url:
                self._last_art_url = fb_url
                self.last_art_status = f"{source_name} • Fetching art..."
                self._fetch_art_async(fb_url, fallback_track_url=track_url)
                return track_lbl, self._last_palette

            self.last_art_status = f"{source_name} • No media art — using theme"
            return track_lbl, None

        self._last_art_url = ""
        self.last_art_status = f"{source_name} • No media art — using theme" if source_name else "No media art — using theme"
        return track_lbl, self._last_palette

    def _poll_playerctl(self) -> List[Tuple[int, str, str, str, str, str]]:
        candidates: List[Tuple[int, str, str, str, str, str]] = []
        pctl = shutil.which("playerctl")
        if not pctl:
            return candidates
        try:
            out = subprocess.check_output(
                [
                    pctl,
                    "-a",
                    "metadata",
                    "--format",
                    "{{playerName}}\t{{status}}\t{{title}}\t{{artist}}\t{{mpris:artUrl}}\t{{xesam:url}}",
                ],
                text=True,
                timeout=0.5,
            )
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 6:
                    pname, status, title, artist, art_url, track_url = (p.strip() for p in parts[:6])
                    bus_like = f"org.mpris.MediaPlayer2.{pname}" if pname else "playerctl"
                    src = _prettify_player_name(bus_like)
                elif len(parts) >= 4:
                    status, title, artist, art_url = (p.strip() for p in parts[:4])
                    track_url = parts[4].strip() if len(parts) >= 5 else ""
                    bus_like = "playerctl"
                    src = "Media Player"
                else:
                    continue
                eff_art = art_url or resolve_fallback_art_url(track_url)
                sc = self._score_player(bus_like, status, title, eff_art)
                if sc >= 0:
                    if title:
                        track_lbl = f"{title} — {artist}".strip(" —")
                    else:
                        url_path = urllib.parse.urlparse(track_url).path if track_url else ""
                        track_lbl = os.path.basename(url_path) or "Playing Media"
                    candidates.append((sc, track_lbl, art_url, status, src, track_url))
        except Exception:
            pass
        return candidates

    def poll_now_playing(self) -> Tuple[str, Optional[List[RGBTuple]]]:
        self._dirty_from_signal = False
        candidates: List[Tuple[int, str, str, str, str, str]] = []
        try:
            from gi.repository import Gio, GLib

            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._ensure_signal_subscription(conn)
            names_v = conn.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "ListNames",
                None,
                GLib.VariantType("(as)"),
                Gio.DBusCallFlags.NONE,
                400,
                None,
            )
            names = [n for n in names_v.unpack()[0] if n.startswith("org.mpris.MediaPlayer2.")]
            for bus_name in names:
                try:
                    props = conn.call_sync(
                        bus_name,
                        "/org/mpris/MediaPlayer2",
                        "org.freedesktop.DBus.Properties",
                        "GetAll",
                        GLib.Variant("(s)", ("org.mpris.MediaPlayer2.Player",)),
                        GLib.VariantType("(a{sv})"),
                        Gio.DBusCallFlags.NONE,
                        400,
                        None,
                    ).unpack()[0]
                except Exception:
                    continue
                status = str(props.get("PlaybackStatus", ""))
                meta = props.get("Metadata") or {}
                title = str(meta.get("xesam:title") or "").strip()
                artists = meta.get("xesam:artist") or []
                artist = ", ".join(str(a) for a in artists) if isinstance(artists, (list, tuple)) else str(artists or "")
                art_url = str(meta.get("mpris:artUrl") or "").strip()
                track_url = str(meta.get("xesam:url") or "").strip()
                eff_art = art_url or resolve_fallback_art_url(track_url)
                sc = self._score_player(bus_name, status, title, eff_art)
                if sc >= 0:
                    if title:
                        track_lbl = f"{title} — {artist}".strip(" —")
                    else:
                        url_path = urllib.parse.urlparse(track_url).path if track_url else ""
                        track_lbl = os.path.basename(url_path) or "Playing Media"
                    candidates.append((sc, track_lbl, art_url, status, _prettify_player_name(bus_name), track_url))
        except Exception:
            candidates = self._poll_playerctl()

        if candidates:
            return self._resolve_candidates(candidates)

        self.last_source = ""
        self.last_art_status = "No media art — using theme"
        return self._last_track, None

    @staticmethod
    def _rgb_dist_sq(c1: RGBTuple, c2: RGBTuple) -> int:
        return (c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2

    @staticmethod
    def _open_image_bytes(raw_bytes: bytes) -> Optional[Any]:
        if _PilImage is None or not raw_bytes:
            return None
        try:
            img = _PilImage.open(io.BytesIO(raw_bytes))
            img.load()
            return img
        except Exception:
            if _QtImage is None:
                return None
            qimg = _QtImage.fromData(raw_bytes)
            if qimg.isNull():
                return None
            qimg = qimg.convertToFormat(_QtImage.Format_RGBA8888)
            buf = bytes(qimg.bits())
            return _PilImage.frombytes("RGBA", (qimg.width(), qimg.height()), buf)

    def _extract_palette(self, art_url: str) -> Optional[List[RGBTuple]]:
        with self._cache_lock:
            if art_url in self._art_cache:
                self._art_cache.move_to_end(art_url)
                return self._art_cache[art_url]
        if _PilImage is None or not art_url:
            return None
        try:
            img: Optional[Any] = None
            if art_url.startswith("data:image/"):
                _hdr, sep, b64_payload = art_url.partition(",")
                if not sep or not b64_payload:
                    return None
                raw_bytes = base64.b64decode(urllib.parse.unquote(b64_payload))
                img = self._open_image_bytes(raw_bytes)
            else:
                parsed = urllib.parse.urlparse(art_url)
                if parsed.scheme == "file":
                    fpath = urllib.parse.unquote(parsed.path)
                    try:
                        img = _PilImage.open(fpath)
                        img.load()
                    except Exception:
                        img = self._open_image_bytes(Path(fpath).read_bytes())
                elif parsed.scheme in ("http", "https"):
                    raw_bytes = _http_get_bytes(art_url, dict(_HTTP_HEADERS), _HTTP_TIMEOUT_S)
                    img = self._open_image_bytes(raw_bytes)
                elif not parsed.scheme and os.path.isfile(art_url):
                    try:
                        img = _PilImage.open(art_url)
                        img.load()
                    except Exception:
                        img = self._open_image_bytes(Path(art_url).read_bytes())
                else:
                    return None

            if img is None:
                return None

            with img:
                img.thumbnail((64, 64))
                if img.mode in ("RGBA", "LA", "PA"):
                    rgba = img.convert("RGBA")
                    bg = _PilImage.new("RGBA", rgba.size, (18, 18, 22, 255))
                    alpha = rgba.getchannel("A")
                    if alpha.getextrema()[0] < 64:
                        px_iter = rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata()
                        opaque_px = [p[:3] for p in px_iter if p[3] >= 64]
                        if opaque_px:
                            small = _PilImage.new("RGB", (len(opaque_px), 1))
                            small.putdata(opaque_px)
                        else:
                            small = _PilImage.alpha_composite(bg, rgba).convert("RGB")
                    else:
                        small = _PilImage.alpha_composite(bg, rgba).convert("RGB")
                else:
                    small = img.convert("RGB")

                quant = small.quantize(colors=16)
                counts = quant.getcolors(maxcolors=256) or []
                pal = quant.getpalette() or []
                scored: List[Tuple[float, RGBTuple]] = []
                for cnt, idx in counts:
                    off = idx * 3
                    if off + 2 < len(pal):
                        r, g, b = pal[off], pal[off + 1], pal[off + 2]
                        _h, _sat, val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                        chroma = (max(r, g, b) - min(r, g, b)) / 255.0
                        val_weight = 1.0 if 0.15 <= val <= 0.95 else 0.10
                        chroma_weight = 0.01 + 4.0 * (chroma ** 1.5)
                        score = float(cnt) * chroma_weight * val_weight
                        scored.append((score, enhance_rgb_for_leds(r, g, b)))
                if not scored:
                    return None
                scored.sort(key=lambda item: item[0], reverse=True)

                chosen: List[RGBTuple] = []
                for _sc, col in scored:
                    if all(self._rgb_dist_sq(col, prev) >= _MIN_DIST_SQ for prev in chosen):
                        chosen.append(col)
                        if len(chosen) == 3:
                            break

                z2 = chosen[0]
                z1 = (z2[0] * 3 // 4, z2[1] * 3 // 4, z2[2] * 3 // 4)
                is_achromatic = (max(z2) - min(z2)) <= 15
                if len(chosen) > 1:
                    z3 = chosen[1]
                elif is_achromatic:
                    z3 = (max(0, z2[0] - 32), max(0, z2[1] - 32), max(0, z2[2] - 32))
                else:
                    h2, s2, v2 = colorsys.rgb_to_hsv(z2[0] / 255.0, z2[1] / 255.0, z2[2] / 255.0)
                    r3, g3, b3 = colorsys.hsv_to_rgb((h2 + 0.12) % 1.0, max(0.35, s2), v2)
                    z3 = (round(r3 * 255), round(g3 * 255), round(b3 * 255))

                if len(chosen) > 2:
                    z4 = chosen[2]
                elif is_achromatic:
                    z4 = (max(0, z2[0] - 64), max(0, z2[1] - 64), max(0, z2[2] - 64))
                else:
                    h2, s2, v2 = colorsys.rgb_to_hsv(z2[0] / 255.0, z2[1] / 255.0, z2[2] / 255.0)
                    r4, g4, b4 = colorsys.hsv_to_rgb((h2 - 0.14) % 1.0, max(0.35, s2), v2)
                    z4 = (round(r4 * 255), round(g4 * 255), round(b4 * 255))

                res = [z1, z2, z3, z4]
                with self._cache_lock:
                    self._art_cache[art_url] = res
                    self._art_cache.move_to_end(art_url)
                    while len(self._art_cache) > _MAX_CACHE_ENTRIES:
                        self._art_cache.popitem(last=False)
                return res
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None


AlbumArtSync = LinuxMprisMonitor
