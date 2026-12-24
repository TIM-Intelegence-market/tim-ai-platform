"""Login for the private pages of the public view (live account, paper journal).

The chart stays open. ``/journal``, ``/journal/trade``, ``/live`` and ``/api/plan-journal`` need HTTP Basic
login (the tunnel is HTTPS). The login lives only in a file outside the repo, with a salted PBKDF2 hash,
never a plain password. Fails closed: no file, a broken file or an empty hash means nobody gets in (503).

Create or replace the login on the Mac: ``python -m src.dashboard.public_auth init`` (writes the file with
mode 0600 and prints the generated password once; nothing is stored in the repo or in logs).

Member logins (Uzi 16.12.2026: members of the signal group may look, nothing more): a second file next to the
owner's login holds view-only logins. A member sees the chart with TIM's plans, the analysis log and the paper
journal (``MEMBER_PAGES``); never the live account or the group view. ``add-member NAME`` writes a member with a
generated password straight into the macOS keychain (service ``tim-online-member``), never on screen;
``remove-member NAME`` takes the login away at once. Member names live only in that local file.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

AUTH_FILE_ENV = "TIM_PUBLIC_AUTH_FILE"
AUTH_FILE = Path.home() / "Library/Application Support/TIM/public-auth.json"
# Uzi 16.12.2026 11:33: every page asks for the login first; once logged in a member sees everything except the live
# account and the login list. Uzi 24.12.2026: only the chart and its data feeds are open again (market data, no plans;
# TIM's plans and the reading stay behind the login, see PLAN_PATHS in public_server.py).
PROTECTED = frozenset({"/bitcoin", "/desk", "/guide", "/journal", "/journal/trade", "/live", "/reading", "/analyses", "/group", "/logins",
                       "/name", "/api/plan-journal"})
MEMBERS_FILE_ENV = "TIM_PUBLIC_MEMBERS_FILE"
MEMBERS_FILE_NAME = "public-auth-members.json"
# What a member login opens: everything but the live account and the login list (Uzi 16.12.2026).
OWNER_ONLY = frozenset({"/live", "/logins"})
MEMBER_PAGES = (PROTECTED | {"/chart", "/api/chart/live"}) - OWNER_ONLY  # the open chart gives members their plans
MAX_MEMBERS, MAX_MEMBERS_FILE_BYTES = 50, 65_536
MEMBER_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
KEYCHAIN_SERVICE = "tim-online-member"
# Who logged in from which device (Uzi 16.12.2026: "alle Geräte und Benutzer sollten sich identifizieren").
LOGIN_LOG_NAME = "public-login-log.jsonl"
LOG_KEEP, LOG_MAX_BYTES, LOG_QUIET = 500, 262_144, 6 * 3600  # entries kept, file cap, same user+device+IP once per 6 h
# Uzi 16.12.2026: one shared member login; each person types a name once and the device keeps it in a signed cookie.
DEVICE_COOKIE, DEVICE_SECRET_NAME, COOKIE_DAYS = "tim_device", "public-device-secret", 365
PERSON_NAME = re.compile(r"[^\W_][\w .'-]{0,31}")
ITERATIONS = 600_000
MAX_AUTH_FILE_BYTES = 4096
MAX_HEADER = 512
REALM = "TIM private pages"
FAIL_LIMIT, FAIL_WINDOW = 5, 300  # failed logins per client in this many seconds, then a pause
CHECK_WAIT = 2.0  # seconds a login waits for the single slow-check slot before it is told to retry


def auth_file() -> Path:
    return Path(os.environ.get(AUTH_FILE_ENV) or AUTH_FILE)


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> dict:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return {"user": "", "salt": salt.hex(), "hash": digest.hex(), "iterations": iterations}


def members_file() -> Path:
    """The member logins sit next to the owner's login unless named on their own."""
    return Path(os.environ.get(MEMBERS_FILE_ENV) or auth_file().with_name(MEMBERS_FILE_NAME))


def _record(raw: object) -> dict | None:
    try:
        user, salt, digest, rounds = str(raw["user"]), bytes.fromhex(raw["salt"]), bytes.fromhex(raw["hash"]), int(raw["iterations"])  # type: ignore[index]
    except (ValueError, KeyError, TypeError):
        return None
    if not user or not salt or not digest or rounds < 100_000:
        return None
    return {"user": user, "salt": salt, "hash": digest, "iterations": rounds}


def load_credentials(path: Path | None = None) -> dict | None:
    """User, salt, hash and iterations; ``None`` when the file is missing, too big or incomplete."""
    path = path or auth_file()
    try:
        if path.stat().st_size > MAX_AUTH_FILE_BYTES:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _record(raw)


def load_members(path: Path | None = None) -> list[dict]:
    """The view-only member logins; none when the file is missing, too big or broken (members stay out)."""
    path = path or members_file()
    try:
        if path.stat().st_size > MAX_MEMBERS_FILE_BYTES:
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = raw["members"][:MAX_MEMBERS]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    records = [_record(entry) for entry in entries] if isinstance(entries, list) else []
    return [record for record in records if record]


def match_login(authorization: str | None, owner: dict | None, members: list[dict]) -> tuple[dict, str] | None:
    """Which stored login the header names (owner first), with its role; the password is not checked here."""
    if not owner or not authorization or len(authorization) > MAX_HEADER:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        user = base64.b64decode(token.strip(), validate=True).decode().partition(":")[0]
    except (binascii.Error, ValueError):
        return None
    if hmac.compare_digest(user.encode(), owner["user"].encode()):
        return owner, "owner"
    for member in members:
        if hmac.compare_digest(user.encode(), member["user"].encode()):
            return member, "member"
    return None


def may_open(role: str, path: str) -> bool:
    """The owner opens everything; a member only ``MEMBER_PAGES``."""
    return role == "owner" or (role == "member" and path in MEMBER_PAGES)


def check_login(authorization: str | None, credentials: dict | None) -> bool:
    if not credentials or not authorization or len(authorization) > MAX_HEADER:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        user, _, password = base64.b64decode(token.strip(), validate=True).decode().partition(":")
    except (binascii.Error, ValueError):
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), credentials["salt"], credentials["iterations"])
    user_ok = hmac.compare_digest(user.encode(), credentials["user"].encode())
    return hmac.compare_digest(digest, credentials["hash"]) and user_ok


class FailureLimiter:
    """Pauses password guessing per client. Each attempt is counted before the slow check, under one lock, so a
    burst cannot get past the limit.

    There is no lock-out over all clients: anybody could trigger it and shut the owner out. Instead the server
    runs one slow check at a time (``check_slot`` in the public server), which bounds both the CPU and the number
    of guesses per second however a guesser names itself; the generated password is far too long for that rate."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock, self.lock = clock, threading.Lock()
        self.fails: dict[str, list[float]] = {}

    def reserve(self, key: str) -> bool:
        """Count one attempt; False when this client is over its limit."""
        now = self.clock()
        with self.lock:
            recent = [t for t in self.fails.get(key, []) if now - t < FAIL_WINDOW]
            if len(recent) >= FAIL_LIMIT:
                self.fails[key] = recent
                return False
            if len(self.fails) > 10_000:
                self.fails = {k: v for k, v in self.fails.items() if v and now - v[-1] < FAIL_WINDOW}
            self.fails[key] = recent + [now]
            return True

    def release(self, key: str) -> None:
        """A correct login, or a check that never ran, does not count."""
        with self.lock:
            if self.fails.get(key):
                self.fails[key].pop()


class KnownLogins:
    """Remembers a login that passed the slow check for a few minutes (as a keyed digest, never the password).

    Bound to the login file's hash, so a new password forgets the old one at once."""

    TTL, MAX = 600.0, 64

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock, self.lock, self.secret = clock, threading.Lock(), secrets.token_bytes(32)
        self.seen: dict[bytes, float] = {}

    def _key(self, authorization: str, credentials: dict) -> bytes:
        return hmac.new(self.secret, credentials["hash"] + credentials["user"].encode() + b"\0" + authorization.encode(), "sha256").digest()

    def has(self, authorization: str, credentials: dict) -> bool:
        if len(authorization) > MAX_HEADER:
            return False
        key = self._key(authorization, credentials)
        with self.lock:
            stamp = self.seen.get(key)
            return stamp is not None and self.clock() - stamp < self.TTL

    def add(self, authorization: str, credentials: dict) -> None:
        with self.lock:
            if len(self.seen) >= self.MAX:
                self.seen.clear()
            self.seen[self._key(authorization, credentials)] = self.clock()


def init_login(path: Path | None = None, user: str = "uzi") -> str:
    """Write a new login file (0600) and return the generated password."""
    path = path or auth_file()
    password = secrets.token_urlsafe(18)
    record = {**hash_password(password), "user": user}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    os.replace(tmp, path)
    return password


def login_log_file() -> Path:
    return auth_file().with_name(LOGIN_LOG_NAME)


def clean_person(raw: str | None) -> str | None:
    """A typed name, trimmed; None when empty, too long or with odd characters."""
    name = " ".join((raw or "").split())
    return name if PERSON_NAME.fullmatch(name) else None


_SECRET_LOCK = threading.Lock()
_SECRET: list[tuple[Path, bytes]] = []


def device_secret(path: Path | None = None) -> bytes:
    """The key that signs device cookies; made once and kept next to the login file (0600). If the file cannot be
    written the key lives in memory until the next restart, so nobody is locked out."""
    path = path or auth_file().with_name(DEVICE_SECRET_NAME)
    with _SECRET_LOCK:
        for known_path, known in _SECRET:
            if known_path == path:
                return known
        try:
            secret = bytes.fromhex(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            secret = b""
        if len(secret) < 32:
            secret = secrets.token_bytes(32)
            try:
                _write_private(path, secret.hex())
            except OSError:
                pass
        _SECRET.append((path, secret))
        return secret


def _sign(body: bytes, secret: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(secret, body, "sha256").digest()[:18]).decode()


def make_device_cookie(person: str, device: str | None = None, secret: bytes | None = None) -> tuple[str, str]:
    """Cookie value for this person on this device, and the device id (kept when the device already had one)."""
    device = device or secrets.token_hex(6)
    body = base64.urlsafe_b64encode(json.dumps({"d": device, "n": person}, ensure_ascii=False).encode()).decode()
    return body + "." + _sign(body.encode(), secret or device_secret()), device


def read_device_cookie(header: str | None, secret: bytes | None = None) -> dict | None:
    """``{"device", "person"}`` from a valid, untampered cookie; else None."""
    if not header or len(header) > 4096:
        return None
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key != DEVICE_COOKIE or "." not in value:
            continue
        body, _, mac = value.rpartition(".")
        if not hmac.compare_digest(mac.encode(), _sign(body.encode(), secret or device_secret()).encode()):
            return None
        try:
            raw = json.loads(base64.urlsafe_b64decode(body.encode()))
            device, person = str(raw["d"])[:16], clean_person(raw["n"])
        except (ValueError, KeyError, TypeError):
            return None
        return {"device": device, "person": person} if person else None
    return None


def device_name(user_agent: str | None) -> str:
    """A short, readable device from the browser's own description, e.g. ``iPhone · Safari``."""
    ua = (user_agent or "")[:400]
    system = next((name for key, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                          ("Windows", "Windows"), ("Macintosh", "Mac"), ("CrOS", "ChromeOS"),
                                          ("Linux", "Linux")) if key in ua), "unbekannt")
    browser = next((name for key, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("FxiOS", "Firefox"),
                                           ("CriOS", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari"), ("curl/", "curl"))
                    if key in ua), "")
    return f"{system} · {browser}" if browser else system


class LoginLog:
    """Appends one line per login to a local file (0600), at most once per user, device and address in six hours."""

    PER_CLIENT_HOUR, MAX_KEYS = 30, 2000

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock, self.lock, self.last = clock, threading.Lock(), {}
        self.per_client: dict[str, list[float]] = {}

    def record(self, user: str, role: str, user_agent: str | None, client: str, path: Path | None = None,
               person: str = "", device_id: str = "") -> None:
        path = path or login_log_file()
        device, now = device_name(user_agent), self.clock()
        key = (user, device, client, person)
        with self.lock:
            if now - self.last.get(key, -LOG_QUIET) < LOG_QUIET:
                return
            recent = [t for t in self.per_client.get(client, []) if now - t < 3600]
            if len(recent) >= self.PER_CLIENT_HOUR:  # one visitor cannot flood the list
                return
            if len(self.last) > self.MAX_KEYS or len(self.per_client) > self.MAX_KEYS:
                self.last, self.per_client = {}, {}
            self.last[key], self.per_client[client] = now, recent + [now]
            line = json.dumps({"t": round(now), "user": user, "role": role, "device": device, "ip": client[:64],
                               "person": person, "device_id": device_id}, ensure_ascii=False) + "\n"
            try:
                if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
                    kept = path.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_KEEP:]
                    _write_private(path, "\n".join(kept) + "\n")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError:
                pass  # a full disk must not lock anybody out


def read_login_log(path: Path | None = None, limit: int = 200) -> list[dict]:
    """Newest first; broken lines are skipped."""
    path = path or login_log_file()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_KEEP:]
    except OSError:
        return []
    entries = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            entries.append({"t": int(entry["t"]), "user": str(entry["user"]), "role": str(entry.get("role", "")),
                            "device": str(entry.get("device", "")), "ip": str(entry.get("ip", "")),
                            "person": str(entry.get("person") or ""), "device_id": str(entry.get("device_id") or "")})
        except (ValueError, KeyError, TypeError):
            continue
    return entries[:limit]


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _write_members(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"members": records}, handle)
    os.replace(tmp, path)


def _raw_members(path: Path) -> list[dict]:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["members"]
    except FileNotFoundError:
        return []
    if not isinstance(entries, list):
        raise TypeError("member file is broken; not touching it")
    return entries


def check_member_name(name: str) -> None:
    owner = load_credentials()
    if not MEMBER_NAME.fullmatch(name) or (owner and name == owner["user"]):
        raise ValueError("member name: 1-32 of a-z 0-9 _ -, not the owner's name")


def add_member(name: str, path: Path | None = None, password: str | None = None) -> str:
    """Add or renew one member login (0600 file) and return its password (generated unless given)."""
    path = path or members_file()
    check_member_name(name)
    entries = [entry for entry in _raw_members(path) if isinstance(entry, dict) and entry.get("user") != name]
    if len(entries) >= MAX_MEMBERS:
        raise ValueError(f"at most {MAX_MEMBERS} members")
    password = password or secrets.token_urlsafe(18)
    _write_members(path, entries + [{**hash_password(password), "user": name}])
    return password


def remove_member(name: str, path: Path | None = None) -> bool:
    path = path or members_file()
    entries = _raw_members(path)
    kept = [entry for entry in entries if not isinstance(entry, dict) or entry.get("user") != name]
    if len(kept) != len(entries):
        _write_members(path, kept)
    return len(kept) != len(entries)


def store_in_keychain(name: str, password: str) -> None:
    """Put the member password into the macOS login keychain; sent on stdin, so it is never in a process list.
    Read back afterwards, because ``security -i`` may not report a failed line in its exit code."""
    command = f"add-generic-password -U -s {KEYCHAIN_SERVICE} -a {name} -l 'TIM Online Mitglied {name}' -w '{password}'\n"
    subprocess.run(["/usr/bin/security", "-i"], input=command, text=True, check=True, capture_output=True)
    found = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", name, "-w"],
                           text=True, capture_output=True, check=False)
    if found.returncode != 0 or found.stdout.strip() != password:
        raise RuntimeError("keychain entry could not be written; member not added")


def drop_from_keychain(name: str) -> None:
    subprocess.run(["/usr/bin/security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", name],
                   capture_output=True, check=False)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["init"]:
        target = auth_file()
        print(f"login file: {target}\nuser: uzi\npassword (shown once): {init_login(target)}")
    elif len(args) == 2 and args[0] == "add-member":
        check_member_name(args[1])
        new_password = secrets.token_urlsafe(18)
        store_in_keychain(args[1], new_password)  # first the keychain: a failure there leaves no unknown login behind
        add_member(args[1], password=new_password)
        print(f"member {args[1]} added; password is in the keychain (service {KEYCHAIN_SERVICE}), not shown here")
    elif len(args) == 2 and args[0] == "remove-member":
        removed = remove_member(args[1])
        drop_from_keychain(args[1])
        print(f"member {args[1]} " + ("removed" if removed else "not found"))
    else:
        print("usage: python -m src.dashboard.public_auth init | add-member NAME | remove-member NAME")
        sys.exit(2)
