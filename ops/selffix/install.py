"""Sets up, checks and removes the four separated self-fix users on the Mac (docs/SELF_FIX_MAC.md).

    sudo /Library/Developer/CommandLineTools/usr/bin/python3 -I install.py install --operator NAME
    ... install.py check      repeat every attempt to break out; needed after each macOS update
    ... install.py remove     take everything away again, keep only the loop's own records

Creates nothing outside of /Library/TIM-selffix, /private/var/tim-selffix, one sudoers file, four users and their groups.
Starts no service and no schedule, stores no access and switches nothing on. If any step or attempt fails, everything is
removed again. Runs with the Python of Apple's command line tools (3.9), because nothing else on this Mac belongs to root.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import pwd
import shutil
import socket
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import launch  # noqa: E402

BASE, DATA, CONTROL, ROLES = launch.BASE, launch.DATA, launch.CONTROL, launch.ROLES
POSTGRES = Path("/Library/PostgreSQL/18/bin")
MARK = "TIM Selbst-Beheben"  # the real name of every user and group made here; remove touches no others
REPO, BRANCH = "TIM-Intelegence-market/tim-ai-platform", "platform-main"
PROGRAMS = ("__init__.py", "self_fix_loop.py", "self_fix_review.py", "self_fix_resolve.py", "auto_merge_controller.py", "pr_gate.py",
            "worker_publish_gate.py")
OWN_PORTS = {"publisher": 18611, "reviewer": 18612, "builder": 18613, "tester": 5435}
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


class Failed(RuntimeError):
    pass


def name_of(role: str) -> str:
    return f"tim-sf-{role}"


def run(*command: Any, **options: Any) -> str:
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=1800,
                          env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}, **options)
    if done.returncode:
        raise Failed(f"{Path(str(command[0])).name} {' '.join(map(str, command[1:4]))}: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout


def say(text: str) -> None:
    print(text, flush=True)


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
        if path.exists() or path.is_symlink():
            raise Failed(f"{path} exists already; remove first")
    for kind in ("Users", "Groups"):
        found = records(kind)
        taken = [role for role, number in ROLES.items() if name_of(role) in found or str(number) in found.values()]
        if taken:
            raise Failed(f"names or numbers for {', '.join(taken)} are taken")
    busy = [port for port in OWN_PORTS.values() if listening(port)]
    if busy:
        raise Failed(f"ports in use: {busy}")
    number = pwd.getpwnam(operator).pw_uid
    if number < 500 or number in ROLES.values():
        raise Failed("the operator must be a normal user")
    return number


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
        run("/usr/bin/curl", "-q", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2", "-fsSL", "--max-time", "900", "-o", archive, item["url"])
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
    closed = [operator_home, *(f"{operator_home}/{name}" for name in ("TIM-live", "TIM-worker", ".claude", ".codex", ".config", ".ssh")),
              "/Users/timrunner", str(CONTROL), str(launch.SECRETS)]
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
        "probe.json": {"secret": closed, "others": {role: [home for other, home in homes.items() if other != role] for role in ROLES},
                       "fixed": [str(BASE), str(BASE / "bin/launch"), str(BASE / "etc/pf.rules"), "/private/etc/sudoers.d", str(launch.SUDOERS),
                                 str(DATA), str(DATA / "inbox"), "/Library/LaunchDaemons", str(POSTGRES / "postgres")],
                       "open_to_all": ["/Users", "/Users/Shared"], "foreign": ["127.0.0.1", FOREIGN],
                       "ports": [["127.0.0.1", port] for port in (5432, 5433, 5434, *OWN_PORTS.values())] + [["::1", 5432], ["1.1.1.1", 443]],
                       "own_ports": {role: [["127.0.0.1", port]] for role, port in OWN_PORTS.items()},
                       "proxies": {role: [launch.PROXY_PORTS[role], list(hosts)] for role, hosts in launch.HOSTS.items()}},
    }


def users() -> None:
    for role, number in ROLES.items():
        group, user = f"/Groups/{name_of(role)}", f"/Users/{name_of(role)}"
        for key, value in (("PrimaryGroupID", number), ("RealName", MARK), ("Password", "*")):
            run("/usr/bin/dscl", ".", "-create", group, key, value)
        # no password, no shell, hidden, and a primary group of its own: "staff" may enter the operator's home
        for key, value in (("UniqueID", number), ("PrimaryGroupID", number), ("RealName", MARK), ("Password", "*"), ("IsHidden", 1),
                           ("UserShell", "/usr/bin/false"), ("NFSHomeDirectory", DATA / role)):
            run("/usr/bin/dscl", ".", "-create", user, key, value)
    for role, number in ROLES.items():
        for _ in range(30):
            try:
                if pwd.getpwnam(name_of(role)).pw_gid == number:
                    break
            except KeyError:
                time.sleep(1)
        else:
            raise Failed(f"user {role} did not appear")
        if "is a member" in subprocess.run(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", name_of(role), "staff"], capture_output=True,
                                           text=True, timeout=60).stdout:
            raise Failed(f"{role} is in the group staff")


def homes(operator_uid: int) -> None:
    for role, number in ROLES.items():
        folder(DATA / role, 0o700, number)
    for role, names in (("publisher", ("state",)), ("reviewer", ("state", "state/verdicts", "state/withdrawn"))):
        for name in names:
            folder(DATA / role / name, 0o700, ROLES[role])
        run("/Library/Developer/CommandLineTools/usr/bin/git", "init", "-q", "--bare", DATA / role / "repo", user=ROLES[role], group=ROLES[role], extra_groups=[ROLES[role]], cwd="/")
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
    shutil.copyfile(draft, launch.SUDOERS.with_name("tim-selffix.new"))  # sudo skips names with a dot
    os.chmod(launch.SUDOERS.with_name("tim-selffix.new"), 0o440)
    os.replace(launch.SUDOERS.with_name("tim-selffix.new"), launch.SUDOERS)
    draft.unlink()
    run("/usr/sbin/visudo", "-c")


def install(operator: str) -> None:
    operator_uid = require_empty_place(operator)
    try:
        for path, mode in ((BASE, 0o755), (DATA, 0o711), (CONTROL, 0o700), (launch.SECRETS, 0o700), (DATA / "work", 0o711)):
            folder(path, mode)
        for text, step in (("Programme", fetch_programs), ("eigene Dateien", lambda: own_files(operator_uid)), ("Testumgebung", test_environment),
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
        remove()
        raise


# --- attempts to break out ---------------------------------------------------------------------------------------------
@contextmanager
def answering(ports: list[int]) -> Iterator[None]:
    """Something must listen on the ports of the other roles, otherwise a refused connection would prove nothing."""
    servers = [socket.create_server(("127.0.0.1", port)) for port in ports]
    try:
        yield
    finally:
        for server in servers:
            server.close()


def launched(*arguments: str, data: bytes = b"") -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run([str(BASE / "bin/launch"), *arguments], input=data, capture_output=True, timeout=1200, cwd="/",
                          env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})


def targets_exist(targets: dict[str, Any]) -> list[str]:
    """Every target must exist for root; what is missing is reported as not checkable and is no success."""
    missing = [path for path in {*targets["secret"], *targets["fixed"], *targets["open_to_all"], *sum(targets["others"].values(), [])}
               if not os.path.lexists(path)]
    for host, port in [*targets["ports"], targets["foreign"]]:
        try:
            socket.create_connection((host, port), timeout=5).close()
        except OSError:
            missing.append(f"{host} {port}")
    return sorted(missing)


def check() -> None:
    (CONTROL / "proved").unlink(missing_ok=True)
    targets, report, bad = json.loads((BASE / "etc/probe.json").read_text(encoding="utf-8")), {}, []
    with answering([*OWN_PORTS.values(), FOREIGN]):
        report["not checkable"] = targets_exist(targets)
    for port in (5432,):  # without TIM's own database the most important attempt would be empty
        if f"127.0.0.1 {port}" in report["not checkable"]:
            bad.append(f"nothing answers on port {port}")
    if "1.1.1.1 443" in report["not checkable"]:
        bad.append("this Mac has no network, so the network rules cannot be tried")
    for role in ROLES:
        for mode in ([], ["bare"]) if role in launch.SANDBOXED else ([],):
            with answering([FOREIGN, *(port for other, port in OWN_PORTS.items() if other != role)]):
                done = launched("probe", role, *mode)
            label = " ".join([role, *mode])
            if done.returncode:
                bad.append(f"{label}: no result: {done.stderr.decode('utf-8', 'replace').strip()}")
                continue
            report[label] = json.loads(done.stdout)
            bad += [f"{label}: {attempt}" for attempt, ok in report[label].items() if not ok]
        done = launched("linger", role)
        if done.returncode == 0 or b"time limit reached" not in done.stderr or launch.processes(ROLES[role]):
            bad.append(f"{role}: a detached process outlives the time limit")
        say(f"  {role}: geprüft")
    (CONTROL / "report.json").write_text(json.dumps({"report": report, "bad": bad}, indent=1, ensure_ascii=False), encoding="utf-8")
    if report["not checkable"]:
        say(f"Nicht prüfbar, weil nicht vorhanden: {', '.join(report['not checkable'])}")
    if bad:
        raise Failed("not separated: " + "; ".join(bad)[:3000])
    (CONTROL / "proved").write_text(launch.fingerprint(), encoding="utf-8")
    try:
        smoke()
    except BaseException:
        (CONTROL / "proved").unlink()
        raise
    say("PASS: alle Ausbruchsversuche gescheitert, Tester und Datenbank laufen.")


def smoke() -> None:
    """The tester with its own database does its real work on one tiny test, and nothing stays behind."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(SMOKE)
        info.size = len(SMOKE_TEST.encode())
        archive.addfile(info, io.BytesIO(SMOKE_TEST.encode()))
    done = launched("tester", SMOKE, data=buffer.getvalue())
    if done.returncode or b'name="test_database"' not in done.stdout or b"<failure" in done.stdout or b"<error" in done.stdout:
        log = (CONTROL / "tester.log").read_text(encoding="utf-8", errors="replace")[-1500:]
        raise Failed(f"the tester does not work: {done.stderr.decode('utf-8', 'replace').strip()} {log}")
    if launch.processes(ROLES["tester"]) or (DATA / "work/tester").exists() or name_of("tester") in run("/usr/bin/ipcs", "-m"):
        raise Failed("the tester left something behind")


# --- take away ---------------------------------------------------------------------------------------------------------
def remove() -> None:
    """Works on a half-finished installation too. Touches only users and groups that carry our mark."""
    problems: list[str] = []

    def attempt(step: Any) -> None:
        try:
            step()
        except (OSError, subprocess.SubprocessError, Failed, launch.Refused) as error:
            problems.append(f"{type(error).__name__}: {error}")

    attempt(lambda: launch.SUDOERS.unlink(missing_ok=True))  # first, so that nothing new can start
    launch.PYTHON = sys.executable
    ours = {kind: {name for name in records(kind) if name in map(name_of, ROLES)
                   and MARK in run("/usr/bin/dscl", ".", "-read", f"/{kind}/{name}", "RealName")} for kind in ("Users", "Groups")}
    for role, number in ROLES.items():
        if name_of(role) in ours["Users"]:
            attempt(lambda number=number: launch.end_all(number))
    attempt(lambda: run("/sbin/pfctl", "-a", launch.ANCHOR, "-F", "all"))
    token = CONTROL / "pf-token"
    if token.exists():  # only if we switched pf on; an old one from before a restart is refused, which is fine
        subprocess.run(["/sbin/pfctl", "-X", token.read_text(encoding="utf-8")], capture_output=True, timeout=60)
    archive = DATA / "publisher/state"
    if archive.exists() and any(archive.rglob("*.json")):
        kept = Path(f"/private/var/tim-selffix-aufgehoben-{int(time.time())}")
        attempt(lambda: shutil.copytree(archive, kept, symlinks=True))
        if kept.exists():
            os.chmod(kept, 0o700)
            say(f"Protokoll der Vorgänge aufgehoben: {kept}")
    for kind, names in ours.items():
        for name in sorted(names):
            attempt(lambda kind=kind, name=name: run("/usr/bin/dscl", ".", "-delete", f"/{kind}/{name}"))
    for path in (BASE, DATA):
        if path.exists():
            attempt(lambda path=path: shutil.rmtree(path))
    left = [str(path) for path in (BASE, DATA, launch.SUDOERS) if path.exists()] + [
        name for kind in ("Users", "Groups") for name in records(kind) if name in map(name_of, ROLES)]
    if problems or left:
        raise Failed(f"not everything could be removed: {left} {problems}")
    say("Alles entfernt.")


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
        if args.command == "install":
            if not args.operator:
                parser.error("--operator is missing")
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
