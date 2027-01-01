#!/Library/TIM-selffix/python/bin/python3 -IBS
"""Starts one role of docs/SELF_FIX_LOOP.md as its own macOS user. The only self-fix program that ever runs as root.

The publisher may start four commands through sudo (etc/sudoers), everything else needs the operator's password. Whatever
runs here gets: its own user without any further group, a network rule of the kernel (pf) for exactly this user, a proxy that
knows only the hosts of this role, builder and tester also a macOS sandbox, a hard time limit, and at the end every process
of this user is killed, detached ones included. Nothing runs without a passed check of install.py for exactly these files.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, Any, NoReturn

BASE, DATA = Path("/Library/TIM-selffix"), Path("/private/var/tim-selffix")
CONTROL, SECRETS, SUDOERS = DATA / "control", DATA / "secrets", Path("/private/etc/sudoers.d/tim-selffix")
PYTHON = str(BASE / "python/bin/python3")
ANCHOR = "com.apple/tim-selffix"  # below the anchor that macOS's own pf.conf evaluates, so that file stays untouched
ROLES = {"publisher": 611, "reviewer": 612, "builder": 613, "tester": 614}
GITHUB = ("github.com", "api.github.com")
HOSTS = {"publisher": GITHUB, "reviewer": (*GITHUB, "chatgpt.com", "auth.openai.com", "api.openai.com"), "builder": ("opencode.ai",)}
PROXY_PORTS = {"publisher": 18611, "reviewer": 18612, "builder": 18613}
SANDBOXED = {"builder", "tester"}
FROM_PUBLISHER = {"builder", "tester", "reviewer", "measure"}
LIMITS = {"builder": 900, "tester": 5400, "reviewer": 1800, "publisher": 21600, "login": 900, "resolve": 300, "probe": 240, "linger": 5}
MAX_INPUT, MAX_OUTPUT, MAX_FILE = 500_000_000, 60_000_000, 300_000_000
MIN_FREE, MAX_LOAD = 15_000_000_000, 15.0
NEW_TEST = re.compile(r"tests/test_selffix_[0-9]{1,9}_[0-9a-f]{16}\.py")
PLAIN = re.compile(r"[A-Za-z0-9 .,:#/_-]{1,200}")


class Refused(RuntimeError):
    """Nothing was started, or what was started has been stopped."""


def output(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}).stdout


def fingerprint() -> str:
    """Every file that decides what a role may do, and the macOS build: an update asks for a new check."""
    digest = hashlib.sha256(output("/usr/bin/sw_vers", "-buildVersion").encode())
    files = [path for folder in ("bin", "etc", "tim") for path in sorted((BASE / folder).rglob("*")) if path.is_file()]
    for path in [*files, SUDOERS]:
        digest.update(f"\0{path}\0".encode() + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def require_proof() -> None:
    try:
        proved = (CONTROL / "proved").read_text(encoding="utf-8").strip()
    except OSError:
        proved = ""
    if proved != fingerprint():
        raise Refused("the separation is not proved for the installed files and this macOS; run the check first")


# --- network -----------------------------------------------------------------------------------------------------------
def pf_on() -> bool:
    return "Status: Enabled" in output("/sbin/pfctl", "-s", "info")


def guard_network() -> None:
    """Load our rules, switch pf on if it is off, and read back that both are in force."""
    output("/sbin/pfctl", "-a", ANCHOR, "-f", str(BASE / "etc/pf.rules"))
    if not pf_on():
        answer = subprocess.run(["/sbin/pfctl", "-E"], capture_output=True, text=True, timeout=60)
        token = re.search(r"Token : ([0-9]+)", answer.stdout + answer.stderr)
        if token:
            (CONTROL / "pf-token").write_text(token[1], encoding="utf-8")
    loaded = output("/sbin/pfctl", "-a", ANCHOR, "-s", "rules")
    blocked = {int(uid) for uid in re.findall(r"^block return out quick inet proto tcp all user = ([0-9]+)", loaded, re.M)}
    if not pf_on() or 'anchor "com.apple/*"' not in output("/sbin/pfctl", "-s", "rules") or blocked != set(ROLES.values()):
        raise Refused("the network rules are not in force")


def foreign_listeners() -> list[int]:
    """TCP ports on which other programs of this Mac listen right now."""
    listing = output("/usr/sbin/netstat", "-anp", "tcp")
    return sorted({int(port) for port in re.findall(r"^tcp\S*\s+\d+\s+\d+\s+\S+\.(\d+)\s+\S+\s+LISTEN", listing, re.M)})


def start_proxy(role: str) -> subprocess.Popen[bytes]:
    nobody = pwd.getpwnam("nobody")
    proxy = subprocess.Popen([PYTHON, "-IBS", str(BASE / "bin/proxy.py"), str(PROXY_PORTS[role]), *HOSTS[role]], user=nobody.pw_uid,
                             group=nobody.pw_gid, extra_groups=[nobody.pw_gid], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd="/", env={}, start_new_session=True)
    assert proxy.stdout
    if proxy.stdout.readline() != b"ready\n":  # an occupied port ends the program, which ends this line too
        proxy.kill()
        proxy.wait()
        raise Refused("the proxy did not start")
    return proxy


# --- processes ---------------------------------------------------------------------------------------------------------
def processes(uid: int) -> list[int]:
    rows = [line.split() for line in output("/bin/ps", "-axo", "pid=,uid=,ruid=,stat=").splitlines()]
    return [int(pid) for pid, user, real, state in rows if uid in {int(user), int(real)} and not state.startswith("Z")]


def end_all(uid: int) -> None:
    """Kill every process of this user. The kernel does it in one call, so a process cannot escape by forking."""
    for _ in range(100):
        if not processes(uid):
            return
        subprocess.run([PYTHON, "-IBSc", "import os; os.kill(-1, 9)"], user=uid, group=uid, extra_groups=[uid], cwd="/", env={},
                       capture_output=True, timeout=30)
        time.sleep(0.1)
    raise Refused(f"processes of user {uid} could not be ended")


def free_shared_memory(uid: int) -> None:
    """A killed PostgreSQL leaves its segment behind; macOS has few, and TIM's own database needs one."""
    name = pwd.getpwuid(uid).pw_name
    for kind in ("-m", "-s"):
        for line in output("/usr/bin/ipcs", kind).splitlines():
            part = line.split()
            if len(part) >= 6 and part[0] in {"m", "s"} and part[4] == name:
                subprocess.run(["/usr/bin/ipcrm", kind, part[1]], capture_output=True, timeout=30)


def limits() -> None:
    for kind, value in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, MAX_FILE), (resource.RLIMIT_NPROC, 400), (resource.RLIMIT_NOFILE, 4096)):
        hard = resource.getrlimit(kind)[1]
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(kind, (value, value))
    os.umask(0o077)
    os.nice(15)  # recordings and the live system come first


def command_of(action: str, arguments: list[str]) -> tuple[str, list[str]]:
    """Role and fixed command line. Arguments are checked here again; sudoers alone is not trusted with patterns."""
    tim, run = [PYTHON, "-IB", str(BASE / "bin/tim.py")], [PYTHON, "-IB"]
    if action == "builder" and not arguments:
        return "builder", [*run, str(BASE / "bin/builder.py")]
    if action == "tester" and (not arguments or len(arguments) == 1 and NEW_TEST.fullmatch(arguments[0])):
        return "tester", [str(BASE / "testenv/bin/python3"), "-IB", str(BASE / "bin/tester.py"), *arguments]
    if action == "reviewer" and arguments in (["judge"], ["pass"], ["withdraw"]):
        return "reviewer", [*tim, "self_fix_review", "--config", str(BASE / "etc/reviewer.json"), *arguments]
    if action == "publisher" and arguments in (["init"], ["tick"]):
        return "publisher", [*tim, "self_fix_loop", "--config", str(BASE / "etc/publisher.json"), *arguments]
    if action == "resolve" and arguments and all(map(PLAIN.fullmatch, arguments)):
        return "publisher", [*tim, "self_fix_resolve", "--config", str(BASE / "etc/publisher.json"), *arguments]
    if action == "login" and not arguments:
        return "reviewer", [str(BASE / "codex/bin/codex"), "login", "--device-auth"]
    if action in {"probe", "linger"} and arguments and arguments[0] in ROLES and arguments[1:] in ([], ["bare"]):
        return arguments[0], [*run, str(BASE / "bin/probe.py"), action, *arguments]
    raise Refused("unknown command")


def environment(role: str, work: Path) -> dict[str, str]:
    home = work if role in SANDBOXED else DATA / role
    env = {"PATH": f"{BASE}/bin:{BASE}/python/bin:/Library/Developer/CommandLineTools/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin",
           "HOME": str(home), "TMPDIR": str(work / "tmp"), "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "USER": pwd.getpwuid(ROLES[role]).pw_name,
           "LOGNAME": pwd.getpwuid(ROLES[role]).pw_name, "SSL_CERT_FILE": "/private/etc/ssl/cert.pem", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    if role in HOSTS:
        proxy = f"http://127.0.0.1:{PROXY_PORTS[role]}"
        env |= {"HTTPS_PROXY": proxy, "https_proxy": proxy, "NO_PROXY": "127.0.0.1,localhost"}
    return env


def supervise(action: str, role: str, command: list[str], interactive: bool, takes_input: bool, sandboxed: bool = True) -> bytes:
    """Run one command to its end or its time limit. Returns its output; refuses on any other end than success."""
    uid, work = ROLES[role], DATA / "work" / role
    if shutil.disk_usage(DATA).free < MIN_FREE:
        raise Refused("too little free disk space")
    if action == "tester" and os.getloadavg()[0] > MAX_LOAD:
        raise Refused("this Mac is too busy")
    with open(CONTROL / f"{role}.lock", "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Refused(f"{role} is already running") from error
        end_all(uid)
        shutil.rmtree(work, ignore_errors=True)
        for folder in (work, work / "tmp"):
            folder.mkdir(mode=0o700)
            os.chown(folder, uid, uid)
        guard_network()
        env = environment(role, work)
        token = SECRETS / f"{role}.token"
        if action in {"publisher", "resolve", "reviewer"}:
            if not token.exists():
                raise Refused(f"no GitHub access is stored for {role}")
            env["GH_TOKEN"] = token.read_text(encoding="utf-8").strip()
        if role in SANDBOXED and sandboxed:
            profile = (BASE / f"etc/{role}.sb").read_text(encoding="utf-8")
            if role == "tester":  # its own helper servers are allowed, whatever listens already is not
                profile += "".join(f'(deny network-outbound (remote ip "localhost:{port}"))\n' for port in foreign_listeners())
            command = ["/usr/bin/sandbox-exec", "-D", f"WORK={work}", "-p", profile, *command]
        proxy, child = start_proxy(role) if role in HOSTS else None, None
        reason = None
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as target, open(CONTROL / f"{action}.log", "wb") as log:
            try:
                if takes_input:
                    copy_input(source)
                child = subprocess.Popen(command, user=uid, group=uid, extra_groups=[uid], cwd=work, env=env, start_new_session=True,
                                         preexec_fn=limits, stdin=source if takes_input else subprocess.DEVNULL,
                                         stdout=None if interactive else target, stderr=None if interactive else log)
                deadline = time.monotonic() + LIMITS[action]
                while reason is None:
                    try:
                        child.wait(timeout=max(0.1, min(5.0, deadline - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            reason = "time limit reached"
                        elif shutil.disk_usage(DATA).free < MIN_FREE:
                            reason = "disk space ran low"
                        elif not pf_on():
                            reason = "the network rules were switched off"
            finally:
                for number in (signal.SIGTERM, signal.SIGHUP):
                    signal.signal(number, signal.SIG_IGN)  # nothing may interrupt the clean-up
                try:
                    end_all(uid)
                finally:
                    if child:
                        child.wait(timeout=30)
                    if proxy:
                        proxy.kill()
                        proxy.wait(timeout=30)
                    free_shared_memory(uid)
                    shutil.rmtree(work, ignore_errors=True)
            if reason or not child or child.returncode:
                raise Refused(reason or f"{action} ended with an error")
            target.seek(0)
            data = target.read(MAX_OUTPUT + 1)
            if len(data) > MAX_OUTPUT:
                raise Refused("too much output")
            return data


def copy_input(target: IO[bytes]) -> None:
    size = 0
    while part := sys.stdin.buffer.read(1 << 20):
        size += len(part)
        if size > MAX_INPUT:
            raise Refused("too much input")
        target.write(part)
    target.seek(0)


def main(argv: list[str]) -> int:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        if os.geteuid() != 0 or not argv:
            raise Refused("needs a command and administrator rights")
        action, arguments = argv[0], argv[1:]
        if int(os.environ.get("SUDO_UID", "0")) in ROLES.values() and action not in FROM_PUBLISHER:
            raise Refused("unknown command")
        if action == "measure" and not arguments:  # until package 5c there is no measurement, and "pending" releases nothing
            print(json.dumps({"result": "pending"}))
            return 0
        role, command = command_of(action, arguments)
        if action not in {"probe", "linger"}:
            require_proof()
        data = supervise(action, role, command, interactive=action in {"publisher", "resolve", "login"},
                         takes_input=action in {"builder", "tester", "reviewer"} or arguments[:1] == ["replace"],
                         sandboxed="bare" not in arguments)  # the check also tries users and network rules without the sandbox
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        return 0
    except (Refused, OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"refused: {type(error).__name__}: {error}"[:300], file=sys.stderr)
        return 1


def stop(number: int, frame: Any) -> NoReturn:
    raise Refused("stopped from outside")  # the clean-up in supervise still runs


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
