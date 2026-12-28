"""Read-only public view of the TIM dashboard, in English (for a Cloudflare Tunnel).

Runs next to the Control Center on its own loopback port and serves a fixed
allowlist: the interactive chart, the paper plan journals and the two data
APIs they need, plus the live test account (``/live``, from a status file
the local live trader writes). Nothing else: no Mac, system, worker or approval pages, no
``/api/state``, no LLM call, no form and no POST. The pages are English
renders from ``src/dashboard/public_en.py``; the German Control Center on 8765
is unchanged. Every page carries the note "research, not financial advice".

Off by default. ``TIM_PUBLIC_DASHBOARD=true`` or the flag file
``~/Library/Application Support/TIM/public-dashboard.enabled`` starts it; the tunnel itself is
started by the owner outside TIM (see ``ops/macos/PUBLIC_DASHBOARD.md``).
"""

from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

from src.dashboard.constants import MAX_RESPONSE_BYTES
from src.dashboard import public_auth
from src.dashboard.layout import _content_security_policy
from src.dashboard.security import _require_loopback_host
from src.dashboard.ttl_cache import TTLCache, gzip_json

DEFAULT_PORT = 8780
PLAN_PATHS = frozenset({"/chart", "/api/chart/live"})
LOCAL_OPEN = frozenset({"/chart", "/guide", "/api/chart/live", "/api/chart/depth", "/api/chart/tick"})  # open, but TIM's plans on them need the login
PAGES = ("/chart", "/bitcoin", "/desk", "/guide", "/journal", "/journal/trade", "/live", "/reading", "/analyses", "/group", "/logins", "/name")
# Query keys a public page or API may pass on; everything else is dropped before rendering.
QUERY_KEYS = {"/chart": ("symbol", "tf"), "/bitcoin": ("lang",), "/desk": ("lang",), "/guide": ("lang",), "/journal": ("rule",), "/journal/trade": ("rule", "id"), "/live": (), "/reading": ("tf", "lang"), "/analyses": ("m", "lang"), "/group": ("lang",), "/logins": (), "/name": ("n",), "/api/chart/live": ("symbol", "tf", "market"), "/api/chart/depth": ("symbol", "market", "tf"), "/api/chart/tick": ("symbol", "tf", "market"), "/api/plan-journal": ("rule",)}
PAGE_TTL = 10.0        # seconds a rendered public page is reused
DESK_EVERY = 300.0     # the market read (/desk) is recomputed in the background this often, never per click
DESK_TICK = 15.0       # between two full reads: a cheap price look this often; a crossed line redoes the read
API_TTL = 5.0          # seconds a data answer is reused
READING_TTL = 15.0     # seconds the 30m/4h charts behind the reading are reused (the open chart asks every 5 s)
# The live price and the order book are asked every second (Uzi 10.12.2026, "kurs live"): kept one second only.
FAST_API_TTL = {"/api/chart/tick": 1.0, "/api/chart/depth": 1.0}
RATE_PER_MINUTE = 600  # requests per client and minute: two charts asking price and book every second
                       # need ~260 (Uzi 10.12.2026); logins have their own pause (login_gate)
MAX_BUSY = 8           # renders running at the same time
MAX_URL = 512
BOARD_IMAGES = "/analyses/img/"  # pictures of the watch board, file name after it
# Written every few minutes by the local live trader (outside the repo, read-only key, no secrets inside).
LIVE_STATUS_FILE = Path(os.environ.get("TIM_LIVE_STATUS_FILE", Path.home() / "Library/Application Support/TIM/live_status.json"))
MAX_LIVE_STATUS_BYTES = 16_384


def max_age(raw_path: str) -> str:
    """Browser keep time: one second for the live price and the order book, else five."""
    return "public, max-age=1" if urlparse(raw_path).path in FAST_API_TTL else "public, max-age=5"


def path_is_private(raw_path: str) -> bool:
    return (urlparse(raw_path).path.rstrip("/") or "/") in public_auth.PROTECTED


def clean_query(path: str, query: dict[str, list[str]]) -> dict[str, str]:
    """Only the allowed keys, one short value each."""
    return {key: query[key][0][:32 if key in ("id", "n") else 16] for key in QUERY_KEYS.get(path, ()) if query.get(key) and query[key][0]}



def desk_now_path() -> Path:
    raw = os.environ.get("TIM_DESK_NOW_FILE")
    return Path(raw) if raw else Path.home() / "Library" / "Application Support" / "TIM" / "desk" / "desk_now.json"


def write_desk_now(desk: dict[str, Any], path: Path | None = None) -> bool:
    """The fresh market read plus the "TIM jetzt" verdict as a file for the Bitunix bot (Uzi 17.12.2026: TIM trades
    BTC on Bitunix). Written atomically; any error is swallowed so the page never suffers from it."""
    from src.dashboard import market_desk

    path = path or desk_now_path()
    try:
        doc = {"generated_at": desk.get("generated_at"), "price": desk.get("price"), "plans": desk.get("plans") or [],
               "verdict": market_desk.verdict(desk, "de")}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001 - the file is extra, the page comes first
        return False

class RateLimiter:
    """Fixed one-minute window per client key."""

    def __init__(self, per_minute: int = RATE_PER_MINUTE, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_minute, self.clock = per_minute, clock
        self.lock = threading.Lock()
        self.windows: dict[str, tuple[float, int]] = {}

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self.lock:
            start, count = self.windows.get(key, (now, 0))
            if now - start >= 60:
                start, count = now, 0
            if count >= self.per_minute:
                self.windows[key] = (start, count)
                return False
            self.windows[key] = (start, count + 1)
            if len(self.windows) > 10_000:  # forget old clients so the table stays small
                self.windows = {k: v for k, v in self.windows.items() if now - v[0] < 60}
            return True


class PublicDashboardServer:
    """Allowlisted, GET-only view; binds loopback only, the tunnel reaches it from the same machine."""

    def __init__(self, state: Any, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 limiter: RateLimiter | None = None, cache: TTLCache | None = None) -> None:
        host = _require_loopback_host(host)
        self.state, self.host, self.port = state, host, port
        self.live_status_file = LIVE_STATUS_FILE
        self.limiter, self.cache = limiter or RateLimiter(), cache or TTLCache()
        self.login_failures = public_auth.FailureLimiter()
        self.known_logins = public_auth.KnownLogins()
        self.login_log = public_auth.LoginLog()
        self.check_slot = threading.Lock()  # one slow password check at a time
        self.check_same = {}  # one lock per login header: parallel requests of one page wait for the first check
        self.check_same_guard = threading.Lock()
        self.busy = threading.BoundedSemaphore(MAX_BUSY)
        from src.dashboard.reading_archive import ReadingArchive

        self.archive = ReadingArchive()  # TIM's readings per closed candle (Uzi 07.12.2026); kept, no longer shown
        from src.dashboard.watch_board import board_dir

        self.watch_board_dir = board_dir()  # pictures and observations per market for /analyses (Uzi 15.12.2026)
        from src.dashboard.group_view import view_dir

        self.group_view_dir = view_dir()  # the signal group's summed-up view for /group (Uzi 16.12.2026)
        self.desk: dict[str, Any] | None = None  # the market read for /desk, refreshed by desk_loop
        self.desk_stop = threading.Event()
        self.desk_thread: threading.Thread | None = None
        self.selftest: dict[str, Any] | None = None  # TIM's check of its own pages (Uzi 26.12.2026), owner only
        self.recorder = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "TIM-public"
            sys_version = ""

            def respond(self, status: int, payload: bytes, content_type: str, csp: str | None = None,
                        location: str | None = None, head: bool = False, challenge: bool = False,
                        private: bool = False, cookie: str | None = None) -> None:
                if len(payload) > MAX_RESPONSE_BYTES:
                    status, payload, content_type = 413, b'{"error":"too large"}', "application/json"
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                packed = gzip_json(payload, content_type, self.headers.get("Accept-Encoding"))
                if packed is not None:
                    payload = packed
                    self.send_header("Content-Encoding", "gzip")
                if content_type.startswith("application/json"):
                    self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store" if private or path_is_private(self.path) else max_age(self.path) if status == 200 else "no-store")
                if challenge:
                    self.send_header("WWW-Authenticate", f'Basic realm="{public_auth.REALM}", charset="UTF-8"')
                self.send_header("Content-Security-Policy", csp or _content_security_policy())
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Robots-Tag", "noindex, nofollow")
                self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                if location:
                    self.send_header("Location", location)
                if cookie:
                    self.send_header("Set-Cookie", f"{public_auth.DEVICE_COOKIE}={cookie}; Max-Age={public_auth.COOKIE_DAYS * 86400}; "
                                     "Path=/; HttpOnly; Secure; SameSite=Lax")
                self.end_headers()
                if not head:
                    self.wfile.write(payload)

            def client(self) -> str:
                # The tunnel names the visitor: Cloudflare in CF-Connecting-IP, ngrok as the last
                # X-Forwarded-For entry (the one the tunnel appended). Without a tunnel the peer is local.
                forwarded = [part.strip() for part in (self.headers.get("X-Forwarded-For") or "").split(",") if part.strip()]
                return (self.headers.get("CF-Connecting-IP") or (forwarded[-1] if forwarded else "") or self.client_address[0] or "?")[:64]

            def do_HEAD(self):
                self.do_GET(head=True)

            def do_GET(self, head: bool = False):
                if len(self.path) > MAX_URL:
                    return self.respond(414, b'{"error":"url too long"}', "application/json", head=head)
                if not outer.limiter.allow(self.client()):
                    return self.respond(429, b'{"error":"too many requests"}', "application/json", head=head)
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                if path == "/":
                    return self.respond(302, b"", "text/plain", location="/chart", head=head)
                if path == "/robots.txt":
                    return self.respond(200, b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8", head=head)
                from src.dashboard.pages.chart import CHART_SCRIPTS
                from src.dashboard.pwa import assets as pwa_assets

                if path in pwa_assets():
                    body, kind = pwa_assets()[path]
                    return self.respond(200, body, kind, head=head)

                if path.startswith(BOARD_IMAGES):  # the chart pictures of /analyses, behind the same login
                    denied = outer.login_gate(self.client(), self.headers.get("Authorization"), "/analyses", self.headers.get("User-Agent"), self.headers.get("Cookie"))
                    if denied:
                        return self.respond(denied, b'{"error":"login required"}', "application/json", head=head,
                                            challenge=denied == 401)
                    from src.dashboard.watch_board import image

                    picture = image(path[len(BOARD_IMAGES):], outer.watch_board_dir)
                    if picture is None:
                        return self.respond(404, b'{"error":"not found"}', "application/json", head=head)
                    return self.respond(200, picture, "image/png", head=head, private=True)

                if path in CHART_SCRIPTS:
                    return self.respond(200, CHART_SCRIPTS[path], "text/javascript; charset=utf-8", head=head)
                from src.dashboard import public_en as pages_en

                if path not in QUERY_KEYS or (path == "/reading" and not pages_en.READING_PAGE_ON):
                    return self.respond(404, b'{"error":"not found"}', "application/json", head=head)
                if path in public_auth.PROTECTED and not self.health_probe(path):
                    denied = outer.login_gate(self.client(), self.headers.get("Authorization"), path, self.headers.get("User-Agent"), self.headers.get("Cookie"))
                    if denied:
                        return self.respond(denied, b'{"error":"login required"}', "application/json", head=head,
                                            challenge=denied == 401)
                # The open chart shows TIM's plans only to a logged-in visitor (Uzi 21.11.2026); a wrong or missing
                # login simply gets the chart without them, and still counts as a failed attempt.
                member = path in PLAN_PATHS and bool(self.headers.get("Authorization")) and \
                    outer.login_gate(self.client(), self.headers.get("Authorization"), path, self.headers.get("User-Agent"), self.headers.get("Cookie")) is None
                query = clean_query(path, parse_qs(parsed.query))
                # Uzi 16.12.2026: one shared member login; each person names themselves once per device.
                logged_in = path in public_auth.PROTECTED or member
                role = outer.role_of(self.headers.get("Authorization")) if logged_in else ""
                if path == "/name":  # the name question is off for pages (Uzi 20.12.2026); /name itself stays
                    return self.name_step(path, query, role, head)
                if not outer.busy.acquire(blocking=False):
                    return self.respond(503, b'{"error":"busy"}', "application/json", head=head)
                try:
                    owner = role == "owner"  # owner-only parts of a page (group calls on /journal) get their own cache entry
                    key = path + ("!member" if member else "") + ("!owner" if owner else "") + "?" + urlencode(sorted(query.items()))
                    if path in PAGES:
                        page = outer.cache.get(key, PAGE_TTL, lambda: outer.render_page(path, query, member, owner))
                        if page is None:
                            return self.respond(404, b'{"error":"not found"}', "application/json", head=head)
                        from src.dashboard.btc_views import csp as btc_csp
                        from src.dashboard.public_en import archive_csp, desk_csp, journal_csp, reading_csp

                        csp = reading_csp() if path == "/reading" else desk_csp() if path in ("/chart", "/desk") else btc_csp() if path == "/bitcoin" else \
                            archive_csp() if path in ("/analyses", "/group", "/logins") else journal_csp()
                        return self.respond(200, page.encode(), "text/html; charset=utf-8", csp=csp, head=head, private=member)
                    payload = outer.cache.get(key, FAST_API_TTL.get(path, API_TTL), lambda: outer.render_api(path, query, member))
                    return self.respond(200, payload, "application/json", head=head, private=member)
                except Exception as exc:  # noqa: BLE001 - a visitor gets a short error, never a trace
                    return self.respond(500, json.dumps({"error": type(exc).__name__}).encode(), "application/json", head=head)
                finally:
                    outer.busy.release()

            def name_step(self, path: str, query: dict[str, str], role: str, head: bool):
                """Ask for the name, or keep a typed one in a signed cookie for this device and go on to the chart."""
                from src.dashboard.public_en import name_csp, name_page

                person = public_auth.clean_person(query.get("n")) if path == "/name" else None
                if person:
                    seen = public_auth.read_device_cookie(self.headers.get("Cookie")) or {}
                    value, device = public_auth.make_device_cookie(person, seen.get("device"))
                    user = (public_auth.match_login(self.headers.get("Authorization"), public_auth.load_credentials(),
                                                    public_auth.load_members()) or ({"user": "?"}, ""))[0]["user"]
                    outer.login_log.record(user, role or "owner", self.headers.get("User-Agent"), self.client(),
                                           person=person, device_id=device)
                    return self.respond(302, b"", "text/plain", location="/chart", head=head, private=True, cookie=value)
                page = name_page(bool(query.get("n")))
                return self.respond(200, page.encode(), "text/html; charset=utf-8", csp=name_csp(), head=head, private=True)

            def health_probe(self, path: str) -> bool:
                """The Mac itself still sees the chart (market data, no plans) without a login: its deploy check asks for
                /chart and rolls the deploy back on anything but 200, and the local chart checks load its data. Such a
                request comes on the loopback address without the tunnel's headers; every visitor through the tunnel
                carries them."""
                return path in LOCAL_OPEN and self.client_address[0] in ("127.0.0.1", "::1") and \
                    not self.headers.get("CF-Connecting-IP") and not self.headers.get("X-Forwarded-For")

            def deny(self):
                self.respond(405, b'{"error":"read-only"}', "application/json")

            do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = deny

            def log_message(self, *_):
                pass

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="tim-public-dashboard", daemon=True)

    def role_of(self, authorization: str | None) -> str:
        """Owner or member for a header that already passed ``login_gate``; empty otherwise."""
        found = public_auth.match_login(authorization, public_auth.load_credentials(), public_auth.load_members())
        return found[1] if found else ""

    def login_gate(self, client: str, authorization: str | None, path: str, user_agent: str | None = None,
                   cookie: str | None = None) -> int | None:
        """None when the visitor may open ``path``; 401 asks for the login (also for a member login on an owner-only
        page, so the browser offers to log in as someone else; Uzi 16.12.2026 was stuck on a bare error), 429 pauses
        a guesser, 503 means no login is set up."""
        owner = public_auth.load_credentials()
        if owner is None:
            return 503  # fail closed: without a login file the private pages stay shut
        if not authorization:
            return 401  # no password sent: nothing to check, nothing to count
        found = public_auth.match_login(authorization, owner, public_auth.load_members())
        credentials, role = found or (owner, "")  # an unknown name is checked against the owner and fails
        if role and self.known_logins.has(authorization, credentials):
            # checked a moment ago: an open chart asks every few seconds, the slow check runs once
            return None if public_auth.may_open(role, path) else 401
        if len(authorization) > public_auth.MAX_HEADER:  # never a login: no lock entry, counted as before
            return self._slow_login(client, authorization, path, user_agent, cookie, credentials, role)
        with self.check_same_guard:
            if len(self.check_same) > 64:  # drop only locks nobody holds
                self.check_same = {k: v for k, v in self.check_same.items() if v.locked()}
            same = self.check_same.setdefault(authorization, threading.Lock())
        with same:  # Uzi 24.12.2026: a page with 13 pictures sent 13 checks at once and 7 got 429 (broken pictures)
            if role and self.known_logins.has(authorization, credentials):
                return None if public_auth.may_open(role, path) else 401
            return self._slow_login(client, authorization, path, user_agent, cookie, credentials, role)

    def _slow_login(self, client, authorization, path, user_agent, cookie, credentials, role) -> int | None:
        if not self.login_failures.reserve(client):
            return 429
        if not self.check_slot.acquire(timeout=public_auth.CHECK_WAIT):
            self.login_failures.release(client)  # the check never ran
            return 429
        try:
            passed = public_auth.check_login(authorization, credentials)
        finally:
            self.check_slot.release()
        if passed and role:
            self.login_failures.release(client)
            self.known_logins.add(authorization, credentials)
            seen = public_auth.read_device_cookie(cookie) or {}
            self.login_log.record(credentials["user"], role, user_agent, client,
                                  person=seen.get("person", ""), device_id=seen.get("device", ""))
            return None if public_auth.may_open(role, path) else 401
        return 401

    def journal_paths(self) -> dict[str, Any]:
        """Public journal key -> journal file (the three horizons first, then the earlier 30m versions)."""
        from src.dashboard.state import plan_journal_paths

        return plan_journal_paths(self.state)

    def journals(self) -> dict[str, Any]:
        from src.dashboard.plan_journal import load_view

        # A horizon journal that has not started yet (no file) still gets its tab.
        return {key: load_view(path) for key, path in self.journal_paths().items()}

    def active_methods(self, owner: bool = False) -> dict[str, Any]:
        """State of the methods TIM tests right now (journal start page); a missing or broken file only hides its part."""
        from src.dashboard import journal_active
        from src.dashboard.state import active_method_paths

        paths, journal = active_method_paths(), self.journal_paths()
        found: dict[str, Any] = {}
        for key, loader, path in (("lagebild", journal_active.load_json, journal.get("lagebild")),
                                  ("gehirn", journal_active.load_json, journal.get("gehirn")),
                                  ("gehirn_v2", journal_active.load_json, paths["gehirn_v2"]),
                                  ("sniper", journal_active.load_sniper, paths["sniper"]),
                                  ("coins", journal_active.load_json, paths["coins"])):
            try:  # a broken file only hides its own strategy
                found[key] = loader(path) if path is not None else None
            except Exception:  # noqa: BLE001
                found[key] = None
        for key, loader, path in (("logbook", journal_active.load_logbook, journal_active.REPO / journal_active.LOGBOOK),
                                  ("shadows", journal_active.load_shadows, journal_active.REPO)):
            try:  # studies part of the page (Uzi 16.12.2026); a failure only hides it
                found[key] = loader(path)
            except Exception:  # noqa: BLE001
                found[key] = None
        from src.dashboard import journal_more

        short = journal.get("short")  # the zone verdict lies next to the horizon journals
        more = dict(paths, zones=Path(short).parent / "tim_zonen_urteil.json" if short is not None else None)
        found["more"], found["owner"] = journal_more.load_all(more, owner), owner
        if owner:
            found["selftest"] = self.selftest or {}
        return found

    def summary_html(self, member: bool = False) -> str:
        """English text of what TIM's analysis says now (BTC); a failure only hides it."""
        from src.dashboard.analysis_summary import build_summary, render_en
        from src.dashboard.chart_live import load_plan_journals

        try:
            with self.state.lock:
                trades = dict(getattr(self.state, "footprint", None) or {})
            text = render_en(build_summary(self.state.chart_series(), load_plan_journals(self.journal_paths()) if member else {}, trades=trades or None))
            if not member:  # nothing about plans for a visitor without login, not even "none open"
                text = text.replace("<p>No open paper plans: TIM is waiting.</p>", "").replace("<p>Paper trading is paused.</p>", "")
        except Exception:  # noqa: BLE001 - the public chart must still render
            return ""
        if member:  # the one stand of the market first (Uzi 26.12.2026); the text below is context of its own timeframes
            try:
                from src.dashboard import market_stand

                text = market_stand.line(self.desk, "en", note="This is TIM's one stand for BTC. The text below describes single "
                                         "timeframes and is context, not a second verdict.") + text
            except Exception:  # noqa: BLE001 - a failing stand must not take the chart text with it
                pass
        try:
            from src.dashboard import move_context

            text += move_context.render_en(move_context.shown(self.state.chart_series(), move_context.sources_from_state(self.state)))
        except Exception:  # noqa: BLE001 - the move explanation only hides itself
            pass
        return text

    def desk_html(self) -> str:
        """The market read under the chart. A failure shows the waiting text: a missing box would stop the refresh of the whole page text."""
        from src.dashboard import public_en

        try:
            return public_en.desk_under_chart(self.desk)
        except Exception:  # noqa: BLE001 - the chart must still render
            return public_en.desk_under_chart(None)

    def live_status(self) -> dict[str, Any] | None:
        """The live trader's status file; missing, too big or broken means "no live data"."""
        try:
            path = self.live_status_file
            if path.stat().st_size > MAX_LIVE_STATUS_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def render_page(self, path: str, query: dict[str, str], member: bool = False, owner: bool = False) -> str | None:
        from src.dashboard import public_en

        if path == "/chart":
            return public_en.chart_page(query.get("symbol"), query.get("tf"), self.summary_html(member), self.desk_html() if member else "")
        if path == "/guide":
            return public_en.guide_page(query.get("lang"))
        if path == "/live":
            return public_en.live_page(self.live_status())
        if path == "/reading":
            return self.reading_page(query)
        if path == "/desk":  # Uzi 16.12.2026: price, auction and flow on one page with a live paper reading
            return public_en.desk_page(self.desk, "de" if query.get("lang") == "de" else "en")
        if path == "/bitcoin":  # Uzi 22.12.2026: TIM's view and the second view of Bitcoin, side by side, never mixed
            from src.dashboard import btc_views

            return btc_views.page(self.desk, btc_views.load(self.group_view_dir), "de" if query.get("lang") == "de" else "en", named=owner)
        if path == "/analyses":  # Uzi 15.12.2026: one place per market; the reading archive keeps writing, unshown
            from src.dashboard import watch_board

            lang = query.get("lang") if query.get("lang") in ("en", "de") else "en"
            from src.dashboard import market_stand

            stand = "" if (query.get("m") or "BTC").upper().removesuffix("USDT") != "BTC" else market_stand.line(self.desk, lang, note=(
                "TIMs Stand für BTC beim Laden dieser Seite, gleich wie auf Markt-Read. Die Einträge unten schreibt ein eigener Lauf zu festen Zeiten: "
                "Sie sind Kontext mit eigenem Datum, kein zweites Urteil." if lang == "de" else
                "TIM's stand for BTC when this page was loaded, the same as on Market read. The entries below are written by a separate job at fixed "
                "times: they are context with their own date, not a second verdict."))
            return public_en.board_page(watch_board.load(self.watch_board_dir), query.get("m"), lang, stand)
        if path == "/group":  # Uzi 16.12.2026: the group's theses and lean, prepared by a local job, behind the login
            from src.dashboard import group_view

            return public_en.group_page(group_view.load(self.group_view_dir), "de" if query.get("lang") == "de" else "en", owner)
        if path == "/logins":  # Uzi 16.12.2026: who logged in with which device, owner only
            return public_en.logins_page(public_auth.read_login_log())
        if path == "/journal/trade":
            return public_en.trade_page(self.journals(), query.get("rule", ""), query.get("id", ""))
        return public_en.journal_page(self.journals(), query.get("rule"), active=self.active_methods(owner))

    def chart_model(self, query: dict[str, str], member: bool = False) -> dict[str, Any]:
        """The interactive chart's data (German labels; ``english_chart_model`` translates them)."""
        from src.dashboard.chart_live import build_live_chart
        from src.dashboard.market_context import chart_context
        from src.dashboard.perp_flow import chart_inputs as perp_chart_inputs

        with self.state.lock:
            footprint = dict(self.state.footprint)
            gamma = dict(self.state.gamma)
            gamma_zones = dict(getattr(self.state, "gamma_zones", None) or {})
            liquidation = dict(self.state.liquidation)
            perp, open_interest = perp_chart_inputs(self.state, query.get("symbol"))
            bybit = dict(getattr(self.state, "bybit_flow", None) or {})
            monkey = dict(getattr(self.state, "monkey_bands", None) or {})
        from src.dashboard.chart_live import load_plan_journals, market_picture, prefetch_candles
        from src.dashboard.chart_reading import BASE_TF, BIG_TF
        from src.dashboard.gamma_zones import load as load_zone_watch

        # Uzi 22.11.2026 "öffentlich": the yellow gamma zones (order book wall at a gamma level) on the public chart too.
        zone_watch_path = getattr(self.state, "gamma_zone_watch_path", None)
        series = self.state.chart_series()
        prefetch_candles(query.get("symbol"), (query.get("tf"), *((BASE_TF, BIG_TF) if member else ())), query.get("market"), series, footprint, perp)
        model = build_live_chart(query.get("symbol"), query.get("tf"), series, footprint=footprint,
                                 plan_journals=load_plan_journals(self.journal_paths()) if member else None, gamma=gamma,
                                 market_picture=market_picture(self.journal_paths()) if member else None,
                                 gamma_zones=gamma_zones, gamma_zone_watch=load_zone_watch(zone_watch_path) if zone_watch_path else None,
                                 gamma_log=getattr(self.state, "gamma_log_path", None),
                                 gamma_zone_history=getattr(self.state, "gamma_zone_history_path", None),
                                 liquidation=liquidation, perp=perp, open_interest=open_interest, bybit=bybit, monkey=monkey,
                                 market=query.get("market"),
                                 context=chart_context(query.get("symbol")))
        return model

    def english_model(self, symbol: str | None, tf: str, market: str | None, member: bool) -> dict[str, Any]:
        """One timeframe of the chart as the visitor sees it, cached briefly (the reading needs 30m and 4h on every view)."""
        from src.dashboard.public_en import english_chart_model

        key = f"reading-model|{symbol}|{tf}|{market}|{member}"
        return self.cache.get(key, READING_TTL, lambda: english_chart_model(
            self.chart_model({"symbol": symbol, "tf": tf, "market": market}, member)))

    def reading_overlay(self, query: dict[str, str], shown: dict[str, Any], member: bool) -> dict[str, Any] | None:
        """Uzi 24.11.2026: one reading for every timeframe (details 30m, big picture 4h), drawn on the shown candles."""
        from src.dashboard.chart_reading import unified_overlay

        return unified_overlay(shown, lambda tf: self.english_model(query.get("symbol"), tf, query.get("market"), member))

    def reading_page(self, query: dict[str, str]) -> str:
        """TIM chart reading for logged-in traders (Uzi 23.11.2026): BTC, plain sentences in English or German."""
        from src.dashboard import chart_reading, public_en

        # One reading, one chart (Uzi 24.11.2026): details from 30m, the big picture from 4h, whatever "tf" says.
        lang = query.get("lang") if query.get("lang") in chart_reading.LANGS else "en"
        model = self.english_model("BTCUSDT", chart_reading.BASE_TF, None, True)
        big = self.english_model("BTCUSDT", chart_reading.BIG_TF, None, True)
        reading = chart_reading.build_unified(model, big, lang=lang)
        return public_en.reading_page(chart_reading.render(reading, drawing=False), chart_reading.BASE_TF, lang)

    def render_api(self, path: str, query: dict[str, str], member: bool = False) -> bytes:
        if path == "/api/chart/depth":  # public Binance order book in rows (depth_profile.py), no plans, no login needed
            from src.dashboard.depth_profile import CACHE as DEPTH_CACHE

            return json.dumps(DEPTH_CACHE.get(query.get("symbol"), query.get("market"), query.get("tf")), default=str).encode()
        if path == "/api/chart/tick":  # newest candle of a Binance chart, every second (chart_live.latest_candle)
            from src.dashboard.chart_live import latest_candle

            return json.dumps(latest_candle(query.get("symbol"), query.get("tf"), query.get("market")), default=str).encode()
        if path == "/api/chart/live":
            model = self.chart_model(query, member)
            from src.dashboard.pages.chart import APP_VERSION
            from src.dashboard.public_en import english_chart_model

            out = english_chart_model(model)
            if member:  # TIM's reading as boxes on the chart, for logged-in traders only (Uzi 23.11.2026)
                out["reading"] = self.reading_overlay(query, out, member)
            return json.dumps({**out, "app_version": APP_VERSION}, default=str).encode()
        from src.dashboard.plan_cost_check import with_cost_check
        from src.dashboard.plan_journal import load_view

        journal_path = self.journal_paths().get(query.get("rule", ""), self.state.plan_journal_path)
        return json.dumps(with_cost_check(load_view(journal_path)), default=str).encode()

    def build_desk(self) -> dict[str, Any]:
        """The market read (BTC perp 1h) from the chart model TIM already builds, plus the 4h structure, the gamma
        snapshot and the group's lean in one word (no names, no texts)."""
        from src.dashboard import group_view, market_desk, market_stand
        from src.dashboard.gamma_data import prep_block
        from src.dashboard.session_map import build_session_map

        model = self.english_model("BTCUSDT", "1h", "perp", False)
        try:
            htf = ((build_session_map(self.state.chart_series()).get("htf") or {}).get("4h") or {}).get("state")
        except Exception:  # noqa: BLE001 - the 4h structure is a fallback only
            htf = None
        with self.state.lock:
            gamma = prep_block((self.state.gamma or {}).get("BTCUSDT"))
        view = group_view.load(self.group_view_dir)
        fresh = view.get("built") and time.time() - float(view["built"]) < 12 * 3600
        from src.dashboard import usd_context

        desk = market_desk.build(model, htf, gamma, view.get("mood") if fresh else None, usd=usd_context.CACHE.get())
        return {**desk, "missing_hours": market_stand.model_holes(model)}

    def desk_price(self) -> float | None:
        from src.dashboard.shell import _last_price

        try:
            return _last_price(self.state)[0]
        except Exception:  # noqa: BLE001 - no price: the 5-minute rhythm still runs
            return None

    def desk_loop(self) -> None:
        """Full read every 5 minutes; in between a cheap price look every DESK_TICK seconds, and when the price
        crosses one of the read's named lines (if-then level, target, value edge, wall) the read is redone at once
        (Uzi 16.12.2026 17:41: "wenn die überquert wird ... dass er dann direkt sein Loop wieder startet")."""
        from src.dashboard import market_desk

        due, last_px, last_cross = 0.0, None, 0.0
        while not self.desk_stop.is_set():
            now, px, trigger = time.time(), self.desk_price(), None
            if now < due and now - last_cross >= market_desk.CROSS_GAP:
                trigger = market_desk.crossed(last_px, px, self.desk)
            if now >= due or trigger:
                try:
                    fresh = self.build_desk()
                except Exception as exc:  # noqa: BLE001 - keep the last read, try again soon
                    fresh = {"status": "ERROR", "error": type(exc).__name__}
                ok = fresh.get("status") == "OK"
                if ok and trigger:
                    fresh["trigger"] = {"title": trigger["title"], "price": trigger["price"]}
                    last_cross = now
                if ok or not (self.desk or {}).get("status") == "OK":  # a short gap in the data never hides the last good read
                    self.desk = fresh
                if ok:
                    write_desk_now(fresh)
                due = now + (DESK_EVERY if ok else 30.0)
            last_px = px or last_px
            self.desk_stop.wait(DESK_TICK)

    def selftest_loop(self) -> None:
        """TIM checks its own pages after the start and then every few hours; a failure of the run only leaves the old result."""
        from src.dashboard import selftest

        wait = selftest.FIRST_AFTER_S
        while not self.desk_stop.wait(wait):
            try:
                self.selftest = selftest.run(self)
            except Exception as exc:  # noqa: BLE001 - the check must never stop the server
                self.selftest = selftest.run_failed(exc)
            wait = selftest.EVERY_S if self.selftest["passed"] == self.selftest["total"] else selftest.RETRY_S

    def start(self) -> None:
        self.thread.start()
        self.desk_thread = threading.Thread(target=self.desk_loop, name="tim-public-desk", daemon=True)
        self.desk_thread.start()
        threading.Thread(target=self.selftest_loop, name="tim-public-selftest", daemon=True).start()
        from src.dashboard import depth_profile, depth_stream  # live order book, only with TIM_DEPTH_STREAM=1
        depth_stream.start(depth_profile.CACHE)

    def start_archive(self) -> None:
        """Uzi 07.12.2026: write TIM's reading after every closed 30m/1h/4h/1d/1w candle (BTC), for /analyses."""
        from src.dashboard.reading_archive import SYMBOL, ReadingRecorder

        if self.recorder is None:
            self.recorder = ReadingRecorder(lambda tf: self.english_model(SYMBOL, tf, None, False), self.archive)
            self.recorder.start()

    def stop(self) -> None:
        self.desk_stop.set()
        if self.recorder is not None:
            self.recorder.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
