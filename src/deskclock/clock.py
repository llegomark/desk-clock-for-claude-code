"""The GeekMagic SmallTV-Ultra (firmware Ultra-V9.0.54): an HTTP client, and the cache that keeps our GIFs on it.

The clock has one core for playing the animation and answering HTTP, so every request pauses the animation. Both
classes therefore send as few requests as they can.

Safety rules:

- Only one address is ever contacted: a private LAN IP literal over plain HTTP (loopback only for the tests' fake).
  Proxy settings are ignored and redirects are never followed. The one exception is the opt-in ``scan`` setting:
  when the clock doesn't answer, ``GET /v.json`` is sent to the private /24 around this computer's own address, to
  find the clock again.
- ``/set?clear=image`` empties the whole album, the owner's photos included. Nothing here can send it.
- Only our own files (``dc-<12 hex digits>.gif``) are ever written or deleted; another file whose name merely starts
  with ``dc-`` is someone else's. The picture that may be playing is never written over or deleted: a new picture
  goes to a new, content-derived name, and must be listed at its full size before anyone may show it.
"""

from __future__ import annotations

import hashlib
import html
import http.client
import ipaddress
import json
import re
import secrets
import socket
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import IO, Any, Final, TypedDict
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener

PREFIX: Final = "dc-"

NAME_RE: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}")
IMAGE_DIR: Final = "/image/"
PHOTO_ALBUM_THEME: Final = 3
LIST_MAX_AGE: Final = 300.0
"""Seconds a file listing is trusted, unless an error happens first."""

_MAX_ANSWER: Final = 4 * 1024 * 1024  # the clock's whole flash is about 3 MB
_LAN: Final = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
_LOOPBACK: Final = tuple(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128"))
_FORBIDDEN_PARAMS: Final = frozenset({"clear"})
# One file in the /filelist page: <tr><td>1</td><td><a href='/image/NAME'>NAME</a></td><td>KB</td>…
_ROW: Final = re.compile(
    r"<tr>\s*<td>\s*\d+\s*</td>\s*"
    r"<td>\s*<a\s+href=(['\"])/image/([^'\"]+)\1\s*>[^<]*</a>\s*</td>\s*"
    r"<td>\s*(\d{1,9})\s*</td>",
    re.IGNORECASE,
)


class ClockError(Exception):
    """The clock could not be reached, answered with an error or nonsense, or kept a damaged copy."""


class ClockFull(ClockError):
    """There is no room for the picture without touching files we must not touch."""


def parse_filelist(text: str) -> dict[str, int]:
    """The files on the clock's ``/filelist?dir=/image/`` page: name → size in KB (rounded, as the clock shows it)."""
    return {html.unescape(m.group(2)): int(m.group(3)) for m in _ROW.finditer(text)}


def _check_base_url(base_url: str, *, allow_loopback: bool) -> str:
    parts = urlsplit(base_url)
    if parts.scheme != "http":
        raise ValueError("the clock's address must start with http://")
    if parts.username is not None or parts.password is not None:
        raise ValueError("the clock's address must not hold a user name or password")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("the clock's address must be only http://<IP>[:port]")
    try:
        ip = ipaddress.ip_address(parts.hostname or "")
    except ValueError:
        raise ValueError("the clock's address must be an IP address, not a host name") from None
    port = parts.port  # raises ValueError for a bad port
    if port == 0:
        raise ValueError("port 0 is not a port")
    allowed = _LAN + _LOOPBACK if allow_loopback else _LAN
    if not any(ip in net for net in allowed):
        raise ValueError("the clock's address must be a private LAN address")
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"http://{host}" + (f":{port}" if port else "")


MODEL_NAME: Final = "SmallTV-Ultra"
MIN_MAJOR: Final = 9
"""Firmware Ultra-V9.x.y and later work for us."""
_FIRMWARE: Final = re.compile(r"Ultra-V(\d+)\.\d+\.\d+")
SCAN_TIMEOUT: Final = 0.5
SCAN_WORKERS: Final = 32


def is_supported(model: str, firmware: str) -> bool:
    """Whether a /v.json answer is a SmallTV-Ultra with firmware Ultra-V<major>.<minor>.<patch>, major 9 or more."""
    found = _FIRMWARE.fullmatch(firmware)
    return model == MODEL_NAME and found is not None and int(found.group(1)) >= MIN_MAJOR


def local_subnet_hosts(exclude: str = "") -> list[str]:
    """http://<IP> for every other host of the private /24 around this computer's own address ([] if it has none).

    The address is found by asking the system which one it would use towards a private address: a UDP connect()
    sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("10.254.254.254", 9))
            own = ipaddress.IPv4Address(sock.getsockname()[0])
        except (OSError, ValueError):
            return []
    if not any(own in net for net in _LAN):
        return []
    network = ipaddress.ip_network(f"{own}/24", strict=False)
    return [f"http://{ip}" for ip in network.hosts() if ip != own and f"http://{ip}" != exclude]


def probe(base_url: str, *, allow_loopback: bool = False, timeout: float = SCAN_TIMEOUT) -> bool:
    """Whether a supported clock answers /v.json at this address."""
    try:
        return is_supported(*Clock(base_url, timeout=timeout, allow_loopback=allow_loopback).model())
    except (ClockError, ValueError):
        return False


def scan(addresses: Iterable[str], check: Callable[[str], bool] = probe) -> list[str]:
    """The addresses (in the order given) where `check` finds a clock, asked in parallel."""
    addresses = list(addresses)
    if not addresses:
        return []
    with ThreadPoolExecutor(max_workers=min(SCAN_WORKERS, len(addresses))) as pool:
        return [a for a, ok in zip(addresses, pool.map(check, addresses), strict=True) if ok]


def find_clock(configured: str) -> list[str]:
    """The supported clocks on this computer's subnet, other than the configured address."""
    return scan(local_subnet_hosts(exclude=configured))


def check_address(base_url: str) -> str:
    """The clock's address as it will be used (http://<private LAN IP>[:port]); ValueError says what is wrong."""
    return _check_base_url(base_url, allow_loopback=False)


OUR_NAME: Final = re.compile(re.escape(PREFIX) + r"[0-9a-f]{12}\.gif")
"""The only files we write or delete: dc-, the first 12 hex digits of the picture's SHA-256, .gif. Any other file
belongs to someone else and is never touched."""


def remove_our_pictures(clock: Clock) -> int:
    """Delete every picture of ours (dc-<12 hex digits>.gif) from the clock; returns how many. Only once the clock
    plays another theme than the photo album: a picture that may be playing is never deleted."""
    if clock.settings().get("theme") == PHOTO_ALBUM_THEME:
        raise ClockError("the clock is still on its photo album theme: pick another theme on it first")
    names = sorted(name for name in clock.list_images() if OUR_NAME.fullmatch(name))
    for name in names:
        clock.delete(name)
    return len(names)


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError(f"not a picture name we use: {name!r}")


def _check_ours(name: str) -> None:
    _check_name(name)
    if not OUR_NAME.fullmatch(name):
        raise ValueError(f"{name!r} isn't ours ({PREFIX}<12 hex digits>.gif): never written or deleted")


def _image_path(name: str) -> str:
    return quote(IMAGE_DIR + name, safe="")


def _count(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{what} must be a whole number ≥ 0, not {value!r}")
    return value


class Settings(TypedDict):
    """The clock's own theme and album settings, as the service saves them while it drives the clock."""

    theme: int | None  # None: the clock didn't say (a brand-new clock has no /app.json)
    i_i: int
    autoplay: int


def checked_settings(saved: object) -> Settings:
    """Settings as Clock.settings() gives them and Clock.restore() takes them; ValueError says what is wrong."""
    if not isinstance(saved, dict):
        raise ValueError(f"not a JSON object: {type(saved).__name__}")
    theme = saved.get("theme")
    autoplay = _count(saved.get("autoplay"), "autoplay")
    if autoplay > 1:
        raise ValueError(f"autoplay must be 0 or 1, not {autoplay}")
    return {
        "theme": None if theme is None else _count(theme, "theme"),
        "i_i": _count(saved.get("i_i"), "i_i"),
        "autoplay": autoplay,
    }


class _NoRedirect(HTTPRedirectHandler):
    """Never follow a redirect: it arrives as an HTTPError with its 3xx code."""

    def redirect_request(
        self, req: Request, fp: IO[bytes], code: int, msg: str, headers: http.client.HTTPMessage, newurl: str
    ) -> Request | None:
        return None


class _NotFound(ClockError):
    pass


class Clock:
    """One SmallTV-Ultra at a private LAN address. Every method sends the fewest requests it can; every failure
    raises ClockError, and a bad argument raises ValueError before anything is sent."""

    def __init__(self, base_url: str, timeout: float = 10.0, allow_loopback: bool = False) -> None:
        self.base_url = _check_base_url(base_url, allow_loopback=allow_loopback)
        if not timeout > 0:
            raise ValueError("timeout must be more than 0 seconds")
        self.timeout = float(timeout)
        self._opener: OpenerDirector = build_opener(ProxyHandler({}), _NoRedirect())

    # Reading -------------------------------------------------------------------------------------------------------

    def model(self) -> tuple[str, str]:
        """The model and firmware, e.g. ("SmallTV-Ultra", "Ultra-V9.0.54")."""
        answer = self._json("/v.json")
        model, firmware = answer.get("m"), answer.get("v")
        if not isinstance(model, str) or not isinstance(firmware, str):
            raise ClockError("/v.json: no model or firmware")
        return model, firmware

    def space(self) -> tuple[int, int]:
        """(total, free) bytes of the clock's flash."""
        answer = self._json("/space.json")
        total, free = _field(answer, "total", "/space.json"), _field(answer, "free", "/space.json")
        if free > total:
            raise ClockError("/space.json: more free than total")
        return total, free

    def list_images(self) -> dict[str, int]:
        """Every file in /image/ (ours and others): name → size in KB."""
        return parse_filelist(self._request("/filelist?dir=" + IMAGE_DIR).decode("utf-8", errors="replace"))

    # Pictures ------------------------------------------------------------------------------------------------------

    def upload(self, name: str, data: bytes) -> None:
        """Store `data` as /image/<name>, then check the clock lists it at its full size. A copy listed at another
        size is deleted, and ClockError is raised. Never call this for the picture being shown.

        Reading the file back is no check on this firmware: on the owner's clock (Ultra-V9.0.54), downloads of more
        than a few KB were often cut off part-way while the stored file was whole. The clock answers an upload with
        its file list, so the size check usually costs no extra request."""
        _check_ours(name)
        if not data:
            raise ValueError("no picture to upload")
        boundary = "deskclock" + secrets.token_hex(16)
        while boundary.encode() in data:
            boundary = "deskclock" + secrets.token_hex(16)
        body = b"".join(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'.encode(),
                b"Content-Type: image/gif\r\n\r\n",
                data,
                f"\r\n--{boundary}--\r\n".encode(),
            )
        )
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        answer = self._request("/doUpload?dir=" + IMAGE_DIR, body=body, headers=headers, done_on_redirect=True)
        listed = parse_filelist(answer.decode("utf-8", "replace"))
        if name not in listed:  # no list in the answer (or it was cut short): ask for it
            listed = self.list_images()
        kb = listed.get(name)
        if kb is None:
            raise ClockError(f"{name}: not on the clock after the upload")
        if not _kb_matches(kb, len(data)):
            problem = f"{name}: the clock lists {kb} KB for a {len(data)}-byte picture"
            try:
                self.delete(name)
            except ClockError as e:
                raise ClockError(f"{problem}, and deleting the damaged copy failed") from e
            raise ClockError(f"{problem}; deleted the damaged copy")

    def show(self, name: str) -> None:
        """Play /image/<name> (the photo album theme must be on: see select_album)."""
        _check_name(name)
        self._request("/set?img=" + _image_path(name))

    def delete(self, name: str) -> None:
        """Delete /image/<name>, one of ours. Never call this for the picture being shown."""
        _check_ours(name)
        self._request("/delete?file=" + _image_path(name))

    # The clock's own settings --------------------------------------------------------------------------------------

    def settings(self) -> Settings:
        """The theme and album settings, as restore() takes them; the theme is None when the clock doesn't say (a
        brand-new clock has no /app.json)."""
        try:
            theme: int | None = _field(self._json("/app.json"), "theme", "/app.json")
        except _NotFound:
            theme = None
        album = self._json("/album.json")
        i_i, autoplay = _field(album, "i_i", "/album.json"), _field(album, "autoplay", "/album.json")
        return {"theme": theme, "i_i": i_i, "autoplay": autoplay}

    def select_album(self, current: Mapping[str, object]) -> None:
        """Select the photo album with autoplay off, given the settings() it has now: only what differs is sent."""
        if current.get("autoplay") != 0:
            self._set_album(_count(current.get("i_i"), "i_i"), 0)
        if current.get("theme") != PHOTO_ALBUM_THEME:
            self._set_theme(PHOTO_ALBUM_THEME)

    def restore(self, saved: object) -> None:
        """Put back what settings() gave: the album settings, then the theme (unless it was unknown)."""
        settings = checked_settings(saved)
        self._set_album(settings["i_i"], settings["autoplay"])
        if settings["theme"] is not None:
            self._set_theme(settings["theme"])

    def _set_album(self, i_i: int, autoplay: int) -> None:
        self._request(f"/set?i_i={i_i}&autoplay={autoplay}")

    def _set_theme(self, theme: int) -> None:
        self._request(f"/set?theme={theme}")

    # HTTP ----------------------------------------------------------------------------------------------------------

    def _json(self, path: str) -> dict[str, Any]:
        answer = self._request(path)
        try:
            value = json.loads(answer)
        except ValueError as e:
            raise ClockError(f"{path}: not JSON") from e
        if not isinstance(value, dict):
            raise ClockError(f"{path}: not a JSON object")
        return value

    def _request(
        self,
        path: str,
        *,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        done_on_redirect: bool = False,
    ) -> bytes:
        if _FORBIDDEN_PARAMS & {key.lower() for key in parse_qs(urlsplit(path).query, keep_blank_values=True)}:
            raise ValueError(f"refusing to send {path}: it would empty the clock's album")
        request = Request(
            self.base_url + path, data=body, headers=dict(headers or {}), method="GET" if body is None else "POST"
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                answer: bytes = response.read(_MAX_ANSWER + 1)
        except HTTPError as e:
            e.close()
            if done_on_redirect and 300 <= e.code < 400:
                return b""
            if e.code == 404:
                raise _NotFound(f"{path}: not found") from e
            raise ClockError(f"{path}: HTTP {e.code}") from e
        except (OSError, http.client.HTTPException) as e:
            raise ClockError(f"{path}: {e}") from e
        if len(answer) > _MAX_ANSWER:
            raise ClockError(f"{path}: answer too large")
        return answer


def _field(answer: Mapping[str, Any], key: str, path: str) -> int:
    try:
        return _count(answer.get(key), key)
    except ValueError as e:
        raise ClockError(f"{path}: {e}") from None


def _kb_matches(kb: int, size: int) -> bool:
    """Whether the clock's size in KB fits `size` bytes, however the firmware rounds."""
    return size // 1024 <= kb <= -(-size // 1024)


class Album:
    """Our pictures on the clock: a small cache of content-named files (``dc-<sha256[:12]>.gif``).

    It knows what is on the clock from one file listing (two requests) that it trusts for LIST_MAX_AGE seconds or
    until an error, and between listings it keeps the books itself from its own uploads and deletes. When room is
    needed it removes our least recently shown (or uploaded) files, never someone else's and never one that may be
    playing. Until this Album has shown a picture it cannot know which file is playing, so every file of ours it
    didn't upload itself counts as possibly playing; if one of those must go, it first shows a picture it keeps.
    """

    def __init__(
        self,
        clock: Clock,
        max_files: int = 14,
        max_bytes: int = 1_000_000,
        keep_free: int = 150_000,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_files < 1 or max_bytes < 1 or keep_free < 0:
            raise ValueError("max_files and max_bytes must be at least 1, keep_free at least 0")
        self.clock = clock
        self.max_files = max_files
        self.max_bytes = max_bytes
        self.keep_free = keep_free
        self._now = now
        self._files: dict[str, int] | None = None  # every file in /image/: name → KB, as listed or as we left it
        self._exact: dict[str, int] = {}  # our files whose exact size we know: we uploaded and checked them
        self._free = 0  # bytes free on the clock, as listed and then kept up to date by us
        self._listed_at = 0.0
        self._stale = True
        self._shown: str | None = None  # what we last showed, unless an error came after it
        self._known = False  # whether we have shown anything yet, i.e. know what is playing
        self._maybe_playing: set[str] = set()  # what we showed, or tried to show
        self._fresh: set[str] = set()  # put on the clock by us and never shown: can't be playing
        self._suspect: set[str] = set()  # an upload that failed may have left a damaged copy
        self._used: dict[str, int] = {}  # name → when last shown or uploaded (a counter)
        self._tick = 0
        self._uploads: deque[float] = deque()
        self._uploads_total = 0

    def name_for(self, data: bytes) -> str:
        return f"{PREFIX}{hashlib.sha256(data).hexdigest()[:12]}.gif"

    def on_clock(self, data: bytes) -> str | None:
        """The name of `data` on the clock, as far as we know without asking it; else None."""
        name = self.name_for(data)
        return name if self._files is not None and self._holds(name, len(data)) else None

    def keep(self, data: bytes) -> str | None:
        """Like on_clock(), and counts as a use: a picture kept ready (an alert sent ahead of time) is then not the
        next one evicted. No request."""
        name = self.on_clock(data)
        if name is not None:
            self._touch(name)
        return name

    @property
    def uploads_total(self) -> int:
        """Uploads tried since this Album was made, failed ones included. Unlike uploads_in_last_hour() it never
        drops one, so comparing it before and after ensure() tells whether ensure() uploaded."""
        return self._uploads_total

    def uploads_in_last_hour(self) -> int:
        """Uploads tried in the last hour, failed ones included (they wrote to the flash too)."""
        cutoff = self._now() - 3600
        while self._uploads and self._uploads[0] <= cutoff:
            self._uploads.popleft()
        return len(self._uploads)

    def ensure(self, data: bytes) -> str:
        """Make sure the clock has exactly `data` and return its name. Uploads only when needed, making room first.
        Raises ClockFull when there is no room, and ClockError when the clock fails."""
        if not data:
            raise ValueError("no picture")
        name = self.name_for(data)
        try:
            files = self._listing()
            if self._holds(name, len(data)):
                return name
            switch_to, victims = self._plan(files, name, len(data))
            if switch_to is not None:
                self.show(switch_to)
            for victim in victims:
                self._delete(victim)
            self._upload(name, data)
        except ClockError:
            self._failed()
            raise
        return name

    def show(self, name: str) -> None:
        """Play one of our pictures that is on the clock."""
        if not OUR_NAME.fullmatch(name):
            raise ValueError(f"{name!r} isn't one of our pictures")
        _check_name(name)
        try:
            files = self._listing()
            if name not in files or name in self._suspect:
                raise ClockError(f"{name} is not on the clock")
            if name != self._shown:
                self._maybe_playing.add(name)
                self._fresh.discard(name)
                self.clock.show(name)
                self._shown, self._known, self._maybe_playing = name, True, {name}
        except ClockError:
            self._failed()
            raise
        self._touch(name)

    # The books -----------------------------------------------------------------------------------------------------

    def _listing(self) -> dict[str, int]:
        if self._files is not None and not self._stale and self._now() - self._listed_at < LIST_MAX_AGE:
            return self._files
        files = self.clock.list_images()
        _total, free = self.clock.space()
        self._files, self._free, self._listed_at, self._stale = files, free, self._now(), False
        self._exact = {n: size for n, size in self._exact.items() if n in files and _kb_matches(files[n], size)}
        self._fresh = {n for n in self._fresh if n in files}
        self._suspect = {n for n in self._suspect if n in files}
        self._used = {n: t for n, t in self._used.items() if n in files}
        return files

    def _failed(self) -> None:
        self._stale = True  # read the listing again before trusting it
        self._shown = None  # and send the next show() even if it repeats the last one

    def _holds(self, name: str, size: int) -> bool:
        assert self._files is not None
        if name not in self._files or name in self._suspect:
            return False
        if name in self._exact:
            return self._exact[name] == size
        return _kb_matches(self._files[name], size)

    def _size(self, name: str) -> int:
        assert self._files is not None
        return self._exact.get(name, self._files[name] * 1024)

    def _may_be_playing(self, name: str) -> bool:
        return name in self._maybe_playing or (not self._known and name not in self._fresh)

    def _touch(self, name: str) -> None:
        self._tick += 1
        self._used[name] = self._tick

    def _plan(self, files: dict[str, int], name: str, size: int) -> tuple[str | None, list[str]]:
        """What to show first (if anything) and which of our files to delete so that `size` more bytes fit.
        Deletes nothing itself; raises ClockFull (or ClockError) when no plan works."""
        if size > self.max_bytes:
            raise ClockFull(f"{name} ({size} bytes) is bigger than the whole cache ({self.max_bytes} bytes)")
        damaged = name in files  # listed, but not with these bytes
        ours = sorted(
            (f for f in files if f != name and OUR_NAME.fullmatch(f)), key=lambda f: (self._used.get(f, 0), f)
        )
        count = len(ours)
        used = sum(self._size(f) for f in ours)
        free = self._free + (self._size(name) if damaged else 0)

        def evict(candidates: list[str]) -> list[str] | None:
            left, total, room = count, used, free
            victims: list[str] = []
            for f in candidates:
                if left + 1 <= self.max_files and total + size <= self.max_bytes and room - size >= self.keep_free:
                    return victims
                victims.append(f)
                left, total, room = left - 1, total - self._size(f), room + self._size(f)
            fits = left + 1 <= self.max_files and total + size <= self.max_bytes and room - size >= self.keep_free
            return victims if fits else None

        first = [name] if damaged else []
        if not (damaged and self._may_be_playing(name)):
            victims = evict([f for f in ours if not self._may_be_playing(f)])
            if victims is not None:
                return None, first + victims
        if self._known:
            if damaged and self._may_be_playing(name):
                raise ClockError(f"{name} on the clock is damaged but playing: show another picture first")
            raise ClockFull(f"no room for {name} without deleting the picture being shown or others' files")
        # Nothing shown yet, so any older file of ours may be playing. Show one we keep, then the rest may go. An
        # older file is the better choice: it may well be the one already playing, so nothing visibly changes,
        # whereas a fresh upload (an alert picture sent ahead, say) was never meant to be on screen yet.
        keepers = sorted(
            (f for f in ours if f not in self._suspect),
            key=lambda f: (f not in self._fresh, self._used.get(f, 0), f),
            reverse=True,  # older files first; in each group, the one eviction would reach last
        )
        if not keepers and damaged and self._may_be_playing(name):
            raise ClockError(f"{name} on the clock is damaged and may be playing, with nothing else to show")
        for keep in keepers:
            victims = evict([f for f in ours if f != keep])
            if victims is not None:
                return keep, first + victims
        raise ClockFull(f"no room for {name} without deleting what may be playing or others' files")

    def _delete(self, name: str) -> None:
        assert self._files is not None
        size = self._size(name)
        self.clock.delete(name)
        del self._files[name]
        self._free += size
        self._exact.pop(name, None)
        self._used.pop(name, None)
        self._fresh.discard(name)
        self._suspect.discard(name)
        self._maybe_playing.discard(name)

    def _upload(self, name: str, data: bytes) -> None:
        assert self._files is not None
        self._fresh.add(name)
        self._suspect.add(name)
        self._uploads.append(self._now())
        self._uploads_total += 1
        self.clock.upload(name, data)
        self._suspect.discard(name)
        self._files[name] = (len(data) + 512) // 1024
        self._exact[name] = len(data)
        self._free -= len(data)
        self._touch(name)
