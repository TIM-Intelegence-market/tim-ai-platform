#!/Library/TIM-selffix/python/bin/python3 -IBS
"""Starts one role of docs/SELF_FIX_LOOP.md as its own macOS user. The only self-fix program that ever runs as root.

The publisher may start four commands through sudo (etc/sudoers), everything else needs the operator's password. Whatever
runs here gets: its own user without any further group, a network rule of the kernel (pf) for exactly this user, a proxy that
knows only the hosts of this role, builder and tester also a macOS sandbox, a hard time limit, and at the end every process
of this user is killed, detached ones included. Nothing runs without a passed check of install.py for exactly these files.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import pwd
import re
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, Any, Callable

BASE, DATA = Path("/Library/TIM-selffix"), Path("/private/var/tim-selffix")
JOURNAL = DATA / "installation.json"  # written by install.py, the last thing that goes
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
NOTE = r"[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß .,:#/_()-]{0,199}"  # never an option
RESOLVE = re.compile(rf"show|(close|measured)\n[0-9a-f]{{16}}\n{NOTE}|accept\n[0-9a-f]{{16}}\n[0-9]{{1,9}}\n{NOTE}"
                     rf"|replace\n(current\.json|checkpoint\.json|archive/[0-9a-f]{{16}}\.json)\n{NOTE}")
PFCTL = "/sbin/pfctl"
STOPPED: list[int] = []  # signals received; a flag and no exception, so that no clean-up can be cut in half


class Refused(RuntimeError):
    """Nothing was started, or what was started has been stopped."""


def output(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}).stdout


def fingerprint() -> str:
    """Every installed file with its rights, all programs and libraries included, and the macOS build: an update asks for a new check."""
    digest = hashlib.sha256(output("/usr/bin/sw_vers", "-buildVersion").encode())
    for path in [BASE, *sorted(BASE.rglob("*")), SUDOERS]:
        info = path.lstat()
        digest.update(f"\0{path}\0{info.st_mode:o} {info.st_uid} {info.st_gid}\0".encode())
        if path.is_symlink():
            if not Path(os.path.realpath(path)).is_relative_to(os.path.realpath(BASE)):  # what lies outside is not covered by this sum
                raise Refused(f"{path} points out of the installation")
            digest.update(os.fsencode(os.readlink(path)))
        elif path.is_file():
            with open(path, "rb") as stream:
                while block := stream.read(1 << 20):
                    digest.update(block)
    return digest.hexdigest()


def store(path: Path, value: Any) -> None:
    """Complete or not at all, and safely on the disk before anything is done that it describes."""
    draft = path.with_suffix(f".{os.getpid()}")
    with open(draft, "w", encoding="utf-8") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(draft, path)


def boot() -> str:
    """Another value after every restart of this Mac."""
    return output("/usr/sbin/sysctl", "-n", "kern.bootsessionuuid").strip()


def require_installed() -> None:
    """A launcher may have waited while the removal went on. The record of the installation is the last thing a removal deletes."""
    if json.loads(JOURNAL.read_text(encoding="utf-8")).get("removing"):
        raise Refused("the installation is being removed")


def require_account(role: str) -> None:
    user = pwd.getpwnam(f"tim-sf-{role}")
    if (user.pw_uid, user.pw_gid) != (ROLES[role], ROLES[role]):
        raise Refused(f"the user of {role} has another number")


def require_time(deadline: float) -> None:
    if STOPPED:
        raise Refused("stopped from outside")
    if time.monotonic() >= deadline:
        raise Refused("time limit reached")


def wipe(path: Path) -> None:
    """Python's own rmtree gives up on very deep folders, and foreign test code could build one. Gone is only what is really gone."""
    subprocess.run(["/bin/rm", "-rf", "--", str(path)], capture_output=True, timeout=600)
    if os.path.lexists(path):
        raise Refused(f"{path} could not be removed")


def require_proof() -> None:
    try:
        proved = (CONTROL / "proved").read_text(encoding="utf-8").strip()
    except OSError:
        proved = ""
    if proved != fingerprint():
        raise Refused("the separation is not proved for the installed files and this macOS; run the check first")


# --- network -----------------------------------------------------------------------------------------------------------
def rules_in(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.startswith(("pass ", "block "))]


def pf_on() -> bool:
    return "Status: Enabled" in output(PFCTL, "-s", "info")


def wanted_rules(source: Path | None = None) -> list[str]:
    """Every rule of etc/pf.rules in pfctl's own words. Only reads."""
    source = source or BASE / "etc/pf.rules"
    wanted = rules_in(output(PFCTL, "-o", "none", "-nv", "-a", ANCHOR, "-f", str(source)))
    if not 0 < len(wanted) == len(rules_in(source.read_text(encoding="utf-8"))):
        raise Refused("pfctl does not understand every network rule")
    return wanted


def network_holds(source: Path | None = None) -> bool:
    """pf is on, evaluates our anchor, and the kernel holds every single rule of etc/pf.rules in its order."""
    return pf_on() and 'anchor "com.apple/*"' in output(PFCTL, "-s", "rules") and anchor_rules() == wanted_rules(source)


def anchor_rules() -> list[str]:
    """What stands under our anchor. An anchor nobody has used yet may be answered with an error, which means empty."""
    answer = subprocess.run([PFCTL, "-a", ANCHOR, "-s", "rules"], capture_output=True, text=True, timeout=60)
    if answer.returncode and not re.search(r"Invalid argument|not exist|not found", answer.stderr):
        raise Refused(f"pf gives no answer: {answer.stderr.strip()[-200:]}")
    return [line.strip() for line in answer.stdout.splitlines() if line.strip()]


def our_rules() -> list[list[str]]:
    """Every set of rules we ever loaded, in the words of pfctl and in those of the kernel. Anything else under our anchor is not ours."""
    path = CONTROL / "pf-loaded"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def references() -> list[tuple[int, str, int]]:
    """Process number, token and age in seconds of every pfctl that keeps pf switched on. A list we cannot read is an error, not an empty one."""
    text, found = output(PFCTL, "-s", "References"), []
    if "No pf starter references held" in text:
        return []
    if "TOKENS:" not in text:
        raise Refused("the references of pf cannot be read")
    for line in text.split("TOKENS:", 1)[1].splitlines():
        if not line.strip() or line.split()[0] == "PID":
            continue
        row = re.fullmatch(r"\s*(\d+)\s+(.+?)\s+(\d+)\s+(\d+) days? (\d+):(\d+):(\d+)\s*", line)
        if not row:
            raise Refused("the references of pf cannot be read")
        if row[2] == "pfctl":
            days, hours, minutes, seconds = map(int, row.groups()[3:])
            found.append((int(row[1]), row[3], ((days * 24 + hours) * 60 + minutes) * 60 + seconds))
    return found


def our_references() -> list[str]:
    """Tokens that are surely ours. A restart of the Mac ends every reference, and then a process number may belong to somebody else."""
    path, session = CONTROL / "pf-references", boot()
    noted = [entry for entry in json.loads(path.read_text(encoding="utf-8")) if entry[0] == session] if path.exists() else []
    there = references() if noted else []
    tokens = []
    for _, pid, token, asked in noted:  # stopped before the token was noted: then only one of that process and that minute can be ours
        fits = [held for number, held, age in there if number == pid and (held == token if token else -5 < time.time() - age - asked < 90)]
        if len(fits) > 1:
            raise Refused("it is not clear which reference of pf is ours; restart the Mac, which ends them all, and call remove again")
        tokens += fits
    return tokens


def switch_pf_on() -> None:
    """pf counts who wants it on. The process number is written down before that process may ask, so no reference of ours is ever unknown."""
    path, now, asked = CONTROL / "pf-references", boot(), int(time.time())
    known = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    child = subprocess.Popen(["/bin/sh", "-c", 'read go && exec "$0" -E', PFCTL], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        store(path, [*known, [now, child.pid, None, asked]])
        child.communicate(b"go\n", timeout=60)
        token = next((token for pid, token, _ in references() if pid == child.pid), None)
        if child.returncode or not token:
            raise Refused("pf could not be switched on")
        store(path, [*known, [now, child.pid, token, asked]])
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()



def guard_network(source: Path | None = None) -> None:
    """Load our rules, switch pf on if it is off, and read back that both are in force. What holds already is not loaded again under a running role."""
    ours, there = our_rules(), anchor_rules()
    if there and there not in ours:
        raise Refused("somebody else uses our place for network rules")
    if network_holds(source):
        return
    ours += [rules for rules in [wanted_rules(source)] if rules not in ours]
    store(CONTROL / "pf-loaded", ours)  # before the loading
    output(PFCTL, "-o", "none", "-a", ANCHOR, "-f", str(source or BASE / "etc/pf.rules"))
    there = anchor_rules()
    if there and there not in ours:  # the kernel says it in other words: then the start fails below, but remove must know them
        store(CONTROL / "pf-loaded", [*ours, there])
    if not pf_on():
        switch_pf_on()
    if not network_holds(source):
        raise Refused("the network rules are not in force")


def foreign_listeners() -> list[int]:
    """TCP ports on which other programs of this Mac listen right now."""
    listing = output("/usr/sbin/netstat", "-anp", "tcp")
    return sorted({int(port) for port in re.findall(r"^tcp\S*\s+\d+\s+\d+\s+\S+\.(\d+)\s+\S+\s+LISTEN", listing, re.M)})


def start_proxy(role: str, deadline: float) -> subprocess.Popen[bytes]:
    nobody = pwd.getpwnam("nobody")
    proxy = subprocess.Popen([PYTHON, "-IBS", str(BASE / "bin/proxy.py"), str(PROXY_PORTS[role]), *HOSTS[role]], user=nobody.pw_uid,
                             group=nobody.pw_gid, extra_groups=[nobody.pw_gid], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd="/", env={}, start_new_session=True)  # it ends when its standard input closes
    try:
        assert proxy.stdout
        answer, until = b"", min(deadline, time.monotonic() + 30)
        while answer != b"ready\n":
            require_time(until)
            if select.select([proxy.stdout], [], [], 1)[0]:
                part = os.read(proxy.stdout.fileno(), 16)
                if not part:  # an occupied port ends the program, which ends this line too
                    raise Refused("the proxy did not start")
                answer += part
        return proxy
    except BaseException:
        proxy.kill()
        proxy.wait()
        raise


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


def owners(kind: str, number: int) -> set[int]:
    """User numbers of owner and maker, from the kernel: the names ipcs prints may be cut. Every record begins with struct ipc_perm."""
    system, record = ctypes.CDLL(None, use_errno=True), (ctypes.c_uint32 * 256)()
    call, arguments = {"-m": (system.shmctl, (number, 2, ctypes.byref(record))), "-q": (system.msgctl, (number, 2, ctypes.byref(record))),
                       "-s": (system.semctl, (number, 0, 2, ctypes.byref(record)))}[kind]  # 2 is IPC_STAT
    if kind == "-s":
        call.argtypes = [ctypes.c_int] * 3  # the fourth is a variable argument, which Apple's processors pass differently
    if call(*arguments):
        if ctypes.get_errno() in {errno.EINVAL, errno.EIDRM}:
            return set()  # gone since ipcs listed it
        raise OSError(ctypes.get_errno(), f"ipcs {kind} {number} cannot be read")
    first = 0 if sys.platform == "darwin" else 1  # Linux, where only the tests run, puts the key in front
    return {record[first], record[first + 2]}


def shared_memory(uid: int) -> list[tuple[str, str]]:
    """Segments, semaphores and queues this user made or owns. The maker counts too, because a program may give its segment away."""
    found = []
    for kind in ("-m", "-s", "-q"):
        for line in output("/usr/bin/ipcs", kind).splitlines():
            part = line.split()
            if len(part) >= 6 and part[0] == kind[1] and part[1].isdecimal() and uid in owners(kind, int(part[1])):
                found.append((kind, part[1]))
    return found


def free_shared_memory(uid: int) -> None:
    """A killed PostgreSQL leaves its segment behind; macOS has few, and TIM's own database needs one."""
    for kind, number in shared_memory(uid):
        subprocess.run(["/usr/bin/ipcrm", kind, number], capture_output=True, timeout=30)
    if shared_memory(uid):
        raise Refused("shared memory could not be freed")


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
    if action == "resolve" and RESOLVE.fullmatch("\n".join(arguments)):
        return "publisher", [*tim, "self_fix_resolve", "--config", str(BASE / "etc/publisher.json"), *arguments]
    if action == "login" and not arguments:
        return "reviewer", [str(BASE / "codex/bin/codex"), "login", "--device-auth"]
    if action in {"probe", "linger"} and arguments and arguments[0] in ROLES and re.fullmatch(
            r"(bare|[0-9a-f]{16})?", "\n".join(arguments[1:])):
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


def clean_up(uid: int, work: Path, child: subprocess.Popen[bytes] | None, proxy: subprocess.Popen[bytes] | None) -> list[str]:
    """Every step runs, whatever happens to the others. Returns what did not work."""
    def end_proxy() -> None:
        if proxy:
            proxy.kill()
            proxy.wait(timeout=30)

    steps: list[Callable[[], Any]] = [lambda: end_all(uid), lambda: child and child.wait(timeout=30), end_proxy, lambda: free_shared_memory(uid),
                                      lambda: wipe(work)]
    left = []
    for step in steps:
        try:
            step()
        except Exception as error:
            left.append(f"{type(error).__name__}: {error}")
    return left


def supervise(action: str, role: str, command: list[str], interactive: bool, takes_input: bool, sandboxed: bool = True) -> bytes:
    """Run one command to its end or its time limit, which covers everything from here on. Refuses on any other end than success."""
    uid, work, deadline = ROLES[role], DATA / "work" / role, time.monotonic() + LIMITS[action]
    if shutil.disk_usage(DATA).free < MIN_FREE:
        raise Refused("too little free disk space")
    if action == "tester" and os.getloadavg()[0] > MAX_LOAD:
        raise Refused("this Mac is too busy")
    with open(CONTROL / f"{role}.lock", "w", encoding="utf-8") as lock, open(CONTROL / "maintenance.lock", "a", encoding="utf-8") as maintenance:
        try:
            fcntl.flock(maintenance, fcntl.LOCK_SH | fcntl.LOCK_NB)  # every running launcher shares it; remove needs it alone
        except BlockingIOError as error:
            raise Refused("the installation is being removed") from error
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Refused(f"{role} is already running") from error
        require_installed()  # only now, with both locks, nobody can take the installation away any more
        require_account(role)
        if action not in {"probe", "linger"}:
            require_proof()
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as target, open(CONTROL / f"{action}.log", "wb") as log:
            child = proxy = None
            try:
                end_all(uid)
                wipe(work)
                for folder in (work, work / "tmp"):
                    folder.mkdir(mode=0o700)
                    os.chown(folder, uid, uid)
                guard_network()
                env = environment(role, work)
                if action in {"publisher", "resolve", "reviewer"}:
                    token = SECRETS / f"{role}.token"
                    if not token.exists():
                        raise Refused(f"no GitHub access is stored for {role}")
                    env["GH_TOKEN"] = token.read_text(encoding="utf-8").strip()
                if role in SANDBOXED and sandboxed:
                    profile = (BASE / f"etc/{role}.sb").read_text(encoding="utf-8")
                    if role == "tester":  # its own helper servers are allowed, whatever listens already is not
                        profile += "".join(f'(deny network-outbound (remote ip "localhost:{port}"))\n' for port in foreign_listeners())
                    command = ["/usr/bin/sandbox-exec", "-D", f"WORK={work}", "-p", profile, *command]
                if takes_input:
                    copy_input(source, deadline)
                if role in HOSTS:
                    proxy = start_proxy(role, deadline)
                require_time(deadline)
                child = subprocess.Popen(command, user=uid, group=uid, extra_groups=[uid], cwd=work, env=env, start_new_session=True,
                                         preexec_fn=limits, stdin=source if takes_input else subprocess.DEVNULL,
                                         stdout=None if interactive else target, stderr=None if interactive else log)
                looked = time.monotonic()
                while True:
                    try:
                        child.wait(timeout=max(0.1, min(1.0, deadline - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        require_time(deadline)
                    if time.monotonic() > looked + 5:
                        if shutil.disk_usage(DATA).free < MIN_FREE:
                            raise Refused("disk space ran low")
                        if not network_holds():
                            raise Refused("the network rules were changed or switched off")
                        looked = time.monotonic()
            finally:
                left = clean_up(uid, work, child, proxy)
                if left:
                    raise Refused(f"not cleaned up: {'; '.join(left)}")
            require_time(deadline)
            if child.returncode:
                raise Refused(f"{action} ended with an error")
            target.seek(0)
            data = target.read(MAX_OUTPUT + 1)
            if len(data) > MAX_OUTPUT:
                raise Refused("too much output")
            require_time(deadline)
            return data


def copy_input(target: IO[bytes], deadline: float) -> None:
    source, size = sys.stdin.fileno(), 0
    while True:
        require_time(deadline)
        if not select.select([source], [], [], 1)[0]:
            continue
        part = os.read(source, 1 << 20)
        if not part:
            break
        size += len(part)
        if size > MAX_INPUT:
            raise Refused("too much input")
        target.write(part)
    target.seek(0)


def measure() -> dict[str, str]:
    """Until package 5c there is no measurement, and "pending" releases nothing."""
    with tempfile.TemporaryFile() as source:
        copy_input(source, time.monotonic() + 60)
        raw = source.read(10_001)
    asked = json.loads(raw) if len(raw) <= 10_000 else None
    if not isinstance(asked, dict) or not isinstance(asked.get("run"), str) or not re.fullmatch(r"[0-9a-f]{16}", asked["run"]):
        raise Refused("nothing to measure")
    return {"run": asked["run"], "result": "pending"}


def main(argv: list[str]) -> int:
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, lambda received, frame: STOPPED.append(received))
    try:
        if os.geteuid() != 0 or not argv:
            raise Refused("needs a command and administrator rights")
        action, arguments = argv[0], argv[1:]
        if int(os.environ.get("SUDO_UID", "0")) in ROLES.values() and action not in FROM_PUBLISHER:
            raise Refused("unknown command")
        if action == "measure" and not arguments:
            print(json.dumps(measure()))
            return 0
        role, command = command_of(action, arguments)
        data = supervise(action, role, command, interactive=action in {"publisher", "resolve", "login"},
                         takes_input=action in {"builder", "tester", "reviewer"} or action == "resolve" and arguments[0] == "replace",
                         sandboxed="bare" not in arguments)  # the check also tries users and network rules without the sandbox
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        return 0
    except (Refused, OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"refused: {type(error).__name__}: {error}"[:600], file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
