"""The clock client and the picture cache, against a fake SmallTV-Ultra on 127.0.0.1 (tests/fakeclock.py)."""

from __future__ import annotations

import hashlib
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Iterator

import pytest
from fakeclock import REDIRECT_TARGET, FakeClock

from deskclock.clock import (
    Album,
    Clock,
    ClockError,
    ClockFull,
    is_supported,
    local_subnet_hosts,
    parse_filelist,
    probe,
    scan,
)

# One row of the real clock's /filelist?dir=/image/ page, as seen on the device.
DEVICE_ROW = (
    "<tr><td>1</td><td><a href='/image/ezgif-1-795e37b516.jpg'>ezgif-1-795e37b516.jpg</a></td><td>21</td>"
    "<td><input type='button' class='btndel' onclick=\"deletef('/image/ezgif-1-795e37b516.jpg')\" value='Delete'>"
    "</td><td><input type='button' class='btndel' onclick=\"setgif('/image/ezgif-1-795e37b516.jpg')\" value='Set'>"
    "</td></tr>"
)
OWNER_PHOTO = "ezgif-1-795e37b516.jpg"

LIST = "GET /filelist?dir=/image/"
SPACE = "GET /space.json"
UPLOAD = "POST /doUpload?dir=/image/"


class Ticker:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def pic(tag: str, size: int = 2_000) -> bytes:
    """A distinct stand-in for a GIF, holding every byte value (CR, LF, NUL…) so the transfer must be exact."""
    head = b"GIF89a" + tag.encode() + b"|"
    return (head + bytes(range(256)) * (size // 256 + 1))[:size]


def named(data: bytes) -> str:
    return "dc-" + hashlib.sha256(data).hexdigest()[:12] + ".gif"


def connect(fake: FakeClock, timeout: float = 5.0) -> Clock:
    return Clock(fake.url, timeout=timeout, allow_loopback=True)


def dead_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def deletes(fake: FakeClock) -> list[str]:
    return [line for line in fake.log if line.startswith("GET /delete")]


@pytest.fixture
def fake() -> Iterator[FakeClock]:
    with FakeClock() as f:
        yield f


@pytest.fixture
def clock(fake: FakeClock) -> Clock:
    return connect(fake)


@pytest.fixture
def ticker() -> Ticker:
    return Ticker()


# The address ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://8.8.8.8",  # public
        "http://clock.local",  # a host name, not an IP
        "http://localhost:8080",
        "https://192.168.0.50",
        "ftp://192.168.0.50",
        "192.168.0.50",
        "http://127.0.0.1:8080",  # loopback needs the flag
        "http://[::1]:8080",
        "http://169.254.10.20",  # link-local
        "http://100.64.0.1",  # carrier-grade NAT
        "http://0.0.0.0",
        "http://[2001:db8::17]",  # public IPv6
        "http://user:pw@192.168.0.50",
        "http://192.168.0.50/admin",
        "http://192.168.0.50/?x=1",
        "http://192.168.0.50#top",
        "http://192.168.0.50:0",
        "http://192.168.0.50:99999",
        "http://3232235793",  # 192.168.0.50 as one number
        "http://0300.0250.1.17",  # octal spelling
    ],
)
def test_refuses_addresses_that_arent_a_lan_ip(url: str) -> None:
    with pytest.raises(ValueError):
        Clock(url)


@pytest.mark.parametrize("url", ["http://localhost:8080", "http://8.8.8.8", "https://127.0.0.1:8080"])
def test_loopback_flag_allows_only_loopback(url: str) -> None:
    with pytest.raises(ValueError):
        Clock(url, allow_loopback=True)


@pytest.mark.parametrize(
    ("url", "base"),
    [
        ("http://192.168.0.50", "http://192.168.0.50"),
        ("http://10.0.0.5:8080/", "http://10.0.0.5:8080"),
        ("http://172.16.3.4", "http://172.16.3.4"),
        ("http://[fd00::17]:81", "http://[fd00::17]:81"),
    ],
)
def test_accepts_lan_ip(url: str, base: str) -> None:
    assert Clock(url).base_url == base


def test_loopback_allowed_with_flag() -> None:
    assert Clock("http://127.0.0.1:8080", allow_loopback=True).base_url == "http://127.0.0.1:8080"


def test_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError):
        Clock("http://192.168.0.50", timeout=0)


# Reading the clock ------------------------------------------------------------------------------------------------


def test_model(fake: FakeClock, clock: Clock) -> None:
    assert clock.model() == ("SmallTV-Ultra", "Ultra-V9.0.54")
    assert fake.log == ["GET /v.json"]


def test_space(fake: FakeClock, clock: Clock) -> None:
    assert clock.space() == (3_121_152, 1_146_380)
    assert fake.log == [SPACE]


def test_parses_the_devices_file_list_row() -> None:
    assert parse_filelist(f"<html><body><table>{DEVICE_ROW}</table></body></html>") == {OWNER_PHOTO: 21}


def test_file_list_header_and_empty_table_hold_no_files() -> None:
    assert parse_filelist("<table><tr><th>No.</th><th>Name</th><th>Size(KB)</th><th></th><th></th></tr></table>") == {}


def test_fake_lists_files_in_the_devices_format() -> None:
    assert DEVICE_ROW in FakeClock(files={OWNER_PHOTO: b"x" * 21_504}).filelist_html()


def test_list_images(fake: FakeClock, clock: Clock) -> None:
    fake.files.update({OWNER_PHOTO: b"x" * 21_504, "dc-0123456789ab.gif": b"y" * 70_000, "IMG 7.JPG": b"z" * 1_500})
    assert clock.list_images() == {OWNER_PHOTO: 21, "dc-0123456789ab.gif": 68, "IMG 7.JPG": 1}
    assert fake.log == [LIST]


# Writing to the clock ---------------------------------------------------------------------------------------------

OURS = "dc-0123456789ab.gif"  # dc-, the first 12 hex digits of the picture's SHA-256, .gif


def test_upload_stores_exact_bytes_and_checks_the_listed_size(fake: FakeClock, clock: Clock) -> None:
    data = pic("a", 5_000)
    clock.upload(OURS, data)
    assert fake.files == {OURS: data}
    assert fake.log == [UPLOAD]  # the clock's answer to an upload is its file list: no read-back needed


def test_upload_lists_again_when_the_answer_holds_no_list(fake: FakeClock, clock: Clock) -> None:
    fake.answer_uploads_with(b"OK")
    clock.upload(OURS, pic("a", 5_000))
    assert fake.log == [UPLOAD, LIST]


def test_upload_short_copy_is_deleted_and_raises(fake: FakeClock, clock: Clock) -> None:
    fake.truncate_next_upload(1_000)
    with pytest.raises(ClockError):
        clock.upload(OURS, pic("a", 5_000))
    assert OURS not in fake.files
    assert fake.log == [UPLOAD, f"GET /delete?file=%2Fimage%2F{OURS}"]


def test_upload_answered_with_a_redirect_is_checked_not_followed(fake: FakeClock, clock: Clock) -> None:
    data = pic("a")
    fake.redirect_next()
    clock.upload(OURS, data)
    assert fake.files == {OURS: data}
    assert f"GET {REDIRECT_TARGET}" not in fake.log


def test_show(fake: FakeClock, clock: Clock) -> None:
    fake.files[OURS] = pic("a")
    clock.show(OURS)
    assert fake.img == f"/image/{OURS}"
    assert fake.log == [f"GET /set?img=%2Fimage%2F{OURS}"]


def test_delete(fake: FakeClock, clock: Clock) -> None:
    fake.files[OURS] = pic("a")
    clock.delete(OURS)
    assert fake.files == {}
    assert fake.log == [f"GET /delete?file=%2Fimage%2F{OURS}"]


@pytest.mark.parametrize(
    "name",
    [OWNER_PHOTO, "photo.gif", "dca.gif", "dc-a.gif", "dc-cat.gif", "dc-0123456789abc.gif", "dc-x-0123456789ab.gif"],
)
def test_never_writes_or_deletes_files_that_arent_ours(fake: FakeClock, clock: Clock, name: str) -> None:
    fake.files[name] = pic("owner")
    with pytest.raises(ValueError):
        clock.upload(name, pic("a"))
    with pytest.raises(ValueError):
        clock.delete(name)
    assert fake.log == []
    assert fake.files == {name: pic("owner")}


@pytest.mark.parametrize(
    "name",
    [
        "",
        "Dc-a.gif",
        "dc-a.gif?x=1",
        "dc-a.gif&clear=image",
        "../dc-a.gif",
        "dc-a/b.gif",
        ".dc-a.gif",
        "dc-a.gif\n",
        "dc-ä.gif",
        "dc-" + "a" * 39,
    ],
)
def test_bad_names_are_refused_before_any_request(fake: FakeClock, clock: Clock, name: str) -> None:
    for call in (clock.show, clock.delete, lambda n: clock.upload(n, pic("a"))):
        with pytest.raises(ValueError):
            call(name)
    assert fake.log == []


# Taking over the screen and giving it back ------------------------------------------------------------------------


def test_take_over_saves_then_selects_the_album() -> None:
    with FakeClock(theme=1, autoplay=1, i_i=5) as fake:
        clock = connect(fake)
        current = clock.settings()
        clock.select_album(current)
        assert current == {"theme": 1, "i_i": 5, "autoplay": 1}
        assert (fake.theme, fake.autoplay, fake.i_i) == (3, 0, 5)
        assert fake.log == ["GET /app.json", "GET /album.json", "GET /set?i_i=5&autoplay=0", "GET /set?theme=3"]


def test_take_over_a_new_clock_without_app_json() -> None:
    with FakeClock(theme=None) as fake:
        clock = connect(fake)
        current = clock.settings()
        clock.select_album(current)
        assert current["theme"] is None
        assert fake.theme == 3


def test_take_over_sends_nothing_it_needn_t() -> None:
    with FakeClock(theme=3, autoplay=0) as fake:
        clock = connect(fake)
        clock.select_album(clock.settings())
        assert fake.log == ["GET /app.json", "GET /album.json"]


def test_restore_sets_album_then_theme() -> None:
    with FakeClock(theme=3, autoplay=0, i_i=5) as fake:
        connect(fake).restore({"theme": 1, "i_i": 7, "autoplay": 1})
        assert (fake.theme, fake.autoplay, fake.i_i) == (1, 1, 7)
        assert fake.log == ["GET /set?i_i=7&autoplay=1", "GET /set?theme=1"]


def test_restore_skips_an_unknown_theme() -> None:
    with FakeClock(theme=3, autoplay=0) as fake:
        connect(fake).restore({"theme": None, "i_i": 5, "autoplay": 1})
        assert fake.theme == 3
        assert fake.log == ["GET /set?i_i=5&autoplay=1"]


@pytest.mark.parametrize(
    "saved",
    [
        {"theme": "1&clear=image", "i_i": 5, "autoplay": 1},
        {"theme": 1, "i_i": -1, "autoplay": 1},
        {"theme": 1, "i_i": 5, "autoplay": 2},
        {"theme": 1, "i_i": True, "autoplay": 1},
        {"theme": 1, "autoplay": 1},
    ],
)
def test_restore_refuses_bad_saved_settings(fake: FakeClock, clock: Clock, saved: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        clock.restore(saved)
    assert fake.log == []


# Failures ---------------------------------------------------------------------------------------------------------


def test_http_error_raises_clock_error(fake: FakeClock, clock: Clock) -> None:
    fake.fail_next()
    with pytest.raises(ClockError):
        clock.space()


@pytest.mark.parametrize("call", ["model", "space", "settings"])
def test_bad_json_raises_clock_error(fake: FakeClock, clock: Clock, call: str) -> None:
    fake.garble_next()
    with pytest.raises(ClockError):
        getattr(clock, call)()


def test_timeout_raises_clock_error(fake: FakeClock) -> None:
    fake.delay = 3.0
    started = time.monotonic()
    with pytest.raises(ClockError):
        connect(fake, timeout=0.3).model()
    assert time.monotonic() - started < 2.0


def test_clock_switched_off_raises_clock_error() -> None:
    with pytest.raises(ClockError):
        Clock(f"http://127.0.0.1:{dead_port()}", timeout=2.0, allow_loopback=True).model()


def test_redirects_are_not_followed(fake: FakeClock, clock: Clock) -> None:
    fake.redirect_next()
    with pytest.raises(ClockError):
        clock.model()
    assert fake.log == ["GET /v.json"]


def test_proxy_settings_are_ignored(fake: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    dead = f"http://127.0.0.1:{dead_port()}"
    for var in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(var, dead)
    for var in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(urllib.error.URLError):  # the setting does catch an ordinary urllib opener
        urllib.request.build_opener().open(fake.url + "/v.json", timeout=2)
    assert connect(fake).model() == ("SmallTV-Ultra", "Ultra-V9.0.54")
    assert fake.log == ["GET /v.json"]


# Never /set?clear=image -------------------------------------------------------------------------------------------


def test_fake_notices_clear_image(fake: FakeClock) -> None:
    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(fake.url + "/set?clear=image", timeout=2)
    assert fake.violations == ["/set?clear=image"]


@pytest.mark.parametrize("path", ["/set?clear=image", "/set?img=x&clear=image", "/set?CLEAR=image", "/set?%63lear=1"])
def test_last_guard_refuses_any_clear_request(fake: FakeClock, clock: Clock, path: str) -> None:
    # Nothing public can build such a path (names are checked first); this pins the guard under them all.
    with pytest.raises(ValueError):
        clock._request(path)
    assert fake.log == []


def test_clear_image_is_never_sent(fake: FakeClock, ticker: Ticker) -> None:
    fake.files[OWNER_PHOTO] = b"x" * 21_504
    clock = connect(fake)
    saved = clock.settings()
    clock.select_album(saved)
    album = Album(clock, max_files=2, now=ticker)
    for tag in "abcd":
        album.show(album.ensure(pic(tag)))
    fake.truncate_next_upload(10)
    with pytest.raises(ClockError):
        album.ensure(pic("e"))
    fake.fail_next()
    with pytest.raises(ClockError):
        album.show(album.ensure(pic("c")))
    ticker.advance(301)
    album.show(album.ensure(pic("f")))
    clock.model()
    clock.list_images()
    clock.restore(saved)
    assert not [line for line in fake.log if "clear" in line]
    assert fake.violations == []
    assert fake.files[OWNER_PHOTO] == b"x" * 21_504


# The picture cache ------------------------------------------------------------------------------------------------


def test_name_for(fake: FakeClock, clock: Clock) -> None:
    assert Album(clock).name_for(b"hello") == "dc-2cf24dba5fb0.gif"
    assert fake.log == []


def test_ensure_uploads_a_new_picture(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    data = pic("a", 3_000)
    name = Album(clock, now=ticker).ensure(data)
    assert name == named(data)
    assert fake.files[name] == data
    assert fake.log == [LIST, SPACE, UPLOAD]


def test_ensure_again_sends_nothing(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    album.show(album.ensure(pic("a")))
    before = list(fake.log)
    assert album.ensure(pic("a")) == named(pic("a"))
    assert fake.log == before


def test_ensure_reuses_a_picture_from_an_earlier_run(ticker: Ticker) -> None:
    data = pic("a", 1_536)  # 1.5 KB: listed as 1 or 2 depending on rounding
    with FakeClock(files={named(data): data}) as fake:
        assert Album(connect(fake), now=ticker).ensure(data) == named(data)
        assert fake.log == [LIST, SPACE]


def test_ensure_accepts_the_clocks_size_rounding_either_way(ticker: Ticker) -> None:
    data = pic("a", 2_560)  # 2.5 KB: 2 when the firmware rounds half to even, 3 when it rounds half up
    with FakeClock(files={named(data): data}, kb_of=lambda size: round(size / 1024)) as fake:
        assert Album(connect(fake), now=ticker).ensure(data) == named(data)
        assert fake.log == [LIST, SPACE]


def test_an_upload_whose_check_failed_is_not_trusted(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    album.ensure(pic("z"))  # the listing is known from here on
    data = pic("a")
    fake.answer_uploads_with(b"OK")
    fake.fail_next(matching="GET /filelist")
    with pytest.raises(ClockError):
        album.ensure(data)
    assert fake.files[named(data)] == data  # stored, but its size never checked
    with pytest.raises(ClockError):
        album.show(named(data))
    assert album.on_clock(data) is None
    assert album.ensure(data) == named(data)
    assert fake.count(UPLOAD) == 3  # sent again and checked, rather than trusted
    assert deletes(fake) == [f"GET /delete?file=%2Fimage%2F{named(data)}"]
    assert fake.count("GET /set") == 0


def test_ensure_replaces_a_damaged_copy_from_an_earlier_run(ticker: Ticker) -> None:
    data = pic("a", 5_000)
    with FakeClock(files={named(data): data[:700]}) as fake:
        album = Album(connect(fake), now=ticker)
        album.show(album.ensure(pic("b")))  # the screen is known, so the damaged copy isn't playing
        album.ensure(data)
        assert fake.files[named(data)] == data
        assert fake.log[-2:] == [f"GET /delete?file=%2Fimage%2F{named(data)}", UPLOAD]
        assert fake.violations == []


def test_ensure_never_writes_over_the_playing_picture(ticker: Ticker) -> None:
    data = pic("a", 5_000)
    with FakeClock(files={named(data): data[:700]}) as fake:
        album = Album(connect(fake), now=ticker)
        album.show(named(data))
        with pytest.raises(ClockError):
            album.ensure(data)
        assert fake.files[named(data)] == data[:700]
        assert fake.count("POST") == 0
        assert deletes(fake) == []
        assert fake.violations == []


def test_ensure_short_copy_raises_and_next_try_succeeds(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    data = pic("a", 5_000)
    fake.truncate_next_upload(100)
    with pytest.raises(ClockError):
        album.ensure(data)
    assert named(data) not in fake.files
    assert album.on_clock(data) is None
    assert album.ensure(data) == named(data)
    assert fake.files[named(data)] == data


def test_on_clock_answers_without_asking_the_clock(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    assert album.on_clock(pic("a")) is None
    assert fake.log == []
    album.ensure(pic("a"))
    before = list(fake.log)
    assert album.on_clock(pic("a")) == named(pic("a"))
    assert album.on_clock(pic("b")) is None
    assert fake.log == before


def test_file_list_is_cached_for_300_seconds(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    album.show(album.ensure(pic("a")))
    album.show(album.ensure(pic("b")))
    album.show(album.ensure(pic("a")))
    assert (fake.count(LIST), fake.count(SPACE)) == (1, 1)
    ticker.advance(299)
    album.ensure(pic("a"))
    assert fake.count(LIST) == 1
    ticker.advance(2)
    album.ensure(pic("a"))
    assert (fake.count(LIST), fake.count(SPACE)) == (2, 2)


def test_file_list_is_read_again_after_an_error(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    name = album.ensure(pic("a"))
    fake.fail_next()
    with pytest.raises(ClockError):
        album.show(name)
    assert fake.count(LIST) == 1
    album.show(name)
    assert fake.count(LIST) == 2
    assert fake.img == f"/image/{name}"


def test_show_of_the_shown_picture_sends_nothing(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    name = album.ensure(pic("a"))
    album.show(name)
    album.show(name)
    assert fake.count("GET /set?img=") == 1


def test_show_refuses_a_picture_not_on_the_clock(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    with pytest.raises(ClockError):
        album.show("dc-000000000000.gif")
    with pytest.raises(ValueError):
        album.show(OWNER_PHOTO)
    assert fake.count("GET /set") == 0


def test_evicts_the_least_recently_shown(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, max_files=3, now=ticker)
    a, b, c = (album.ensure(pic(tag)) for tag in "abc")
    for name in (a, b, c, a):
        album.show(name)
    d = album.ensure(pic("d"))
    assert set(fake.files) == {a, c, d}
    assert deletes(fake) == [f"GET /delete?file=%2Fimage%2F{b}"]


def test_never_evicts_the_shown_picture(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, max_files=2, now=ticker)
    a = album.ensure(pic("a"))
    album.show(a)  # shown before b arrives: the least recently used, but playing
    b = album.ensure(pic("b"))
    c = album.ensure(pic("c"))
    assert set(fake.files) == {a, c}
    assert b not in fake.files
    assert fake.violations == []


def test_never_evicts_files_that_arent_ours(ticker: Ticker) -> None:
    with FakeClock(files={OWNER_PHOTO: b"x" * 21_504, "holiday.jpg": b"h" * 300_000}) as fake:
        album = Album(connect(fake), max_files=2, now=ticker)
        names = [album.ensure(pic(tag)) for tag in "abc"]
        for name in names[1:]:
            album.show(name)
        assert set(fake.files) == {OWNER_PHOTO, "holiday.jpg", names[1], names[2]}
        assert fake.violations == []


def test_keeps_free_space_on_the_clock(ticker: Ticker) -> None:
    with FakeClock(free=290_000) as fake:
        album = Album(connect(fake), keep_free=150_000, now=ticker)
        a = album.ensure(pic("a", 70_000))
        b = album.ensure(pic("b", 70_000))  # leaves exactly 150 000 free: fits
        album.show(b)
        assert deletes(fake) == []
        c = album.ensure(pic("c", 1_000))
        assert set(fake.files) == {b, c}
        assert deletes(fake) == [f"GET /delete?file=%2Fimage%2F{a}"]
        assert fake.free >= 150_000


def test_keeps_within_max_bytes_counting_its_own_uploads(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, max_bytes=150_000, now=ticker)
    a = album.ensure(pic("a", 60_000))
    album.show(a)
    b = album.ensure(pic("b", 60_000))
    album.show(b)
    c = album.ensure(pic("c", 40_000))
    assert set(fake.files) == {b, c}
    assert fake.count(LIST) == 1


def test_full_when_only_others_files_take_the_space(ticker: Ticker) -> None:
    with FakeClock(free=200_000, files={"holiday.jpg": b"h" * 300_000}) as fake:
        album = Album(connect(fake), keep_free=150_000, now=ticker)
        with pytest.raises(ClockFull):
            album.ensure(pic("a", 60_000))
        assert fake.count("POST") == 0
        assert deletes(fake) == []


def test_full_rather_than_evicting_the_shown_picture(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, max_files=1, now=ticker)
    a = album.ensure(pic("a"))
    album.show(a)
    with pytest.raises(ClockFull):
        album.ensure(pic("b"))
    assert fake.files == {a: pic("a")}
    assert deletes(fake) == []


def test_full_deletes_nothing_when_eviction_cannot_make_room(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, max_bytes=100_000, now=ticker)
    a = album.ensure(pic("a", 60_000))
    album.show(a)
    b = album.ensure(pic("b", 30_000))
    with pytest.raises(ClockFull):
        album.ensure(pic("c", 50_000))  # even without b it would be 110 000
    assert set(fake.files) == {a, b}
    assert deletes(fake) == []


def test_full_when_the_picture_is_over_the_budget(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    with pytest.raises(ClockFull):
        Album(clock, max_bytes=10_000, now=ticker).ensure(pic("a", 20_000))
    assert fake.count("POST") == 0


def test_clock_full_is_a_clock_error() -> None:
    assert issubclass(ClockFull, ClockError)


OLD_A = "dc-aaaaaaaaaaaa.gif"
OLD_B = "dc-bbbbbbbbbbbb.gif"


def test_after_a_restart_switches_away_before_evicting_what_may_be_playing(ticker: Ticker) -> None:
    files = {OLD_A: pic("old a"), OLD_B: pic("old b"), OWNER_PHOTO: b"x" * 21_504}
    with FakeClock(files=files, img=f"/image/{OLD_A}") as fake:
        name = Album(connect(fake), max_files=2, now=ticker).ensure(pic("new"))
        assert fake.violations == []
        assert set(fake.files) == {OLD_B, name, OWNER_PHOTO}
        assert fake.img == f"/image/{OLD_B}"
        assert fake.log.index(f"GET /set?img=%2Fimage%2F{OLD_B}") < fake.log.index(
            f"GET /delete?file=%2Fimage%2F{OLD_A}"
        )


def test_after_a_restart_full_if_nothing_could_stay_on_screen(ticker: Ticker) -> None:
    with FakeClock(files={OLD_A: pic("old a")}, img=f"/image/{OLD_A}") as fake:
        with pytest.raises(ClockFull):
            Album(connect(fake), max_files=1, now=ticker).ensure(pic("new"))
        assert set(fake.files) == {OLD_A}
        assert fake.log == [LIST, SPACE]


def test_after_a_restart_a_damaged_copy_that_may_be_playing_is_left_alone(ticker: Ticker) -> None:
    data = pic("a", 5_000)
    with FakeClock(files={named(data): data[:700]}, img=f"/image/{named(data)}") as fake:
        with pytest.raises(ClockError) as raised:
            Album(connect(fake), now=ticker).ensure(data)
        assert not isinstance(raised.value, ClockFull)  # there is room: the problem is what may be playing
        assert fake.files[named(data)] == data[:700]
        assert fake.log == [LIST, SPACE]


def test_after_a_restart_switches_to_an_older_picture_rather_than_a_fresh_one(ticker: Ticker) -> None:
    files = {OLD_A: pic("old a", 4_000), OLD_B: pic("old b", 4_000)}
    with FakeClock(files=files, img=f"/image/{OLD_A}") as fake:
        album = Album(connect(fake), max_bytes=10_000, now=ticker)
        fresh = album.ensure(pic("alert", 1_000))  # sent ahead, not meant to be on screen yet
        new = album.ensure(pic("new", 3_000))  # even without `fresh` there is no room: an old one must go
        assert fake.img == f"/image/{OLD_B}"
        assert set(fake.files) == {OLD_B, fresh, new}
        assert fake.violations == []


def test_after_a_restart_shows_a_fresh_picture_if_no_older_one_can_stay(ticker: Ticker) -> None:
    with FakeClock(files={OLD_A: pic("old a", 6_000)}, img=f"/image/{OLD_A}") as fake:
        album = Album(connect(fake), max_bytes=10_000, now=ticker)
        fresh = album.ensure(pic("a", 1_000))
        new = album.ensure(pic("new", 4_500))
        assert fake.img == f"/image/{fresh}"
        assert set(fake.files) == {fresh, new}
        assert fake.violations == []


def test_after_the_first_show_old_pictures_go_without_switching(ticker: Ticker) -> None:
    with FakeClock(files={OLD_A: pic("old a")}, img=f"/image/{OLD_A}") as fake:
        album = Album(connect(fake), max_files=2, now=ticker)
        a = album.ensure(pic("a"))
        album.show(a)
        b = album.ensure(pic("b"))
        assert set(fake.files) == {a, b}
        assert fake.count("GET /set?img=") == 1
        assert fake.violations == []


def test_uploads_in_the_last_hour(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    for tag in "abc":
        album.ensure(pic(tag))
    album.ensure(pic("a"))  # already there: not an upload
    assert album.uploads_in_last_hour() == 3
    ticker.advance(1_800)
    album.ensure(pic("d"))
    assert album.uploads_in_last_hour() == 4
    ticker.advance(1_801)
    assert album.uploads_in_last_hour() == 1


def test_uploads_total_counts_every_upload_and_never_forgets(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    assert album.uploads_total == 0
    album.ensure(pic("a"))
    album.ensure(pic("a"))  # already there: not an upload
    album.ensure(pic("b"))
    assert album.uploads_total == 2
    ticker.advance(3_601)
    assert (album.uploads_in_last_hour(), album.uploads_total) == (0, 2)


def test_failed_upload_counts_toward_the_budget(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, now=ticker)
    fake.truncate_next_upload(10)
    with pytest.raises(ClockError):
        album.ensure(pic("a"))
    assert album.uploads_in_last_hour() == 1


def test_keep_marks_a_picture_used_so_it_is_not_evicted_next(fake: FakeClock, clock: Clock, ticker: Ticker) -> None:
    album = Album(clock, max_files=3, now=ticker)
    alert, c, a, b = pic("alert"), pic("c"), pic("a"), pic("b")
    album.ensure(alert)  # sent ahead of time: the oldest of ours
    album.ensure(c)
    album.show(album.ensure(a))
    assert album.keep(alert) == named(alert)
    assert album.keep(pic("missing")) is None
    album.ensure(b)  # one must go: without keep() it would be the alert, now it is c
    assert named(alert) in fake.files and named(c) not in fake.files


@pytest.mark.parametrize(
    "theirs", ["dc-cat.gif", "dc-Holiday.GIF", "dc-0123456789ab.png", "dc-0123456789abc.gif", "dc-x-0123456789ab.gif"]
)
def test_a_file_named_like_ours_that_isnt_ours_is_never_touched(theirs: str, ticker: Ticker) -> None:
    with FakeClock(files={theirs: b"x" * 5_000}) as fake:
        album = Album(connect(fake), max_files=2, now=ticker)
        for tag in "abc":
            album.show(album.ensure(pic(tag)))
            ticker.advance(1)
        assert theirs in fake.files
        assert fake.violations == []


def test_our_pictures_can_be_removed_once_the_clock_shows_another_theme() -> None:
    from deskclock.clock import remove_our_pictures

    ours_a, ours_b = named(pic("a")), named(pic("b"))
    theirs = {"holiday.jpg": b"h" * 3000, "dc-cat.gif": b"c" * 3000}
    with FakeClock(files={ours_a: pic("a"), ours_b: pic("b"), **theirs}, theme=1) as fake:
        assert remove_our_pictures(connect(fake)) == 2
        assert set(fake.files) == set(theirs)
        assert fake.violations == []


def test_our_pictures_stay_while_the_clock_plays_its_album() -> None:
    from deskclock.clock import remove_our_pictures

    with FakeClock(files={named(pic("a")): pic("a")}, theme=3) as fake:
        with pytest.raises(ClockError, match="theme"):
            remove_our_pictures(connect(fake))
        assert len(fake.files) == 1


# Finding the clock on the network.


@pytest.mark.parametrize("firmware", ["Ultra-V9.0.54", "Ultra-V9.1.0", "Ultra-V10.0.1"])
def test_supported_firmware(firmware: str) -> None:
    assert is_supported("SmallTV-Ultra", firmware)


@pytest.mark.parametrize(
    "model, firmware",
    [
        ("SmallTV-Ultra", "Ultra-V8.9.9"),
        ("SmallTV-Ultra", "V9.0.54"),
        ("SmallTV-Ultra", "Ultra-V9.0"),
        ("SmallTV-Ultra", "Ultra-Vx.0.1"),
        ("SmallTV-Ultra", "Ultra-V9.0.54 beta"),
        ("SmallTV", "Ultra-V9.0.54"),
    ],
)
def test_unsupported_firmware(model: str, firmware: str) -> None:
    assert not is_supported(model, firmware)


def test_scan_finds_the_fake_clock_and_nothing_else() -> None:
    from functools import partial

    with FakeClock() as fake:
        other = "http://127.0.0.1:1"  # nothing listens there
        found = scan([other, fake.url], partial(probe, allow_loopback=True, timeout=1.0))
    assert found == [fake.url]


def test_probe_refuses_a_public_address_without_sending() -> None:
    assert not probe("http://8.8.8.8")


def test_scan_of_nothing() -> None:
    assert scan([]) == []


def test_local_subnet_hosts_are_private_and_in_one_24(monkeypatch: pytest.MonkeyPatch) -> None:
    class Sock:
        def __enter__(self) -> Sock:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def connect(self, addr: object) -> None:
            pass

        def getsockname(self) -> tuple[str, int]:
            return ("192.168.7.20", 5)

    monkeypatch.setattr(socket, "socket", lambda *a: Sock())
    hosts = local_subnet_hosts(exclude="http://192.168.7.9")
    assert len(hosts) == 252  # 254 hosts, minus ourselves and the excluded one
    assert all(h.startswith("http://192.168.7.") for h in hosts)
    assert "http://192.168.7.20" not in hosts and "http://192.168.7.9" not in hosts


def test_local_subnet_hosts_skips_a_public_address(monkeypatch: pytest.MonkeyPatch) -> None:
    class Sock:
        def __enter__(self) -> Sock:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def connect(self, addr: object) -> None:
            pass

        def getsockname(self) -> tuple[str, int]:
            return ("8.8.8.8", 5)

    monkeypatch.setattr(socket, "socket", lambda *a: Sock())
    assert local_subnet_hosts() == []
