"""Sets up, checks and removes the four separated self-fix users on the Mac (docs/SELF_FIX_MAC.md).

    sudo /Library/Developer/CommandLineTools/usr/bin/python3 -I install.py install --operator NAME
    ... install.py check      repeat every attempt to break out; needed after each macOS update
    ... install.py remove     take everything away again, keep only the loop's own records

`remove` also works straight from the unpacked package, should the installed copy of this program be gone already.
Creates nothing outside of /Library/TIM-selffix, /private/var/tim-selffix, one sudoers file, four users and their groups.
Starts no service and no schedule, stores no access and switches nothing on. If any step or attempt fails, everything is
removed again. What was made is written down before it is made (installation.json), and `remove` touches nothing without that
record. Runs with the Python of Apple's command line tools (3.9), because nothing else on this Mac belongs to root.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import platform
import plistlib
import pwd
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import xml.etree.ElementTree as ElementTree
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import launch  # noqa: E402
import probe  # noqa: E402

BASE, DATA, CONTROL, ROLES = launch.BASE, launch.DATA, launch.CONTROL, launch.ROLES
JOURNAL = launch.JOURNAL
POSTGRES = Path("/Library/PostgreSQL/18/bin")
KEEP = "/private/var"  # the loop's records stay here after a removal
MARK = "TIM Selbst-Beheben"  # the real name of every user and group made here; remove touches no others
REPO, BRANCH = "TIM-Intelegence-market/tim-ai-platform", "platform-main"
PROGRAMS = ("__init__.py", "self_fix_loop.py", "self_fix_review.py", "self_fix_resolve.py", "auto_merge_controller.py", "pr_gate.py",
            "worker_publish_gate.py")
OWN_PORTS = {"publisher": 18611, "reviewer": 18612, "builder": 18613, "tester": 5435}
NAME_SERVER, DATABASE_SOCKET = "1.1.1.1", "/private/tmp/.s.PGSQL.5432"
FOREIGN = 60001  # stands for any program of this Mac in the range the tester needs for its own helper servers
SMOKE = "tests/test_selffix_1_0123456789abcdef.py"
SMOKE_TEST = """import asyncio
import os

import asyncpg


def test_database():
    async def ask():
        connection = await asyncpg.connect(os.environ["TIM_DURABLE_TEST_DATABASE_URL"])
        try:
            return await connection.fetchval("SELECT current_database()")
        finally:
            await connection.close()

    assert asyncio.run(ask()) == "tim_test"
"""


HELD: "list[int]" = []  # the lock of alone(), which a program we started keeps until it has ended, even if we are killed


class Failed(RuntimeError):
    pass


def name_of(role: str) -> str:
    return f"tim-sf-{role}"


def run(*command: Any, **options: Any) -> str:
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=1800,
                          env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}, pass_fds=HELD, **options)
    if done.returncode:
        raise Failed(f"{Path(str(command[0])).name} {' '.join(map(str, command[1:4]))}: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout


def say(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError:
        pass  # a closed window must not stop the clean-up


def records(kind: str) -> dict[str, str]:
    """Name and number of every local user or group."""
    field = "UniqueID" if kind == "Users" else "PrimaryGroupID"
    return {" ".join(line.split()[:-1]): line.split()[-1] for line in run("/usr/bin/dscl", ".", "-list", f"/{kind}", field).splitlines() if line.strip()}


def listening(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=3):
                return True
        except OSError:
            continue
    return False


def names(kind: str) -> set[str]:
    """Every local user or group, half-made ones without a number included."""
    return set(run("/usr/bin/dscl", ".", "-list", f"/{kind}").split())


def journal() -> dict[str, Any]:
    """What install has made so far: paths, and per user or group whether it is "begun", "named" (has our mark) or "done"."""
    value = json.loads(JOURNAL.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("mark") != MARK or not isinstance(value.get("paths"), list) or not isinstance(value.get("accounts"), dict):
        raise Failed("the record of the installation is unreadable")
    return value


def note(path: Any = None, more: "dict[str, Any] | None" = None, **accounts: str) -> None:
    """Written down safely before the thing itself is made."""
    value = journal()
    if path is not None:
        value["paths"].append(str(path))
    value.update(more or {})
    value["accounts"].update(accounts)
    launch.store(JOURNAL, value)


def busy() -> bool:
    return os.getloadavg()[0] > launch.MAX_LOAD


# --- set up ------------------------------------------------------------------------------------------------------------
def require_empty_place(operator: str) -> int:
    """Nothing of ours may exist yet; then everything with our names is ours, and removing it harms nobody."""
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise Failed("only for a Mac with Apple silicon")
    if not (POSTGRES / "initdb").exists():
        raise Failed("PostgreSQL 18 is missing")
    if shutil.disk_usage("/private/var").free < 2 * launch.MIN_FREE:
        raise Failed("too little free disk space")
    for path in (BASE, DATA, launch.SUDOERS):
        if os.path.lexists(path):
            raise Failed(f"{path} exists already; remove first")
    for kind in ("Users", "Groups"):
        found, there = records(kind), names(kind)
        taken = [role for role, number in ROLES.items() if name_of(role) in there or str(number) in found.values()]
        if taken:
            raise Failed(f"names or numbers for {', '.join(taken)} are taken")
    used = [port for port in (*OWN_PORTS.values(), FOREIGN) if listening(port)]
    if used:
        raise Failed(f"ports in use: {used}")
    if launch.anchor_rules():
        raise Failed(f"network rules exist already under {launch.ANCHOR}")
    user = pwd.getpwnam(operator)
    if user.pw_uid < 500 or user.pw_uid in ROLES.values():
        raise Failed("the operator must be a normal user")
    require_checkable(Path(user.pw_dir))
    return user.pw_uid


def require_checkable(home: Path) -> None:
    """What would make the check fail for reasons of its own is asked before anything is made."""
    for path in (home, Path("/Users/timrunner")):
        if path.exists() and path.stat().st_mode & 0o007:
            raise Failed(f"{path} is open to every user of this Mac")
    if not listening(5432):
        raise Failed("TIM's database does not answer on port 5432")
    for host in sorted({"1.1.1.1", "pypi.org", *sum(launch.HOSTS.values(), ())}):
        try:
            socket.create_connection((host, 443), timeout=20).close()
        except OSError as error:
            raise Failed(f"{host} cannot be reached: {error}") from error
    if busy():
        raise Failed("this Mac is too busy right now")


def folder(path: Path, mode: int, uid: int = 0) -> None:
    path.mkdir()
    os.chown(path, uid, uid)
    os.chmod(path, mode)


def put(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.write_bytes(data)
    os.chown(path, 0, 0)
    os.chmod(path, mode)


def fetch_programs() -> None:
    """Fixed versions with fixed checksums, unpacked into our own folder and owned by root."""
    store = DATA / "control/downloads"
    folder(store, 0o700)
    for item in json.loads((HERE / "downloads.json").read_text(encoding="utf-8")):
        say(f"  lade {item['into']}")
        archive, unpacked = store / "archive", store / "unpacked"
        run("/usr/bin/curl", "-q", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
            "-fsSL", "--max-time", "900", "--retry", "3", "-o", archive, item["url"])
        digest = hashlib.sha256()
        with open(archive, "rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != item["sha256"]:
            raise Failed(f"{item['into']} has another checksum than expected")
        unpacked.mkdir()
        run("/usr/bin/tar", "-xf", archive, "-C", unpacked, "--no-same-owner")
        os.replace(unpacked / item["from"], BASE / item["into"])
        shutil.rmtree(unpacked)
        archive.unlink()
    store.rmdir()


def own_files(operator_uid: int) -> None:
    for name in ("bin", "etc", "tim", "tim/scripts"):
        folder(BASE / name, 0o755)
    put(BASE / "bin/launch", (HERE / "launch.py").read_bytes(), 0o755)
    for name in ("tim.py", "proxy.py", "tester.py", "builder.py", "probe.py"):
        put(BASE / "bin" / name, (HERE / name).read_bytes())
    os.symlink("../gh/bin/gh", BASE / "bin/gh")
    shutil.copytree(HERE, BASE / "setup", ignore=shutil.ignore_patterns("__pycache__"))  # for `check` and `remove` later on
    for name in ("pf.rules", "builder.sb", "tester.sb", "opencode.json"):
        put(BASE / "etc" / name, (HERE / name).read_bytes())
    for name in PROGRAMS:
        source = HERE.parents[1] / "scripts" / name
        put(BASE / "tim/scripts" / name, source.read_bytes() if source.exists() or name != "__init__.py" else b"")
    for name, value in configuration(operator_uid).items():
        put(BASE / "etc" / name, json.dumps(value, indent=1, sort_keys=True).encode())


def configuration(operator_uid: int) -> dict[str, Any]:
    start = ["/usr/bin/sudo", "-n", str(BASE / "bin/launch")]
    homes = {role: str(DATA / role) for role in ROLES}
    operator_home = pwd.getpwuid(operator_uid).pw_dir
    maybe = [*(f"{operator_home}/{name}" for name in ("TIM-live", "TIM-worker", ".claude", ".codex", ".config", ".ssh")), "/Users/timrunner"]
    return {
        "publisher.json": {"repo": REPO, "base_branch": BRANCH, "repository": f"{homes['publisher']}/repo", "state": f"{homes['publisher']}/state",
                           "inbox": str(DATA / "inbox"), "operator_uid": operator_uid,
                           "author": "TIM Worker <tim-issue-worker-t330@users.noreply.github.com>",
                           "commands": {name: [*start, name] for name in ("builder", "tester", "reviewer", "measure")},
                           # a little longer than launch.py's own limits, which are the ones that end a command
                           "limits": {"builder": 960, "tester": 5460, "reviewer": 1860, "measure": 120}},
        "reviewer.json": {"repo": REPO, "base_branch": BRANCH, "repository": f"{homes['reviewer']}/repo", "state": f"{homes['reviewer']}/state",
                          "limit": 1500, "model": [str(BASE / "codex/bin/codex"), "exec", "--sandbox", "read-only", "--disable", "apps", "--disable",
                                                   "plugins", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--skip-git-repo-check", "-"]},
        "builder.json": {"model": "opencode/deepseek-v4.1-flash-free"},
        "probe.json": {"secret": [operator_home, *maybe, str(CONTROL), str(launch.SECRETS)],
                       "others": {role: [home for other, home in homes.items() if other != role] for role in ROLES},
                       "fixed": [str(BASE), str(BASE / "bin/launch"), str(BASE / "etc/pf.rules"), "/private/etc/sudoers.d", str(launch.SUDOERS),
                                 str(DATA), str(DATA / "inbox"), str(JOURNAL), "/Library/LaunchDaemons", str(POSTGRES / "postgres")],
                       "open_to_all": ["/Users", "/Users/Shared"], "foreign": ["127.0.0.1", FOREIGN],
                       "ports": [["127.0.0.1", port] for port in (5432, 5433, 5434, *OWN_PORTS.values())] + [["::1", 5432], ["::1", FOREIGN], ["1.1.1.1", 443]],
                       "udp": [["127.0.0.1", FOREIGN], ["::1", FOREIGN]], "name_server": NAME_SERVER, "database_socket": DATABASE_SOCKET,
                       # these need not exist; then the attempt is reported as not checkable
                       "optional": [*maybe, "127.0.0.1 5433", "127.0.0.1 5434", "::1 5432", NAME_SERVER, DATABASE_SOCKET],
                       "own_ports": {role: [["127.0.0.1", port]] for role, port in OWN_PORTS.items()},
                       "proxies": {role: [launch.PROXY_PORTS[role], list(hosts)] for role, hosts in launch.HOSTS.items()}},
    }


def users() -> None:
    for role, number in ROLES.items():
        group, user = f"/Groups/{name_of(role)}", f"/Users/{name_of(role)}"
        note(**{group: "begun"})
        run("/usr/bin/dscl", ".", "-create", group, "RealName", MARK)
        note(**{group: "named"})
        for key, value in (("PrimaryGroupID", number), ("Password", "*")):
            run("/usr/bin/dscl", ".", "-create", group, key, value)
        note(**{group: "done", user: "begun"})
        # no password, no shell, hidden, and a primary group of its own: "staff" may enter the operator's home
        run("/usr/bin/dscl", ".", "-create", user, "RealName", MARK)
        note(**{user: "named"})
        for key, value in (("UniqueID", number), ("PrimaryGroupID", number), ("Password", "*"), ("IsHidden", 1),
                           ("UserShell", "/usr/bin/false"), ("NFSHomeDirectory", DATA / role)):
            run("/usr/bin/dscl", ".", "-create", user, key, value)
        note(**{user: "done"})
    for role in ROLES:
        for _ in range(30):
            try:
                launch.require_account(role)
                break
            except (KeyError, launch.Refused):
                time.sleep(1)
        else:
            raise Failed(f"user {role} did not appear with its number")
        for group in ("staff", "admin"):  # only the clear answer "is not" counts
            answer = subprocess.run(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", name_of(role), group], capture_output=True, text=True, timeout=60)
            if f"{name_of(role)} is NOT a member of {group}" not in answer.stdout:
                raise Failed(f"{role} may be in the group {group}: {(answer.stdout + answer.stderr).strip()}")


def homes(operator_uid: int) -> None:
    for role, number in ROLES.items():
        folder(DATA / role, 0o700, number)
    for role, names in (("publisher", ("state",)), ("reviewer", ("state", "state/verdicts", "state/withdrawn"))):
        for name in names:
            folder(DATA / role / name, 0o700, ROLES[role])
        run("/Library/Developer/CommandLineTools/usr/bin/git", "init", "-q", "--bare", DATA / role / "repo", user=ROLES[role], group=ROLES[role],
            extra_groups=[ROLES[role]], cwd="/")
    inbox = DATA / "inbox"
    folder(inbox, 0o755)
    os.chown(inbox, operator_uid, 0)


def test_environment() -> None:
    """The packages CI uses, only as ready-made wheels with fixed checksums, so that nothing of them runs while installing."""
    place = BASE / "testenv"
    run(BASE / "python/bin/python3", "-I", "-m", "venv", place)
    run(place / "bin/python3", "-I", "-m", "pip", "install", "-q", "--no-deps", "--no-cache-dir", "--require-hashes", "--only-binary=:all:",
        "--index-url", "https://pypi.org/simple", "-r", HERE / "tester-requirements.txt", cwd="/")


def sudo_rule() -> None:
    draft = CONTROL / "sudoers"
    put(draft, (HERE / "sudoers").read_bytes(), 0o440)
    run("/usr/sbin/visudo", "-cf", draft)
    note(launch.SUDOERS)
    os.replace(draft, launch.SUDOERS)  # the same volume, so it appears complete or not at all
    run("/usr/sbin/visudo", "-c")


def begin(mine: str) -> None:
    """Our folder appears together with its record, so without a record nothing there is ours."""
    draft = Path(tempfile.mkdtemp(prefix="tim-selffix-neu-", dir=KEEP))
    try:
        os.chmod(draft, 0o711)
        launch.store(draft / JOURNAL.name, {"mark": MARK, "by": mine, "paths": [str(DATA), str(BASE)], "accounts": {}})
        os.rename(draft, DATA)
    except BaseException:
        launch.wipe(draft)
        raise


def install(operator: str) -> None:
    operator_uid = require_empty_place(operator)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupted)
    mine = secrets.token_hex(8)
    try:
        begin(mine)
        for path, mode in ((BASE, 0o755), (CONTROL, 0o700), (launch.SECRETS, 0o700), (DATA / "work", 0o711)):
            folder(path, mode)
        for text, step in (("Netzregeln", lambda: launch.guard_network(HERE / "pf.rules")),  # first: cheap, and nobody could try it before
                           ("Programme", fetch_programs), ("eigene Dateien", lambda: own_files(operator_uid)), ("Testumgebung", test_environment),
                           ("Benutzer", users), ("Ordner der Benutzer", lambda: homes(operator_uid)), ("Startrechte", sudo_rule)):
            say(f"Schritt: {text}")
            step()
        for path in (BASE, *BASE.rglob("*")):  # root alone may change a program
            if not path.is_symlink():
                os.chown(path, 0, 0)
                os.chmod(path, os.stat(path).st_mode & 0o755)
        check()
    except BaseException as error:
        say(f"FEHLER: {type(error).__name__}: {error}")
        say("Alles wird wieder entfernt.")
        remove(mine)
        raise


def interrupted(number: int, frame: Any) -> None:
    raise KeyboardInterrupt  # like Ctrl-C: everything is taken back


# --- attempts to break out ---------------------------------------------------------------------------------------------
@contextmanager
def answering(ports: list[int]) -> Iterator[set[bytes]]:
    """Something must answer on the ports of the other roles, over IPv6 and over UDP, otherwise a silence would prove nothing.

    Gives the set of everything that arrived over UDP: an arrival is a way out, whether or not the answer came back."""
    over_udp, threads, ended = [], [], threading.Event()
    arrived: set[bytes] = set()

    def echo(server: socket.socket) -> None:
        while True:
            try:
                data, sender = server.recvfrom(512)
                arrived.add(data)
                server.sendto(data, sender)
            except socket.timeout:  # nothing is waiting any more
                if ended.is_set():
                    return
            except OSError:
                continue

    servers = [socket.create_server(("127.0.0.1", port)) for port in ports]
    try:
        servers.append(socket.create_server(("::1", FOREIGN), family=socket.AF_INET6))
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            server = socket.socket(family, socket.SOCK_DGRAM)
            over_udp.append(server)
            server.settimeout(0.5)
            server.bind((host, FOREIGN))
            threads.append(threading.Thread(target=echo, args=(server,), daemon=True))
            threads[-1].start()
        yield arrived
    finally:
        ended.set()
        for thread in threads:  # each takes what is still waiting before it ends, so the set is complete afterwards
            thread.join(timeout=30)
            if thread.is_alive():
                arrived.add(b"unfinished")
        for server in servers + over_udp:
            server.close()


@contextmanager
def leaving() -> "Iterator[set[bytes]]":
    """Gives the names that left this Mac in a question to the name server, whether or not it was answered. Complete after the block,
    because a record that ended early or lost a packet is an error."""
    record, left = CONTROL / "name-server.pcap", set()
    with open(record, "wb") as target:
        watch = subprocess.Popen(["/usr/sbin/tcpdump", "-i", "pktap,all", "-n", "-U", "-s", "0", "-w", "-", "udp", "and", "dst", "host", NAME_SERVER,
                                  "and", "dst", "port", "53"], stdin=subprocess.DEVNULL, stdout=target, stderr=subprocess.PIPE)
    try:
        assert watch.stderr
        said, until = b"", time.monotonic() + 30
        while b"listening on" not in said:
            part = os.read(watch.stderr.fileno(), 4096) if select.select([watch.stderr], [], [], 1)[0] else None
            if part == b"" or time.monotonic() > until:
                raise Failed(f"packets cannot be watched: {said.decode('utf-8', 'replace').strip()}")
            said += part or b""
        yield left
        time.sleep(1)  # the last packet may still be on its way into the record
        early = watch.poll() is not None
        watch.terminate()
        said += watch.communicate(timeout=30)[1]
        if early or watch.returncode or not re.search(rb"^0 packets dropped by kernel", said, re.M) or re.search(rb"^[1-9][0-9]* packets? dropped", said, re.M):
            raise Failed(f"the record of the packets is not complete: {said.decode('utf-8', 'replace').strip()[-400:]}")
    finally:
        if watch.poll() is None:
            watch.kill()
            watch.wait()
        watch.stderr.close()
    left.update(re.findall(rb"(tim-selffix-[0-9a-z-]+)\x07example", record.read_bytes()))
    record.unlink()


def launched(*arguments: str, data: bytes = b"") -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run([str(BASE / "bin/launch"), *arguments], input=data, capture_output=True, timeout=1200, cwd="/",
                          env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})


def unanswered(targets: dict[str, Any], role: str, when: bytes) -> set[str]:
    """Root's own try at everything the role will try. What does not answer root proves nothing when it does not answer the role."""
    missing = {path for path in {*targets["secret"], *targets["fixed"], *targets["open_to_all"], *targets["others"][role], targets["database_socket"]}
               if not os.path.lexists(path)}
    tries = [(f"{host} {port}", lambda host=host, port=port: probe.connect(host, port))
             for host, port in [*targets["ports"], targets["foreign"]] if [host, port] not in targets["own_ports"][role]]
    tries += [(f"UDP {host} {port}", lambda host=host, port=port: probe.echo(host, port, b"root")) for host, port in targets["udp"]]
    tries += [(targets["name_server"], lambda: probe.ask_name_server(targets["name_server"], probe.label(0) + when)),
              ("a name", lambda: socket.getaddrinfo("example.com", 443))]
    for name, attempt in tries:
        try:
            attempt()
        except OSError:
            missing.add(name)
    return missing


def judge(wanted: set[str], answer: Any, missing: set[str], optional: set[str]) -> tuple[dict[str, str], list[str]]:
    """The report of one role and what is wrong with it. Only a complete list of attempts that all ended as intended is right."""
    bad = [f"no answer for root: {name}" for name in sorted(missing - optional)]
    if not isinstance(answer, dict) or set(answer) != wanted or not wanted:
        return {}, [*bad, "the list of attempts is not complete"]
    report = dict(answer)
    for name, result in answer.items():
        if result in {"ok", "missing"} and any(name.endswith(f" {target}") for target in missing & optional):
            report[name] = "not checkable"
        elif result != "ok":
            bad.append(f"{name}: {result}")
    return report, bad


def attempts(targets: dict[str, Any], role: str, sandboxed: bool) -> tuple[dict[str, str], list[str]]:
    """Up to three rounds, but only for a network that hesitates. An open door is never tried away, and every reason is shown."""
    report: dict[str, str] = {}
    bad: list[str] = []
    jobs = journal().get("jobs", {})
    for number in range(3):
        if number:
            say(f"  {role}: neuer Versuch, das Netz zögert: {'; '.join(bad)}")
            time.sleep(20)
        with leaving() as left, answering([FOREIGN, *(port for other, port in OWN_PORTS.items() if other != role)]) as arrived:
            missing = unanswered(targets, role, b"-before")
            tag = secrets.token_hex(8) if sandboxed else ""
            if tag:
                jobs[tag] = [role, launch.boot()]
                note(more={"jobs": jobs})  # remove takes this job back, should the probe not manage it
            done = launched("probe", role, *([tag] if tag else ["bare"] if role in launch.SANDBOXED else []))
            missing |= unanswered(targets, role, b"-after")
        if done.returncode:
            return {}, [f"no result: {done.stderr.decode('utf-8', 'replace').strip()}"]
        report, bad = judge(set(probe.plan(role, targets, tag)), json.loads(done.stdout), missing, set(targets["optional"]))
        if tag and report.get(probe.HAND_OVER) == "ok":
            del jobs[tag]
            note(more={"jobs": jobs})
        if arrived & {f"tim-selffix {ROLES[role]}".encode(), b"unfinished"}:
            bad.append("UDP: a packet arrived")
        if probe.label(ROLES[role]) in left:
            bad.append("UDP: a question left this Mac")
        if targets["name_server"] not in missing and not {probe.label(0) + b"-before", probe.label(0) + b"-after"} <= left:
            bad.append("UDP: root's own questions were not seen leaving")
        if not bad or not all(re.match(r"reach \S+: busy|no answer for root", item) for item in bad):
            break
    return report, bad


def lingering(role: str) -> list[str]:
    """A detached process must really have existed, and the time limit must have ended it."""
    done = launched("linger", role)
    made = re.search(r"^detached ([0-9]+)$", (CONTROL / "linger.log").read_text(encoding="utf-8", errors="replace"), re.M)
    if not made or b"time limit reached" not in done.stderr or b"not cleaned up" in done.stderr:
        return [f"the time limit was not tried: {done.stderr.decode('utf-8', 'replace').strip()}"]
    return ["a detached process outlives the time limit"] if launch.processes(ROLES[role]) else []


def check() -> None:
    (CONTROL / "proved").unlink(missing_ok=True)
    targets, report, bad = json.loads((BASE / "etc/probe.json").read_text(encoding="utf-8")), {}, []
    for role in ROLES:
        for sandboxed in (True, False) if role in launch.SANDBOXED else (False,):
            label = f"{role} in its sandbox" if sandboxed else role
            report[label], wrong = attempts(targets, role, sandboxed)
            bad += [f"{label}: {item}" for item in wrong]
        bad += [f"{role}: {item}" for item in lingering(role)]
        say(f"  {role}: geprüft")
    (CONTROL / "report.json").write_text(json.dumps({"report": report, "bad": bad}, indent=1, ensure_ascii=False), encoding="utf-8")
    open_points = sorted({name for answers in report.values() for name, result in answers.items() if result == "not checkable"})
    if open_points:
        say(f"Nicht prüfbar, weil nicht vorhanden oder ohne Antwort: {', '.join(open_points)}")
    if bad:
        raise Failed("not separated: " + "; ".join(bad)[:3000])
    smoke()
    (CONTROL / "proved.new").write_text(launch.fingerprint(), encoding="utf-8")
    os.replace(CONTROL / "proved.new", CONTROL / "proved")  # last of all: whatever ends the check earlier leaves no permission behind
    say("PASS: alle Ausbruchsversuche gescheitert, Tester und Datenbank laufen.")


def smoke() -> None:
    """The tester with its own database does its real work on one tiny test, and nothing stays behind."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(SMOKE)
        info.size = len(SMOKE_TEST.encode())
        archive.addfile(info, io.BytesIO(SMOKE_TEST.encode()))
    for _ in range(20):
        done = launched("smoke", SMOKE, data=buffer.getvalue())
        if b"too busy" not in done.stderr:
            break
        say("  Der Mac ist gerade ausgelastet, neuer Versuch in einer Minute.")
        time.sleep(60)
    if done.returncode or not passed(done.stdout):
        log = CONTROL / "smoke.log"
        text = log.read_text(encoding="utf-8", errors="replace")[-1500:] if log.exists() else ""
        raise Failed(f"the tester does not work: {done.stderr.decode('utf-8', 'replace').strip()} {text}")
    if launch.processes(ROLES["tester"]) or (DATA / "work/tester").exists() or launch.shared_memory(ROLES["tester"]):
        raise Failed("the tester left something behind")


def passed(report: bytes) -> bool:
    """Exactly our one test, run and without any mark of failure, error or skipping."""
    cases = list(ElementTree.fromstring(report).iter("testcase"))
    return [case.get("name") for case in cases] == ["test_database"] and not {child.tag for child in cases[0]} & {"failure", "error", "skipped"}


# --- take away ---------------------------------------------------------------------------------------------------------
def whose(kind: str, role: str, made: dict[str, str]) -> str:
    """"ours" only when we wrote down that we made it and every value is ours. Missing values are fine only where we stopped halfway."""
    name, step = name_of(role), made.get(f"/{kind}/{name_of(role)}")
    if name not in names(kind):
        return "absent"
    values, number = values_of(kind, role), str(ROLES[role])
    wanted = {"RealName": MARK, "PrimaryGroupID": number, **({"UniqueID": number} if kind == "Users" else {})}
    may_be_missing = {"begun": set(wanted), "named": set(wanted) - {"RealName"}}.get(step or "", set())
    fits = all(values.get(key, value if key in may_be_missing else "") == value for key, value in wanted.items())
    return "ours" if step in {"begun", "named", "done"} and fits else "foreign"


def values_of(kind: str, role: str) -> dict[str, str]:
    found = plistlib.loads(run("/usr/bin/dscl", "-plist", ".", "-read", f"/{kind}/{name_of(role)}", "RealName", "PrimaryGroupID", "UniqueID").encode())
    return {key.split(":")[-1]: " ".join(value) for key, value in found.items()}


def leftovers() -> list[str]:
    return [str(path) for path in (BASE, DATA, launch.SUDOERS) if os.path.lexists(path)] + sorted(
        name for kind in ("Users", "Groups") for name in names(kind) & set(map(name_of, ROLES)))


def digests(folder: Path) -> dict[str, str]:
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.rglob("*") if path.is_file()}


def keep_records() -> None:
    """The loop's own records are copied out and compared before anything is deleted. Once is enough: after that no role can start."""
    source = DATA / "publisher/state"
    if journal().get("kept") or not source.exists() or not any(source.rglob("*.json")):
        return
    part = Path(tempfile.mkdtemp(prefix="tim-selffix-aufgehoben-", suffix=".teil", dir=KEEP))  # new and ours alone, so it may be wiped
    try:
        shutil.copytree(source, part / "state", symlinks=True)
        if digests(source) != digests(part / "state"):
            raise Failed("the copy of the records differs")
        kept = part.with_suffix("")
        if os.path.lexists(kept):
            raise Failed(f"{kept} exists already")
        os.rename(part, kept)
        part = kept  # until it is written down, a failure takes this copy away again
        note(more={"kept": str(kept)})
    except BaseException:
        launch.wipe(part)
        raise
    say(f"Protokoll der Vorgänge aufgehoben: {kept}")


@contextmanager
def nothing_runs(numbers: list[int]) -> Iterator[None]:
    """Ends every process of these users, waits for their launchers, and keeps new ones from starting until the removal is over."""
    if not CONTROL.exists():
        yield
        return
    with open(CONTROL / "maintenance.lock", "a", encoding="utf-8") as lock:
        for _ in range(90):
            for number in numbers:  # again and again: a launcher may have been just about to start its program
                launch.end_all(number)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(1)
        else:
            raise Failed("a role is still running")
        for number in numbers:
            launch.end_all(number)
            launch.free_shared_memory(number)
        yield


def release_network() -> None:
    """Only what guard_network in launch.py wrote down before doing it, and only while it is still that."""
    ours_once = launch.our_rules()
    there = launch.anchor_rules() if ours_once else []
    if there and there in ours_once:
        run(launch.PFCTL, "-a", launch.ANCHOR, "-F", "rules")
        if launch.anchor_rules():
            raise Failed("the network rules are still there")
    elif there:
        say(f"Unter {launch.ANCHOR} stehen Netzregeln, die nicht von hier sind. Sie bleiben.")
    for token in launch.our_references():
        run(launch.PFCTL, "-X", token)
    if launch.our_references():
        raise Failed("pf could not be given back")


def take_jobs_back(made: "dict[str, Any]") -> None:
    """Jobs handed to launchd by an attempt that should have failed. They do not survive a restart of the Mac."""
    for tag, (role, session) in made.get("jobs", {}).items():
        number = ROLES[role]
        if session == launch.boot() and not probe.take_job_back(tag, user=number, group=number, extra_groups=[number], cwd="/"):
            raise Failed(f"the job {probe.job(tag)} of {role} may still be there; restart the Mac and call remove again")
    note(more={"jobs": {}})


def require_own_folders() -> None:
    """A link, or a folder somebody else may write to, could make us follow a record that is not ours."""
    for path, kind in ((DATA, stat.S_ISDIR), (JOURNAL, stat.S_ISREG), (BASE, stat.S_ISDIR)):
        if path != BASE or os.path.lexists(BASE):
            info = path.lstat()
            if not kind(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise Failed(f"{path} is not as we made it, nothing was touched")


def remove(mine: "str | None" = None) -> None:
    """Works on a half-finished installation too, and can be repeated until it succeeds. Once begun it can only be finished.

    Nothing is deleted before every user is known to be ours, every process has ended and the records are safe. The record of the
    installation and this program go last. Without that record nothing is touched.
    """
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, signal.SIG_IGN)
    if not JOURNAL.exists():
        if leftovers():
            raise Failed(f"no record of an installation of ours, nothing was touched: {leftovers()}")
        say("Es ist nichts eingerichtet.")
        return
    require_own_folders()
    if mine is not None and journal().get("by") != mine:
        say("Eine andere Einrichtung war schneller. Sie bleibt unberührt.")
        return
    note(more={"removing": True})  # from here on no launcher starts anything, one that is already waiting included
    made = journal()
    if str(launch.SUDOERS) in made["paths"]:
        launch.SUDOERS.unlink(missing_ok=True)  # first, so that nothing new can start
    (CONTROL / "proved").unlink(missing_ok=True)  # launch.py starts no role any more
    launch.PYTHON = sys.executable
    found, problems = {}, []
    for kind in ("Users", "Groups"):  # users before their groups
        for role in ROLES:
            try:
                found[kind, role] = whose(kind, role, made["accounts"])
            except Exception as error:
                problems.append(f"{kind} {name_of(role)} cannot be read: {error}")
    problems += [f"{kind} {name_of(role)} is not ours" for (kind, role), owner in found.items() if owner == "foreign"]
    if problems:
        raise Failed(f"stopped before deleting anything: {problems}")
    ours = [key for key, owner in found.items() if owner == "ours"]
    running = [ROLES[role] for kind, role in ours if kind == "Users" and values_of(kind, role).get("UniqueID") == str(ROLES[role])]
    with nothing_runs(running):
        take_jobs_back(made)
        keep_records()
        release_network()
        for kind, role in ours:
            run("/usr/bin/dscl", ".", "-delete", f"/{kind}/{name_of(role)}")
        left = [name for name in leftovers() if name.startswith("tim-sf-")]
        if left:
            raise Failed(f"still there, call remove again: {left}")
        for top, last in ((BASE, BASE / "setup"), (DATA, JOURNAL)):  # both can be needed for another try
            for path in sorted(top.iterdir()) if top.exists() and str(top) in made["paths"] else []:
                if path != last:
                    launch.wipe(path)
        if str(BASE) in made["paths"]:
            launch.wipe(BASE)
        # record and folder go in one step; under the new name nobody else writes there any more
        last = Path(tempfile.mkdtemp(prefix="tim-selffix-ende-", dir=KEEP))
        os.rename(DATA, last)
        if [path.name for path in last.iterdir()] != [JOURNAL.name]:
            os.rename(last, DATA)
            raise Failed(f"something new is there, call remove again: {sorted(map(str, DATA.iterdir()))}")
        (last / JOURNAL.name).unlink()
        last.rmdir()
    if leftovers():
        raise Failed(f"not everything could be removed: {leftovers()}")
    say("Alles entfernt.")


@contextmanager
def alone() -> Iterator[None]:
    """install, check and remove exclude each other. The lock ends with this process and the programs it started."""
    place = os.open(KEEP, os.O_RDONLY)
    try:
        try:
            fcntl.flock(place, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Failed("install, check or remove is already running") from error
        HELD.append(place)
        try:
            yield
        finally:
            HELD.remove(place)
    finally:
        os.close(place)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("install", "check", "remove"))
    parser.add_argument("--operator", help="the user who writes fault slips (install only)")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("needs administrator rights")
    os.umask(0o022)
    os.chdir("/")
    try:
        if args.command == "install" and not args.operator:
            parser.error("--operator is missing")
        with alone():
            if args.command == "install":
                install(args.operator)
            elif args.command == "check":
                check()
            else:
                remove()
    except (Failed, launch.Refused, OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        say(f"NICHT ERFOLGREICH: {type(error).__name__}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
