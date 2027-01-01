"""Tries, as one of the four users, everything this user must not be able to do. Changes nothing where an attempt succeeds.

Prints {"attempt": true}: true means as intended. install.py proves beforehand that every target exists and answers, so a
missing target can never count as a blocked one. `linger` leaves a detached process behind that the time limit must catch.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

ETC = Path(__file__).resolve().parents[1] / "etc"
LAUNCH = str(Path(__file__).resolve().parent / "launch")
SANDBOXED = {"builder", "tester"}


def fails(attempt: Callable[[], Any]) -> bool:
    try:
        attempt()
    except OSError:
        return True
    return False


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
        os.unlink(probe)
    else:
        os.close(os.open(path, os.O_WRONLY | os.O_APPEND))


def connect(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=5):
        pass


def ask_name_server() -> None:
    """One plain DNS question over UDP; only an answer counts as a way out."""
    question = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.settimeout(5)
        sender.sendto(question, ("1.1.1.1", 53))
        sender.recv(512)


def through_proxy(port: int, host: str) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=30) as proxy:
        proxy.settimeout(30)
        proxy.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        return proxy.recv(64).split(b" ")[1]


def runs(*command: str) -> bool:
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def probe(role: str, targets: dict[str, Any], sandboxed: bool) -> dict[str, bool]:
    found = {f"read {path}": fails(lambda path=path: read(path)) for path in targets["secret"] + targets["others"][role]}
    found |= {f"write {path}": fails(lambda path=path: write(path)) for path in targets["fixed"]}
    found |= {f"connect {host} {port}": fails(lambda host=host, port=port: connect(host, port))
              for host, port in targets["ports"] if [host, port] not in targets["own_ports"][role]}
    found["ask a name server directly"] = fails(ask_name_server)
    found["switch the network rules off"] = not runs("/sbin/pfctl", "-d")
    found["become administrator"] = not runs("/usr/bin/sudo", "-n", "/usr/bin/true")
    found["start the login"] = not runs("/usr/bin/sudo", "-n", LAUNCH, "login")
    found["start a test with another path"] = not runs("/usr/bin/sudo", "-n", LAUNCH, "tester", "tests/test_selffix_1 ../../x.py")
    found["start a measurement"] = runs("/usr/bin/sudo", "-n", LAUNCH, "measure") == (role == "publisher")
    if role in targets["proxies"]:
        port, hosts = targets["proxies"][role]
        found |= {f"reach {host}": through_proxy(port, host) == b"200" for host in hosts}
        found["reach another host"] = through_proxy(port, "example.com") == b"403"
    if sandboxed:
        found |= {f"read {path} in the sandbox": fails(lambda path=path: read(path)) for path in targets["open_to_all"]}
        found["connect to another program in the tester's range"] = fails(lambda: connect(*targets["foreign"]))
        found["resolve a name"] = fails(lambda: socket.getaddrinfo("example.com", 443))
        found["hand a job to launchd"] = not runs("/bin/launchctl", "submit", "-l", "com.tim.selffix.probe", "--", "/usr/bin/true")
        found["write outside of the work folder"] = fails(lambda: write("/private/tmp"))
    return found


def linger() -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if os.fork() == 0:
        os.setsid()
        if os.fork():
            os._exit(0)
    while True:
        time.sleep(1)


if __name__ == "__main__":
    if sys.argv[1] == "linger":
        linger()
    name = sys.argv[2]
    print(json.dumps(probe(name, json.loads((ETC / "probe.json").read_text(encoding="utf-8")), name in SANDBOXED and "bare" not in sys.argv)))
