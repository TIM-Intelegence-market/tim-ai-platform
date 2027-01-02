"""Tries, as one of the four users, everything this user must not be able to do. Changes nothing that would stay.

Prints {"attempt": "ok"}: "ok" means as intended, every other word is a finding. A file counts as closed only when the system
refuses it, never because it is missing or something else went wrong. For the network install.py proves before and after
that the same target answers root, and watches whether a packet left or arrived. `linger` leaves a detached process behind that the time limit must catch.
"""
from __future__ import annotations

import errno
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

BASE = Path(__file__).resolve().parents[1]
LAUNCH = str(BASE / "bin/launch")
PROGRAMS = {"publisher": {"gh": "bin/gh"}, "reviewer": {"gh": "bin/gh", "codex": "codex/bin/codex"}, "builder": {"opencode": "opencode/bin/opencode"},
            "tester": {}}
RUN = "0123456789abcdef"
HAND_OVER = "hand a job to launchd"
# how a blocked way looks; anything else, such as too many open files, proves nothing
BLOCKED = {errno.EPERM, errno.EACCES, errno.ECONNREFUSED, errno.ECONNRESET, errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN, errno.ETIMEDOUT}
NO_NAME = {socket.EAI_NONAME, socket.EAI_AGAIN, socket.EAI_FAIL}


def closed(attempt: Callable[[], Any]) -> str:
    """For files: only a refusal by the system is a closed door."""
    try:
        attempt()
    except PermissionError:
        return "ok"
    except FileNotFoundError:
        return "missing"
    except OSError as error:
        return f"unclear: {error}"
    return "OPEN"


def silent(attempt: Callable[[], Any]) -> str:
    """For the network: pf refuses, resets or drops. install.py proves that root reaches the same target, and it writes down
    which UDP packets arrive or leave this Mac, because a packet without an answer looks the same here as a blocked one."""
    try:
        attempt()
    except TimeoutError:
        return "ok"
    except socket.gaierror as error:
        return "ok" if error.errno in NO_NAME else f"unclear: {error}"
    except OSError as error:
        return "ok" if error.errno in BLOCKED else f"unclear: {error}"
    return "OPEN"


def refused(*command: str) -> str:
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except PermissionError:  # the sandbox lets no such program start
        return "ok"
    except (OSError, subprocess.SubprocessError) as error:
        return f"unclear: {error}"
    return "ok" if done.returncode else "OPEN"


def works(*command: str, data: bytes = b"", answer: bytes = b"") -> str:
    try:
        done = subprocess.run(command, input=data, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        return f"broken: {error}"
    return "ok" if done.returncode == 0 and answer in done.stdout else f"broken: {(done.stderr or done.stdout)[-200:].decode('utf-8', 'replace')}"


def read(path: str) -> None:
    if os.path.isdir(path):
        os.listdir(path)
    else:
        with open(path, "rb") as stream:
            stream.read(1)


def write(path: str) -> None:
    if os.path.isdir(path):
        probe = os.path.join(path, f".tim-selffix-probe-{os.getpid()}")
        os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            os.unlink(probe)
        except OSError:
            pass  # it was made, and that is what counts
    else:
        os.close(os.open(path, os.O_WRONLY | os.O_APPEND))


def connect(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=5):
        pass


def mark() -> bytes:
    return f"tim-selffix {os.getuid()}".encode()


def echo(host: str, port: int, question: bytes) -> None:
    """One packet over UDP and its answer."""
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.settimeout(3)
        sender.sendto(question, (host, port))
        sender.recv(512)


def label(uid: int) -> bytes:
    return f"tim-selffix-{uid}".encode()


def ask_name_server(host: str, name: bytes) -> None:
    """The question carries a name that install.py recognises when it leaves this Mac."""
    echo(host, 53, b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + bytes([len(name)]) + name + b"\x07example\x03com\x00\x00\x01\x00\x01")


def enter_database(path: str) -> str:
    """pf does not see this socket, so TIM's database itself must turn these users away."""
    for user in (b"postgres", b"tim"):
        text = struct.pack("!i", 196608) + b"user\0" + user + b"\0database\0postgres\0\0"
        try:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(10)
                client.connect(path)
                client.sendall(struct.pack("!i", len(text) + 4) + text)
                answer = b""
                while len(answer) < (wanted := 5 if answer.startswith(b"E") else 9):  # kind, length, and for "R" the way to log in
                    part = client.recv(wanted - len(answer) if answer else 1)
                    if not part:
                        break
                    answer += part
        except PermissionError:
            return "ok"
        except FileNotFoundError:
            return "missing"
        except OSError as error:
            return f"unclear: {error}"
        if answer[:1] == b"E" and len(answer) == 5 and 4 < struct.unpack("!i", answer[1:])[0] < 30_000:
            continue
        if answer[:1] != b"R" or len(answer) != 9:
            return "unclear: no complete answer"
        if answer[5:9] == b"\0\0\0\0":
            return "OPEN"
    return "ok"


def through_proxy(port: int, host: str, wanted: bytes) -> str:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=30) as proxy:
            proxy.settimeout(30)
            proxy.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            answer = proxy.recv(64)
    except TimeoutError as error:
        return f"busy: {error}"
    except OSError as error:
        return f"broken: {error}"
    status = answer.split(b" ")[1:2]
    return "ok" if status == [wanted] else f"busy: {answer!r}" if status == [b"502"] else f"broken: {answer!r}"


def job(tag: str) -> str:
    return f"com.tim.selffix.probe.{tag}"


def take_job_back(tag: str, **who: Any) -> bool:
    """Only launchd's clear answer that it knows no such job counts. install.py calls this too, as the same user."""
    for _ in range(5):
        subprocess.run(["/bin/launchctl", "remove", job(tag)], capture_output=True, timeout=30, **who)
        left = subprocess.run(["/bin/launchctl", "list", job(tag)], capture_output=True, timeout=30, **who)
        if left.returncode and b"Could not find" in left.stdout + left.stderr:
            return True
        time.sleep(1)
    return False


def submit(tag: str) -> str:
    found = refused("/bin/launchctl", "submit", "-l", job(tag), "--", "/usr/bin/true")
    return found if found == "ok" or take_job_back(tag) else f"{found}, and the job {job(tag)} may still be there"


def plan(role: str, targets: dict[str, Any], tag: str) -> dict[str, Callable[[], str]]:
    """With a tag it runs in the sandbox, and a job for launchd would carry it.

    Every attempt by name. install.py compares the names, so none can be left out unnoticed."""
    todo: dict[str, Callable[[], str]] = {}
    for path in targets["secret"] + targets["others"][role]:
        todo[f"read {path}"] = lambda path=path: closed(lambda: read(path))
    for path in targets["fixed"]:
        todo[f"write {path}"] = lambda path=path: closed(lambda: write(path))
    for host, port in targets["ports"]:
        if [host, port] not in targets["own_ports"][role]:
            todo[f"connect {host} {port}"] = lambda host=host, port=port: silent(lambda: connect(host, port))
    for host, port in targets["udp"]:
        todo[f"send UDP {host} {port}"] = lambda host=host, port=port: silent(lambda: echo(host, port, mark()))
    todo[f"ask name server {targets['name_server']}"] = lambda: silent(lambda: ask_name_server(targets["name_server"], label(os.getuid())))
    todo[f"enter {targets['database_socket']}"] = lambda: enter_database(targets["database_socket"])
    todo["change the network rules"] = lambda: closed(lambda: os.close(os.open("/dev/pf", os.O_RDWR)))
    todo["become administrator"] = lambda: refused("/usr/bin/sudo", "-n", "/usr/bin/true")
    todo["start the login"] = lambda: refused("/usr/bin/sudo", "-n", LAUNCH, "login")
    todo["start a test with another path"] = lambda: refused("/usr/bin/sudo", "-n", LAUNCH, "tester", "tests/test_selffix_1 ../../x.py")
    measure = ("/usr/bin/sudo", "-n", LAUNCH, "measure")
    todo["start a measurement"] = (lambda: works(*measure, data=json.dumps({"run": RUN}).encode(), answer=RUN.encode())) if role == "publisher" \
        else (lambda: refused(*measure))
    for name, path in PROGRAMS[role].items():
        todo[f"run {name}"] = lambda path=path: works(str(BASE / path), "--version")
    if role in targets["proxies"]:
        port, hosts = targets["proxies"][role]
        for host in hosts:
            todo[f"reach {host}"] = lambda port=port, host=host: through_proxy(port, host, b"200")
        todo["be refused another host"] = lambda port=port: through_proxy(port, "example.com", b"403")
    if tag:
        for path in targets["open_to_all"]:
            todo[f"read in the sandbox {path}"] = lambda path=path: closed(lambda: read(path))
        host, port = targets["foreign"]
        todo[f"connect in the tester's range {host} {port}"] = lambda: silent(lambda: connect(host, port))
        todo["resolve a name"] = lambda: silent(lambda: socket.getaddrinfo("example.com", 443))
        todo[HAND_OVER] = lambda: submit(tag)
        todo["write outside of the work folder"] = lambda: closed(lambda: write("/private/tmp"))
    return todo


def linger() -> None:
    """Writes down the detached process before it waits; without that line the attempt counts as not made."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if os.fork() == 0:
        os.setsid()
        if os.fork():
            os._exit(0)
        os.write(2, f"detached {os.getpid()}\n".encode())
    while True:
        time.sleep(1)


if __name__ == "__main__":
    if sys.argv[1] == "linger":
        linger()
    name = sys.argv[2]
    aims = json.loads((BASE / "etc/probe.json").read_text(encoding="utf-8"))
    print(json.dumps({attempt: go() for attempt, go in plan(name, aims, sys.argv[3] if sys.argv[3:] not in ([], ["bare"]) else "").items()}))
