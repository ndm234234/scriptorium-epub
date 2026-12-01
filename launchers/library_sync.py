#!/usr/bin/env python3
"""Sync store for the library's own server: accounts and one versioned JSON document per account.

The server is a dumb store: all merging happens in the browser. Files, in <library>/.sync/
(never served; every server answers 404 to a path with a `.sync` segment):

  code.txt              the library code: 4 words + 2 digits, "-"-joined; the owner may edit it
  accounts/<login>.json {login, salt, hash, iterations, tokens: [sha256 hex, ...]}
  data/<login>.json     {version, doc}
  lock                  exclusive lock file for every read-check-write of accounts/ and data/

On-disk format, shared with the PowerShell twin:
  * login: the person's email, trimmed (spaces, tabs, CR, LF) and lower-cased; it names the files.
    Valid: at most 128 characters (so the file and temp-file names fit Windows and Linux limits);
    EMAIL_PATTERN as a whole (the PowerShell twin holds the same string): local part 1-64 of
    [a-z0-9_+-] in dot-separated runs (no leading, trailing or double dot), one "@", then at least
    two dot-separated labels of [a-z0-9-] (1-63 each, no leading or trailing "-"); "%" is left out
    on purpose (cmd.exe expands it). The part before the first "." must not be a Windows device
    name (con, nul, com1, ...). The JSON field stays `login` on the wire and in the account file.
  * password: PBKDF2-HMAC-SHA256 over the password's UTF-8 bytes, 200000 iterations, random
    16-byte salt; `salt` and `hash` (32 bytes) are lower-case hex strings.
  * device token: 32 random bytes, sent to the device as a 64-char lower-case hex string. The
    stored token hash is SHA-256 (lower-case hex) of that hex string's ASCII bytes (the 64
    characters themselves, not the 32 raw bytes). The token travels as `Authorization: Bearer <hex>`.
  * every file is UTF-8 without BOM; writes go to a temp file in the same folder, then os.replace.
    Readers tolerate a BOM (PowerShell 5.1 writes one). A missing file means "absent"; an
    unparsable data/account file is an error (500) and is never overwritten.

Throttle state (wrong codes, wrong passwords) lives in memory only.

Sign-in gate (the network launchers; `gate`): a request not from this computer gets nothing but the
sign-in page (signin.html, status 401) unless it carries a device token, as the `libsess` cookie
(set by login, register and /__sync/session, cleared by logout) or as the Bearer header.
Folder ZIP (`/__zip`): the plan and writer below build a stored (no compression, no ZIP64) archive of
chosen books; the PowerShell twin writes the same bytes.
Dev server: python3 launchers/library_sync.py --serve ROOT --port N [--gate]  (127.0.0.1, no browser;
N=0: a free port, printed in the "Library:" line; --gate: the network launchers' sign-in gate).
"""

import contextlib
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import stat
import struct
import sys
import threading
import time
import urllib.parse
import zlib
from pathlib import Path
from urllib.parse import quote, unquote

ITERATIONS = 200000
BODY_LIMIT = 8 * 1024 * 1024
EMAIL_PATTERN = (r"(?=[^@]{1,64}@)[a-z0-9_+-]+(?:\.[a-z0-9_+-]+)*"
                 r"@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
EMAIL_RE = re.compile(EMAIL_PATTERN)
EMAIL_MAX = 128
RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
TOKEN_RE = re.compile(r"[0-9a-f]{64}")
COOKIE = "libsess"
COOKIE_AGE = 400 * 24 * 3600     # 400 days, the browsers' cap
# Secure: the browser sends it only over https (it speaks https to the router, which passes plain
# HTTP on to this server), so a page on plain http elsewhere can't make it leak in the clear
COOKIE_ATTRS = "HttpOnly; Secure; SameSite=Lax; Path=/"
LOCAL_HOST_RE = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?")
SIGNED_IN_CACHE = 60             # seconds a token found valid is taken as valid without a lookup
# open without a sign-in (the sign-in page asks them); everything else is closed
OPEN_POSTS = ("/__sync/login", "/__sync/register", "/__sync/session", "/__sync/logout")
JSON_TYPE = "application/json; charset=utf-8"
FREE_WRONG = 5          # wrong tries in a row before the pause starts
FIRST_PAUSE = 60        # seconds; doubles per further wrong try
MAX_PAUSE = 3600

WORDS = """
able acid aged also arch area army atom aunt auto away baby back bake ball band bank barn base bath
bead beam bean bear beat bell belt bend bird bite blue boat body bold bolt bone book boot born bowl
brave bread brick bridge brook broom brown bulb bush cabin cake calm camp candy cape card care cart
cave chain chair chalk charm chess chief city clay clean clear cliff clock cloud coal coast coat
coin cold cone cook cool copper coral cord corn cove craft crane crisp crown cube curl dark dawn
deep deer desk dish dock door dove draw dream drum dune dust eagle earth east easy edge elm ember
end fair fall farm fast fawn fern field fig fine fire fish flag flame flat fleet flint flour foam
fog fold forest fork fox frame frost fruit gate gift glad glass glen glow goat gold grain grape
grass gray green grove gull hall hand harbor hare hat hawk hay heart hedge hill honey hood hope horn
house hush ice inch ink iron isle ivory jade jar jazz jolly joy keen kettle key kind king kite knot
lake lamp lane lark leaf lemon lily lime linen lion lock log loom lull lunar maple marsh mast meadow
melon mill mint mist moon moss moth mouse mud nest net night noble north nut oak oat ocean olive
orange otter owl oyster paint pale palm paper path pearl pebble pine plain plum pond pony pool port
quail quartz queen quick quiet quilt rain raven reed ribbon ridge ring river road robin rock roof
root rope rose round ruby sage sail salt sand seal shade shell shore silk silver sky slate snow soft
song south spark spice spoon spring star steam stone storm straw stream sugar summer sun swan swift
tale tea thorn tide tiger tile timber tower trail tree tulip twig vale velvet violet wagon warm wave
wheat willow wind winter wolf wood wren yard yarn yellow zinc acorn amber angle apple apron arrow
aster badge basil basket beach beacon berry birch blade blank blaze bloom blossom bonnet border
branch breeze bright bronze bubble bucket budget butter button cactus camel canal candle canyon
carpet castle cedar cellar cherry cinder circle clover cobble comet cotton cradle crest crystal
cypress daisy delta desert diary dinner dolphin dragon drift echo elder engine fabric falcon feather
ferry fiddle finch fjord flower forge fossil fountain garden garlic ginger glider granite gravel
guitar hammer harvest hazel helmet heron hollow hornet island jacket jasmine jungle kernel kitten
ladder lagoon lantern laurel lilac linden lizard lotus magnet mango marble meteor mirror monkey
mosaic nectar needle nickel noodle novel nutmeg orchid oxygen paddle palace panda parrot pasture
pepper petal piano pillow planet pocket poppy prairie pumpkin puzzle rabbit radish rafter ranch
rapids reef rocket saddle saffron salmon sapphire satin scarlet shadow sheep shield signal sketch
sparrow spider spruce square stable statue sunset table tassel temple thistle thunder ticket toast
tomato trumpet tunnel turnip turtle umbrella valley vanilla village walnut walrus wander weasel
whale whisper window wizard wonder yacht zebra zephyr anchor arctic autumn badger banjo barrel
beetle bishop bobcat bottle bounty buckle cabbage cannon carrot ceramic chapel cheese chimney cicada
citrus cobweb cricket cuckoo currant dahlia dapple dingo dusk ermine fennel ferret firefly flute
gazelle gecko glacier goblet gopher gourd hammock heather hickory icicle jackal jigsaw kayak koala
lavender lichen locket lullaby mallow maroon meringue minnow mulberry muffin nutria oatmeal oriole
osprey paprika pelican penguin pigeon pistol plover pretzel quince radar raisin rhubarb sequoia
shuttle skiff sorrel starling sundial tangerine teapot thimble toffee vessel violin wafer whistle
""".split()

_ZERO_ACCOUNT_SALT = b"\0" * 16


def is_private(url_path):
    """True if any (decoded) segment of the URL path is `.sync`."""
    path = unquote(re.split(r"[?#]", url_path, maxsplit=1)[0])
    return any(seg.lower().rstrip(". ") == ".sync" for seg in re.split(r"[/\\]", path))


def _hash_password(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()


def _hash_token(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _is_number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


class Corrupt(Exception):
    """A stored file exists but can't be used; it is reported (500) and never overwritten."""


class _Throttle:
    """Counts wrong tries per key; after FREE_WRONG in a row, pauses with a doubling delay.

    begin() reserves an attempt atomically (so parallel requests can't all slip in before the
    first one is judged); each begun attempt must end with right(), wrong() or release().
    """

    def __init__(self):
        self.state = {}      # key -> [wrong count, locked until, attempts in flight]
        self.mutex = threading.Lock()

    def begin(self, key, now):
        """0 if the attempt may go on (and is reserved), else the seconds to wait."""
        with self.mutex:
            s = self.state.setdefault(key, [0, 0.0, 0])
            if s[1] > now:
                return s[1] - now
            slots = FREE_WRONG - s[0] if s[0] < FREE_WRONG else 1
            if s[2] >= slots:
                return 1.0
            s[2] += 1
            return 0

    def _end(self, key, wrong, now=0):
        with self.mutex:
            s = self.state.setdefault(key, [0, 0.0, 0])
            s[2] = max(0, s[2] - 1)
            if wrong is None:
                pass
            elif wrong:
                s[0] += 1
                if s[0] >= FREE_WRONG:
                    s[1] = now + min(FIRST_PAUSE * 2 ** (s[0] - FREE_WRONG), MAX_PAUSE)
            else:
                s[0], s[1] = 0, 0.0
            if s[0] == 0 and s[2] == 0:
                del self.state[key]
            elif len(self.state) > 10000:   # forget keys whose pause is over and that never reached one
                for k in [k for k, v in self.state.items()
                          if k != key and v[2] == 0 and v[1] < now and v[0] < FREE_WRONG]:
                    del self.state[k]

    def wrong(self, key, now):
        self._end(key, True, now)

    def right(self, key):
        self._end(key, False)

    def release(self, key):
        self._end(key, None)


class SyncStore:
    def __init__(self, library_root):
        self.dir = Path(library_root) / ".sync"
        self._now = time.time
        self._code_throttle = _Throttle()
        self._pw_throttle = _Throttle()
        self._signed = {}        # token -> (login, valid until): the gate asks on every request
        self._signed_lock = threading.Lock()

    # ---- files ----
    def code(self):
        path = self.dir / "code.txt"
        try:
            text = path.read_text(encoding="utf-8-sig").strip()
            if text:
                return text
        except OSError:
            pass
        with self._locked():
            try:
                text = path.read_text(encoding="utf-8-sig").strip()
                if text:
                    return text
            except OSError:
                pass
            words = [secrets.choice(WORDS) for _ in range(4)]
            text = "-".join(words + [f"{secrets.randbelow(100):02d}"])
            self._write(path, text + "\n", raw=True)
            return text

    @contextlib.contextmanager
    def _locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "lock", "a+b") as f:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                while True:
                    try:
                        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                        break
                    except OSError:
                        continue
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    def _write(self, path, content, raw=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(content if raw else json.dumps(content, ensure_ascii=False))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()

    def _read_json(self, path, default=None):
        """Parsed file; `default` only if it does not exist; a file that can't be parsed raises Corrupt."""
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return default
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except ValueError:   # includes UnicodeDecodeError
            raise Corrupt(path.name) from None

    def _read_account(self, login):
        """The account dict, None if absent; Corrupt if the file is unusable."""
        acc = self._read_json(self._account_path(login))
        if acc is None:
            return None
        if not (isinstance(acc, dict) and isinstance(acc.get("tokens"), list)
                and isinstance(acc.get("iterations"), int) and not isinstance(acc.get("iterations"), bool)
                and acc["iterations"] > 0 and isinstance(acc.get("hash"), str) and acc["hash"].isascii()
                and isinstance(acc.get("salt"), str)):
            raise Corrupt(f"{login}.json")
        try:
            bytes.fromhex(acc["salt"])
        except ValueError:
            raise Corrupt(f"{login}.json") from None
        return acc

    def _account_path(self, login):
        return self.dir / "accounts" / f"{login}.json"

    def _read_data(self, login):
        d = self._read_json(self.dir / "data" / f"{login}.json")
        if d is None:
            return {"version": 0, "doc": None}
        if isinstance(d, dict) and isinstance(d.get("version"), int) and not isinstance(d["version"], bool):
            return d
        raise Corrupt(f"{login}.json")

    def _write_data(self, login, data):
        # version first, as {"version": N, "doc": {...}}: the PowerShell twin reads the version from
        # the head of the file without parsing the document
        self._write(self.dir / "data" / f"{login}.json", {"version": data["version"], "doc": data["doc"]})

    def _auth(self, headers):
        """(login, token) of the account holding the bearer token, or (None, None)."""
        token = bearer(headers)
        if token is None:
            return None, None
        login = self._token_login(token)
        return (login, token) if login else (None, None)

    def signed_in(self, headers):
        """The login whose device token the request carries (Bearer header or libsess cookie), or None."""
        now = self._now()
        for token in (bearer(headers), cookie_token(headers)):
            if token is None:
                continue
            with self._signed_lock:
                hit = self._signed.get(token)
            if hit and hit[1] > now:
                return hit[0]
            login = self._token_login(token)
            if login:
                with self._signed_lock:
                    self._signed[token] = (login, now + SIGNED_IN_CACHE)
                return login
        return None

    def _token_login(self, token):
        """The account holding this device token, or None."""
        if not TOKEN_RE.fullmatch(token):
            return None
        want = _hash_token(token)
        for path in sorted((self.dir / "accounts").glob("*.json")):
            try:
                acc = self._read_json(path)
            except Corrupt:
                continue   # someone else's broken file must not lock everybody out
            if isinstance(acc, dict) and isinstance(acc.get("tokens"), list) \
                    and any(isinstance(t, str) and t.isascii() and hmac.compare_digest(want, t)
                            for t in acc["tokens"]):
                return path.stem
        return None

    # ---- answers ----
    @staticmethod
    def _json(status, obj):
        return status, JSON_TYPE, json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def _err(self, status, name, **extra):
        return self._json(status, {"error": name, **extra})

    def _throttled(self, wait):
        return self._err(429, "throttled", wait=int(wait) + 1)

    @staticmethod
    def _body_object(body):
        try:
            obj = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return obj if isinstance(obj, dict) else None

    def handle(self, method, path, headers, body):
        path = re.split(r"[?#]", path, maxsplit=1)[0]
        routes = {"/__sync/register": "POST", "/__sync/login": "POST", "/__sync/logout": "POST",
                  "/__sync/session": "POST", "/__sync/place": "POST", "/__sync/data": ("GET", "PUT")}
        if path not in routes:
            return self._err(404, "not found")
        allowed = routes[path]
        if method not in (allowed if isinstance(allowed, tuple) else (allowed,)):
            return self._err(405, "method not allowed")
        if len(body) > BODY_LIMIT:
            return self._err(413, "too large")
        name = path.rsplit("/", 1)[1]
        try:
            return getattr(self, "_" + name)(method, headers, body)
        except Corrupt as e:
            return self._err(500, "corrupt file", file=str(e))
        except Exception:
            return self._err(500, "server error")

    def _new_token(self, acc):
        token = secrets.token_hex(32)
        acc["tokens"].append(_hash_token(token))
        return token

    def _credentials(self, body):
        """Parsed (obj, login, password) or None for a 400."""
        obj = self._body_object(body)
        if obj is None:
            return None
        login, password = obj.get("login"), obj.get("password")
        if not isinstance(login, str) or not login.isascii():   # so lower() can't make ASCII of it
            return None
        login = login.strip(" \t\r\n").lower()
        if not 3 <= len(login) <= EMAIL_MAX or not EMAIL_RE.fullmatch(login) \
                or login.split(".")[0] in RESERVED:   # reserved device names on Windows
            return None
        if not isinstance(password, str) or not 0 < len(password) <= 1024:
            return None
        return obj, login, password

    def _register(self, method, headers, body):
        cred = self._credentials(body)
        if cred is None:
            return self._err(400, "bad request")
        obj, login, password = cred
        now = self._now()
        wait = self._code_throttle.begin("code", now)
        if wait > 0:
            return self._throttled(wait)
        try:
            given = obj.get("code")
            want = self.code().strip().lower()
            good = isinstance(given, str) and hmac.compare_digest(
                given.strip().lower().encode("utf-8"), want.encode("utf-8"))
        except BaseException:
            self._code_throttle.release("code")
            raise
        if not good:
            self._code_throttle.wrong("code", now)
            return self._err(403, "wrong code")
        self._code_throttle.right("code")
        salt = secrets.token_bytes(16)
        acc = {"login": login, "salt": salt.hex(), "hash": _hash_password(password, salt, ITERATIONS),
               "iterations": ITERATIONS, "tokens": []}
        with self._locked():
            if self._account_path(login).exists():
                return self._err(409, "login taken")
            token = self._new_token(acc)
            self._write(self._account_path(login), acc)
        return self._json(200, {"token": token})

    def _login(self, method, headers, body):
        cred = self._credentials(body)
        if cred is None:
            return self._err(400, "bad request")
        _, login, password = cred
        now = self._now()
        wait = self._pw_throttle.begin(login, now)
        if wait > 0:
            return self._throttled(wait)
        try:
            acc = self._read_account(login)
            if acc is not None:
                ok = hmac.compare_digest(
                    _hash_password(password, bytes.fromhex(acc["salt"]), acc["iterations"]), acc["hash"])
            else:
                _hash_password(password, _ZERO_ACCOUNT_SALT, ITERATIONS)   # same cost for unknown logins
                ok = False
        except BaseException:
            self._pw_throttle.release(login)
            raise
        if not ok:
            self._pw_throttle.wrong(login, now)
            return self._err(401, "unauthorized")
        self._pw_throttle.right(login)
        with self._locked():
            acc = self._read_account(login)
            if acc is None:
                return self._err(401, "unauthorized")
            token = self._new_token(acc)
            self._write(self._account_path(login), acc)
        return self._json(200, {"token": token})

    def _session(self, method, headers, body):
        """A device signed in before the gate: its Bearer token becomes the cookie (see respond)."""
        login, _ = self._auth(headers)
        return self._err(401, "unauthorized") if login is None else (204, JSON_TYPE, b"")

    def _logout(self, method, headers, body):
        with self._locked():
            login, token = self._auth(headers)
            if login is None:
                return self._err(401, "unauthorized")
            with self._signed_lock:   # this key is no sign-in any more, at once
                self._signed.pop(token, None)
            acc = self._read_json(self._account_path(login))
            acc["tokens"] = [t for t in acc["tokens"] if t != _hash_token(token)]
            self._write(self._account_path(login), acc)
        return 204, JSON_TYPE, b""

    def _data(self, method, headers, body):
        if method == "GET":
            login, _ = self._auth(headers)
            if login is None:
                return self._err(401, "unauthorized")
            return self._json(200, self._read_data(login))
        with self._locked():
            login, _ = self._auth(headers)
            if login is None:
                return self._err(401, "unauthorized")
            obj = self._body_object(body)
            if obj is None or not isinstance(obj.get("version"), int) or isinstance(obj.get("version"), bool) \
                    or not isinstance(obj.get("doc"), dict):
                return self._err(400, "bad request")
            current = self._read_data(login)
            if obj["version"] != current["version"]:
                return self._json(409, current)
            self._write_data(login, {"version": current["version"] + 1, "doc": obj["doc"]})
            return self._json(200, {"version": current["version"] + 1})

    def _place(self, method, headers, body):
        with self._locked():
            login, _ = self._auth(headers)
            if login is None:
                return self._err(401, "unauthorized")
            obj = self._body_object(body)
            book, place = (obj or {}).get("book"), (obj or {}).get("place")
            if not isinstance(book, str) or not book or not isinstance(place, dict) \
                    or not _is_number(place.get("time")):
                return self._err(400, "bad request")
            current = self._read_data(login)
            doc = current["doc"]
            if doc is None:
                doc = {"v": 1}
            if not isinstance(doc, dict):
                return self._err(400, "bad request")
            places = doc.get("places")
            if not isinstance(places, dict):
                places = doc["places"] = {}
            stored = places.get(book)
            old = stored.get("time") if isinstance(stored, dict) else None
            if not _is_number(old) or place["time"] > old:
                places[book] = place
                self._write_data(login, {"version": current["version"] + 1, "doc": doc})
        return 204, JSON_TYPE, b""


def respond(handler, store):
    """Read the request body by Content-Length (413 over the limit), ask the store, write the answer."""
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if length < 0:
        status, ctype, out = store._err(400, "bad request")
    elif length > BODY_LIMIT:
        status, ctype, out = store._err(413, "too large")
        handler.close_connection = True   # the unread body would corrupt a kept-alive connection
    else:
        body = handler.rfile.read(length) if length else b""
        try:
            status, ctype, out = store.handle(handler.command, handler.path, dict(handler.headers.items()), body)
        except Exception:
            status, ctype, out = store._err(500, "server error")
    handler.send_response(status)
    if status != 204:
        handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(out)))
    handler.send_header("Cache-Control", "no-store")
    cookie = _answer_cookie(re.split(r"[?#]", handler.path, maxsplit=1)[0], status, out, handler.headers)
    if cookie:
        handler.send_header("Set-Cookie", cookie)
    handler.end_headers()
    if out:
        handler.wfile.write(out)



# --- Folder ZIP ---------------------------------------------------------------------------------

ZIP_PIECE = 65536
ZIP_SLOTS = threading.BoundedSemaphore(3)   # at most 3 ZIPs at once; the caller answers 503 on a refusal
ZIP_MAX = 0xFFFFFFFF
ZIP_MAX_ENTRIES = 65535
ZIP_NOT_FOUND = "Not found.txt"
ZIP_SEND_TIMEOUT = 60   # seconds one write may wait for a reader that stopped reading; then it is cut off


class ZipRefused(Exception):
    """The request can't be answered: status 400, 404 or 413, with the page text."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class ZipBroken(Exception):
    """A book changed while it was being sent; the connection must be closed."""


def _dos_time(mtime_ns):
    """(time, date) in DOS form, local time; 1980-01-01 .. 2107 limits as in the shared archive layout."""
    try:
        t = time.localtime(mtime_ns // 10**9)
    except (OverflowError, OSError, ValueError):
        return 0, 0x0021
    if t.tm_year < 1980:
        return 0, 0x0021
    if t.tm_year > 2107:
        return 0xBF7D, 0xFF9F
    return t.tm_hour << 11 | t.tm_min << 5 | t.tm_sec // 2, (t.tm_year - 1980) << 9 | t.tm_mon << 5 | t.tm_mday


def _zip_segments(path):
    """The segments of a book path as sent, or None if the path is not acceptable."""
    if not path or "\x00" in path or "\\" in path or path.startswith("/"):
        return None
    if os.name == "nt" and ":" in path:   # a drive or a stream there; elsewhere ":" is an ordinary character
        return None
    segments = path.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return None
    if is_private("/" + path) or not path.lower().endswith((".epub", ".pdf")):
        return None
    return segments


def zip_plan(root, files):
    """Check the requested book paths and describe the archive: entries, missing paths, total size."""
    entries, missing, seen, used = [], [], set(), set()
    for path in files:
        segments = _zip_segments(path)
        if segments is None:
            raise ZipRefused(400, "This request can't be answered.")
        if path in seen:
            continue
        seen.add(path)
        try:
            full = os.path.join(root, *segments)
            st = os.stat(full)
            if not stat.S_ISREG(st.st_mode):
                raise OSError
        except (OSError, ValueError):
            missing.append(path)
            continue
        name = segments[-1]
        n = 1
        while name.lower() in used:
            n += 1
            dot = segments[-1].rfind(".")   # .epub or .pdf: the same as the PowerShell twin, even for ".pdf"
            name = "%s (%d)%s" % (segments[-1][:dot], n, segments[-1][dot:])
        used.add(name.lower())
        t, d = _dos_time(st.st_mtime_ns)
        entries.append({"path": full, "name": name, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                        "time": t, "date": d})
    if not entries:
        raise ZipRefused(404, "None of the books of this folder were found on the library computer. "
                              "Rebuild the catalog.")
    total = 22
    for e in entries:
        n = len(e["name"].encode("utf-8"))
        total += 30 + n + e["size"] + 16 + 46 + n
    count = len(entries)
    if missing:
        count += 1
        total += 2 * len(ZIP_NOT_FOUND) + 76 + len(_not_found_bytes(missing))
    if total > ZIP_MAX or count > ZIP_MAX_ENTRIES:
        raise ZipRefused(413, "This folder is too large for one ZIP (4 GB at most). "
                              "Split it into smaller folders.")
    return {"entries": entries, "missing": missing, "size": total}


def _not_found_bytes(missing):
    return "".join(p + "\r\n" for p in missing).encode("utf-8")


def _local_header(name, flags, t, d, crc, size):
    return struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, flags, 0, t, d, crc, size, size, len(name), 0) + name


def _central_header(name, flags, t, d, crc, size, offset):
    return struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, flags, 0, t, d, crc, size, size,
                       len(name), 0, 0, 0, 0, 0, offset) + name


def write_zip(plan, out):
    """Write the archive of `plan` to `out` (anything with .write(bytes)); ZipBroken if a book changed."""
    central, offset = [], 0

    def put(data):
        nonlocal offset
        out.write(data)
        offset += len(data)

    for e in plan["entries"]:
        name = e["name"].encode("utf-8")
        start = offset
        put(_local_header(name, 0x0808, e["time"], e["date"], 0, e["size"]))
        crc, left = 0, e["size"]
        try:
            with open(e["path"], "rb") as f:
                while left:
                    piece = f.read(min(ZIP_PIECE, left))
                    if not piece:
                        raise ZipBroken(e["name"])
                    crc = zlib.crc32(piece, crc)
                    put(piece)
                    left -= len(piece)
                if f.read(1):
                    raise ZipBroken(e["name"])
            st = os.stat(e["path"])
        except OSError as err:
            raise ZipBroken(e["name"]) from err
        if st.st_size != e["size"] or st.st_mtime_ns != e["mtime_ns"]:
            raise ZipBroken(e["name"])
        put(struct.pack("<4sIII", b"PK\x07\x08", crc, e["size"], e["size"]))
        central.append(_central_header(name, 0x0808, e["time"], e["date"], crc, e["size"], start))
    if plan["missing"]:
        name, body = ZIP_NOT_FOUND.encode("ascii"), _not_found_bytes(plan["missing"])
        crc = zlib.crc32(body)
        central.append(_central_header(name, 0x0800, 0, 0x0021, crc, len(body), offset))
        put(_local_header(name, 0x0800, 0, 0x0021, crc, len(body)))
        put(body)
    cd_offset = offset
    for c in central:
        put(c)
    put(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(central), len(central), offset - cd_offset,
                    cd_offset, 0))


def zip_file_name(folder):
    """The archive's file name for a folder name: unsafe characters become `_`, at most 100 characters."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", folder).strip(" .")[:100].strip(" .")
    return (name or "Folder") + ".zip"


def zip_disposition(file_name):
    """The Content-Disposition value: an ASCII fallback name plus the UTF-8 name (RFC 5987)."""
    ascii_name = "".join("_" if ord(c) > 0x7E or c == '"' else c for c in file_name)
    return "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, quote(file_name, safe=""))


def _zip_page(handler, status, message):
    """An HTML error page for the ZIP route."""
    import html
    out = ('<!doctype html><meta charset=utf-8><title>Library</title><p>%s</p>'
           '<p><a href="./">Back to the library</a></p>' % html.escape(message)).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(out)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(out)


def handle_zip(handler, root):
    """Answer a `POST /__zip` (form fields `name` and `book`, one per book) with a stored ZIP, completely."""
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if length < 0:
        handler.close_connection = True   # the body, if any, stays unread
        return _zip_page(handler, 400, "This request can't be answered.")
    if length > BODY_LIMIT:
        handler.close_connection = True   # the unread body would corrupt a kept-alive connection
        return _zip_page(handler, 413, "This folder is too large for one ZIP (4 GB at most). Split it into smaller folders.")
    body = handler.rfile.read(length) if length else b""
    try:
        fields = urllib.parse.parse_qsl(body.decode("utf-8", "strict"), keep_blank_values=True, errors="strict")
    except ValueError:
        return _zip_page(handler, 400, "This request can't be answered.")
    name = next((v for k, v in fields if k == "name"), "")
    files = [v for k, v in fields if k == "book"]
    if not ZIP_SLOTS.acquire(blocking=False):
        return _zip_page(handler, 503, "The library is sending other ZIP files right now. Try again in a minute.")
    try:
        try:
            plan = zip_plan(root, files)
        except ZipRefused as e:
            return _zip_page(handler, e.status, e.message)
        try:
            # a paused or sleeping reader would block a write forever, holding the slot
            handler.connection.settimeout(ZIP_SEND_TIMEOUT)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/zip")
            handler.send_header("Content-Length", str(plan["size"]))
            handler.send_header("Content-Disposition", zip_disposition(zip_file_name(name)))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            write_zip(plan, handler.wfile)
        except (ZipBroken, OSError):   # includes BrokenPipeError, ConnectionResetError, ConnectionAbortedError
            handler.close_connection = True
    finally:
        ZIP_SLOTS.release()


def _answer_cookie(path, status, out, headers):
    """The libsess cookie a sync answer sets (sign-in, registration, session) or clears (sign-out)."""
    token = None
    if path in ("/__sync/login", "/__sync/register") and status == 200:
        try:
            token = json.loads(out)["token"]
        except (ValueError, KeyError, TypeError):
            token = None
    elif path == "/__sync/session" and status == 204:
        token = bearer(dict(headers.items()))
    elif path == "/__sync/logout":   # always: the page can't clear an HttpOnly cookie itself
        return f"{COOKIE}=; {COOKIE_ATTRS}; Max-Age=0"
    if token and TOKEN_RE.fullmatch(token):
        return f"{COOKIE}={token}; {COOKIE_ATTRS}; Max-Age={COOKIE_AGE}"
    return None


def bearer(headers):
    """The lower-case token of an `Authorization: Bearer` header, or None."""
    auth = ""
    for k, v in headers.items():
        if k.lower() == "authorization":
            auth = v.strip()
    parts = auth.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip().lower()
    return token if TOKEN_RE.fullmatch(token) else None


def cookie_token(headers):
    """The token in the libsess cookie, or None."""
    for k, v in headers.items():
        if k.lower() != "cookie":
            continue
        for part in v.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE and TOKEN_RE.fullmatch(value.strip().lower()):
                return value.strip().lower()
    return None


def is_local(handler):
    """This computer asking for itself: a loopback client AND a loopback host name. A tunnel or
    proxy on this computer comes from 127.0.0.1 too, but with its own public host name."""
    ip = handler.client_address[0]
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    if ip not in ("127.0.0.1", "::1"):
        return False
    return bool(LOCAL_HOST_RE.fullmatch((handler.headers.get("Host") or "").strip().lower()))


def gate(handler, store, page):
    """True: the request may go on. False: it was answered 401 (a page asked for gets the sign-in
    page, `page`; anything else an empty body)."""
    path = re.split(r"[?#]", handler.path, maxsplit=1)[0]
    if is_local(handler):
        return True
    if path != "/__library_root":   # only launchers on this computer ask it
        if handler.command in ("GET", "HEAD") and unquote(path) == "/signin.html":
            return True
        if handler.command == "POST" and path in OPEN_POSTS:
            return True
        if store.signed_in(dict(handler.headers.items())):
            return True
    accept = handler.headers.get("Accept") or ""
    asks_page = (handler.headers.get("Sec-Fetch-Mode") == "navigate" or "text/html" in accept
                 or (handler.command in ("GET", "HEAD") and (path.endswith("/") or path.endswith(".html"))))
    body = b""
    if asks_page:
        try:
            body = Path(page).read_bytes()
        except OSError:
            body = b"<!doctype html><title>Library</title><p id=\"signin\">Sign in to open the library.</p>"
    handler.send_response(401)
    handler.send_header("Content-Type", "text/html; charset=utf-8" if asks_page else "text/plain; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if body and handler.command != "HEAD":
        handler.wfile.write(body)
    return False


def serve(root, port, gated=False):
    import functools
    root = str(Path(root).resolve())
    store = SyncStore(root)
    page = Path(__file__).resolve().parent / "signin.html"   # next to this file, as in a library

    class Handler(http.server.SimpleHTTPRequestHandler):
        def parse_request(self):   # every method behind the sign-in gate (--gate)
            if not super().parse_request():
                return False
            if gated and not gate(self, store, page):
                self.command = "_CLOSED"   # answered already: no do_ method runs
            return True

        def do__CLOSED(self):
            pass

        def _sync(self):
            if self.path.startswith("/__sync/"):
                respond(self, store)
                return True
            return False

        def do_GET(self):
            if self._sync():
                return
            if self.path == "/__library_root":
                body = root.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif is_private(self.path):
                self.send_error(404)
            else:
                super().do_GET()

        def do_HEAD(self):
            if is_private(self.path):
                self.send_error(404)
            else:
                super().do_HEAD()

        def do_POST(self):
            if self.path.split("?")[0] == "/__zip":
                handle_zip(self, root)
            elif not self._sync():
                self.send_error(405)

        def do_PUT(self):   # /__zip is POST only, as in the launchers
            if not self._sync():
                self.send_error(405)

        do_DELETE = do_PUT

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=root))
    port = server.server_address[1]   # --port 0: the free port the system gave
    print(f"Library: http://127.0.0.1:{port}/index.html\nCode:    {store.code()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Dev server: static files of ROOT plus the sync routes.")
    ap.add_argument("--serve", required=True, metavar="ROOT")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--gate", action="store_true", help="the network launchers' sign-in gate")
    args = ap.parse_args()
    serve(args.serve, args.port, args.gate)
