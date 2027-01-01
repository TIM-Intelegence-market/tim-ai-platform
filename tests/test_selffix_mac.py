"""The separation of the self-fix users on the Mac (ops/selffix), as far as it can run without a Mac and without root."""
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from scripts import self_fix_loop, self_fix_review

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "ops/selffix"


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # install.py imports launch.py by its plain name
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def launch(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "modules", dict(sys.modules))
    return load("launch")


@pytest.fixture
def install(launch):
    return load("install")


NEW = "tests/test_selffix_7_0123456789abcdef.py"


@pytest.mark.parametrize("line", [
    [], ["builder", "x"], ["tester", "tests/test_old.py"], ["tester", NEW, "--pdb"], ["tester", NEW + " ../../x.py"], ["tester", "-p"],
    ["tester", NEW + "\n"], ["reviewer"], ["reviewer", "judge", "--config"], ["reviewer", "steal"], ["publisher", "resolve"], ["resolve"],
    ["resolve", "show; id"], ["login", "x"], ["probe", "root"], ["probe", "tester", "x"], ["sh"],
])
def test_any_other_command_is_refused(launch, line):
    with pytest.raises(launch.Refused):
        launch.command_of(line[0] if line else "", line[1:])


def test_sudo_offers_the_publisher_exactly_what_the_loop_calls(launch, install):
    text = (HERE / "sudoers").read_text(encoding="utf-8").replace("\\\n", "")
    allowed = [item.split("/bin/launch ")[1].strip() for item in re.search(r"Cmnd_Alias TIM_SELFFIX = (.*)", text)[1].split(",")]
    assert allowed == ["builder", "tester", "tester tests/test_selffix_*.py", "reviewer judge", "reviewer pass", "reviewer withdraw", "measure"]
    assert {line.split()[0] for line in allowed} == launch.FROM_PUBLISHER
    assert not {"publisher", "resolve", "login", "probe", "linger"} & launch.FROM_PUBLISHER
    if shutil.which("visudo"):
        subprocess.run(["visudo", "-cf", str(HERE / "sudoers")], check=True, capture_output=True)


def test_the_publisher_cannot_reach_the_operators_commands(launch, monkeypatch, capsys):
    monkeypatch.setattr(launch.os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "611")
    monkeypatch.setattr(launch, "supervise", lambda *args, **options: pytest.fail("started"))
    for line in (["login"], ["resolve", "show"], ["publisher", "tick"], ["probe", "tester"]):
        assert launch.main(line) == 1
    assert launch.main(["measure"]) == 0 and json.loads(capsys.readouterr().out) == {"result": "pending"}


def test_nothing_runs_without_a_check_of_exactly_these_files(launch, monkeypatch, tmp_path):
    for name in ("bin", "etc", "tim", "control"):
        (tmp_path / name).mkdir()
    (tmp_path / "sudoers").write_text("x")
    monkeypatch.setattr(launch, "BASE", tmp_path)
    monkeypatch.setattr(launch, "CONTROL", tmp_path / "control")
    monkeypatch.setattr(launch, "SUDOERS", tmp_path / "sudoers")
    build = ["26C91"]
    monkeypatch.setattr(launch, "output", lambda *command: build[0])
    with pytest.raises(launch.Refused):
        launch.require_proof()
    (tmp_path / "control/proved").write_text(launch.fingerprint())
    launch.require_proof()
    for change in (lambda: (tmp_path / "etc/pf.rules").write_text("pass"), lambda: (tmp_path / "sudoers").write_text("y"), lambda: build.__setitem__(0, "26D1")):
        change()
        with pytest.raises(launch.Refused):
            launch.require_proof()
        (tmp_path / "control/proved").write_text(launch.fingerprint())


def test_the_network_rules_block_every_role_and_open_only_its_own_port(launch, install):
    rules = [line for line in (HERE / "pf.rules").read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    opened = [line for line in rules if line.startswith("pass")]
    assert [line for line in rules if line.startswith("block")] == [
        f"block return out quick {family} proto {kind} all user {uid}"
        for uid in launch.ROLES.values() for family in ("inet", "inet6") for kind in ("tcp", "udp")]
    assert rules == opened + rules[len(opened):]
    ports = {(launch.ROLES[role], str(port)) for role, port in install.OWN_PORTS.items()} | {(614, "49152:65535")}
    assert {(int(line.split()[-1]), line.split()[-3]) for line in opened} == ports
    assert all(line.startswith("pass out quick on lo0 inet proto tcp from any to 127.0.0.1 port ") for line in opened)
    assert launch.PROXY_PORTS == {role: port for role, port in install.OWN_PORTS.items() if role != "tester"}
    assert set(launch.HOSTS["builder"]) == {"opencode.ai"} and "tester" not in launch.HOSTS


@pytest.mark.parametrize("state", ["Status: Disabled", "no anchor", "rule missing"])
def test_missing_network_rules_stop_the_start(launch, monkeypatch, state):
    loaded = "".join(f"block return out quick inet proto tcp all user = {uid}\n" for uid in (611, 612, 613, 614))

    def output(*command):
        if command[-1] == "info":
            return state if "Status" in state else "Status: Enabled for 0 days"
        if command[1] == "-a" and command[-1] == "rules":
            return loaded.replace("614", "99") if state == "rule missing" else loaded
        return "" if state == "no anchor" else 'anchor "com.apple/*" all'

    monkeypatch.setattr(launch, "output", output)
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    with pytest.raises(launch.Refused):
        launch.guard_network()


def test_foreign_listeners_are_read_from_the_mac_listing(launch, monkeypatch):
    monkeypatch.setattr(launch, "output", lambda *command: (
        "tcp4       0      0  127.0.0.1.50084        *.*                    LISTEN     \n"
        "tcp46      0      0  *.49170                *.*                    LISTEN     \n"
        "tcp6       0      0  ::1.5432               *.*                    LISTEN     \n"
        "tcp4       0      0  127.0.0.1.50999        127.0.0.1.5432         ESTABLISHED\n"))
    assert launch.foreign_listeners() == [5432, 49170, 50084]


def test_the_installed_configuration_is_what_the_programs_accept(install, monkeypatch, tmp_path):
    for name, loader in (("publisher.json", self_fix_loop.load_config), ("reviewer.json", self_fix_review.load_config)):
        path = tmp_path / name
        path.write_text(json.dumps(install.configuration(os.getuid())[name]))
        path.chmod(0o644)
        loader(path)
    limits = install.configuration(os.getuid())["publisher.json"]["limits"]
    assert all(limits[role] > install.launch.LIMITS[role] for role in ("builder", "tester", "reviewer"))
    for name in install.PROGRAMS:
        assert name == "__init__.py" or (ROOT / "scripts" / name).exists()


def test_the_installed_copy_of_the_programs_starts(install, tmp_path):
    """Exactly the copied files are enough, and Python's isolated mode finds them."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "tim/scripts").mkdir(parents=True)
    shutil.copy(HERE / "tim.py", tmp_path / "bin/tim.py")
    for name in install.PROGRAMS:
        if name != "__init__.py":
            shutil.copy(ROOT / "scripts" / name, tmp_path / "tim/scripts" / name)
    (tmp_path / "tim/scripts/__init__.py").touch()
    for program in ("self_fix_loop", "self_fix_review", "self_fix_resolve"):
        done = subprocess.run([sys.executable, "-IB", str(tmp_path / "bin/tim.py"), program, "--help"], cwd="/", capture_output=True, text=True)
        assert done.returncode == 0 and "usage" in done.stdout, done.stderr
    assert subprocess.run([sys.executable, "-IB", str(tmp_path / "bin/tim.py"), "pr_gate"], cwd="/", capture_output=True).returncode


def test_every_download_has_a_fixed_checksum():
    for item in json.loads((HERE / "downloads.json").read_text(encoding="utf-8")):
        assert item["url"].startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
    lines = [line for line in (HERE / "tester-requirements.txt").read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    assert lines and all(re.fullmatch(r"\S+==\S+ --hash=sha256:[0-9a-f]{64}", line) for line in lines)


def test_install_refuses_when_something_with_our_name_or_number_exists(install, monkeypatch, tmp_path):
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(install.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(install, "POSTGRES", tmp_path)
    (tmp_path / "initdb").touch()
    monkeypatch.setattr(install.shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(0, 0, 10**12))
    monkeypatch.setattr(install, "BASE", tmp_path / "base")
    monkeypatch.setattr(install, "DATA", tmp_path / "data")
    monkeypatch.setattr(install.launch, "SUDOERS", tmp_path / "sudoers")
    monkeypatch.setattr(install, "listening", lambda port: False)
    monkeypatch.setattr(install.pwd, "getpwnam", lambda name: type("P", (), {"pw_uid": 501}))
    for taken in ({"chris": "612"}, {"tim-sf-tester": "700"}):
        monkeypatch.setattr(install, "records", lambda kind, taken=taken: taken)
        with pytest.raises(install.Failed, match="taken"):
            install.require_empty_place("x")
    monkeypatch.setattr(install, "records", lambda kind: {"chris": "504"})
    assert install.require_empty_place("x") == 501
    (tmp_path / "base").mkdir()
    with pytest.raises(install.Failed, match="exists"):
        install.require_empty_place("x")


def test_a_failed_step_takes_everything_back(install, monkeypatch):
    done = []
    monkeypatch.setattr(install, "require_empty_place", lambda operator: 501)
    monkeypatch.setattr(install, "folder", lambda *a: (_ for _ in ()).throw(OSError("full")))
    monkeypatch.setattr(install, "remove", lambda: done.append("removed"))
    with pytest.raises(OSError):
        install.install("x")
    assert done == ["removed"]


def test_remove_touches_only_users_with_our_mark(install, monkeypatch, tmp_path):
    calls = []
    there = {"Users": {"tim-sf-tester": "614", "tim-sf-builder": "613", "chris": "504"}, "Groups": {}}

    def run(*command, **options):
        calls.append(command)
        if "-read" in command:
            return "RealName:\n " + (install.MARK if "tester" in command[-2] else "Somebody")
        if "-delete" in command:
            there["Users"].pop(command[-1].split("/")[-1])
        return ""

    monkeypatch.setattr(install, "run", run)
    monkeypatch.setattr(install, "records", lambda kind: dict(there[kind]))
    monkeypatch.setattr(install.launch, "end_all", lambda uid: calls.append(("end", uid)))
    for name in ("BASE", "DATA", "CONTROL"):
        monkeypatch.setattr(install, name, tmp_path / name)
    monkeypatch.setattr(install.launch, "SUDOERS", tmp_path / "sudoers")
    with pytest.raises(install.Failed, match="tim-sf-builder"):  # a stranger with our name is reported, not deleted
        install.remove()
    assert [call[-1] for call in calls if "-delete" in call] == ["/Users/tim-sf-tester"] and [c for c in calls if c[0] == "end"] == [("end", 614)]


# --- proxy -------------------------------------------------------------------------------------------------------------
def ask(port, head):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
        client.sendall(head)
        answer = b""
        while part := client.recv(1000):
            answer += part
            if answer.endswith(b"hello"):
                break
        return answer


def test_the_proxy_tunnels_only_to_its_hosts(monkeypatch):
    proxy = load("proxy")
    monkeypatch.setattr(proxy.Tunnel, "hosts", frozenset({"github.com"}))
    dialled, kept = [], []

    def dial(host):
        dialled.append(host)
        near, far = socket.socketpair()
        kept.append(far)
        far.sendall(b"hello")
        return near

    monkeypatch.setattr(proxy, "dial", dial)
    with proxy.Server(("127.0.0.1", 0), proxy.Tunnel) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        for bad in (b"CONNECT example.com:443", b"CONNECT github.com:22", b"CONNECT github.com.evil.example:443", b"CONNECT x@github.com:443",
                    b"GET http://github.com/", b"CONNECT github.com:443:443"):
            assert ask(port, bad + b" HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403"), bad
        assert dialled == []
        assert ask(port, b"CONNECT github.com:443 HTTP/1.1\r\nHost: x\r\n\r\n").endswith(b"hello") and dialled == ["github.com"]
        server.shutdown()


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.1", "100.64.0.1", "169.254.1.1", "::1", "fd00::1"])
def test_the_proxy_never_leads_into_this_mac_or_the_home_network(monkeypatch, address):
    proxy = load("proxy")
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(proxy.socket, "getaddrinfo", lambda *a, **k: [(family, socket.SOCK_STREAM, 6, "", (address, 443))])
    monkeypatch.setattr(proxy.socket, "socket", lambda *a: pytest.fail("connected"))
    with pytest.raises(OSError):
        proxy.dial("github.com")


# --- builder -----------------------------------------------------------------------------------------------------------
def test_the_builder_takes_exactly_one_fix_and_one_test():
    builder = load("builder")
    good = "Hier:\n<<<ab FIX\na = 1\nab>>>\n<<<ab TEST\nb = 2\nab>>>\n"
    assert builder.split(good, "ab") == {"fix": "a = 1\n", "test": "b = 2\n"}
    for bad in ("", good + "<<<ab FIX\nx\nab>>>\n", good.replace("TEST", "FIX"), good.replace("ab>>>", "cd>>>")):
        with pytest.raises(ValueError):
            builder.split(bad, "ab")
    config = json.loads((HERE / "opencode.json").read_text(encoding="utf-8"))
    assert config["tools"] == {"*": False} and config["permission"] == {"*": "deny"} and config["share"] == "disabled"


# --- supervision, only where the tests run as root ----------------------------------------------------------------------
@pytest.mark.skipif(os.getuid() != 0, reason="starts processes as another user")
@pytest.mark.parametrize("program,answer", [
    ("import sys; sys.stdout.write(sys.stdin.read().upper())", b"HALLO"),
    ("import time; time.sleep(60)", "time limit"),
    ("import sys; sys.exit(3)", "ended with an error"),
    ("import os,time\nif os.fork() == 0:\n os.setsid()\n os.fork()\n time.sleep(60)\nprint('ok')", b"ok\n"),
    ("import os; print(os.getuid(), os.getgroups(), sorted(os.environ)[:1])", b"614 [614] ['GH_PROMPT_DISABLED']\n"),
])
def test_a_role_runs_as_its_user_and_leaves_no_process(launch, monkeypatch, tmp_path, program, answer):
    for path in (tmp_path, *list(tmp_path.parents)[:-2]):
        path.chmod(0o755)
    for name in ("control", "work", "etc"):
        (tmp_path / name).mkdir()
    for name, value in (("DATA", tmp_path), ("CONTROL", tmp_path / "control"), ("SECRETS", tmp_path), ("PYTHON", sys.executable), ("MIN_FREE", 0),
                        ("MAX_LOAD", 1e9), ("LIMITS", {"tester": 2})):
        monkeypatch.setattr(launch, name, value)
    monkeypatch.setattr(launch, "guard_network", lambda: None)
    monkeypatch.setattr(launch, "pf_on", lambda: True)
    monkeypatch.setattr(launch, "free_shared_memory", lambda uid: None)
    monkeypatch.setattr(launch.pwd, "getpwuid", lambda uid: type("P", (), {"pw_name": "x"}))
    read, write = os.pipe()
    os.write(write, b"hallo")
    os.close(write)
    with os.fdopen(read, "r") as stream:
        monkeypatch.setattr(launch.sys, "stdin", stream)
        command = ["/usr/bin/env", sys.executable, "-c", program]
        if isinstance(answer, str):
            with pytest.raises(launch.Refused, match=answer):
                launch.supervise("tester", "tester", command, False, True, sandboxed=False)
        else:
            assert launch.supervise("tester", "tester", command, False, True, sandboxed=False) == answer
    assert launch.processes(614) == [] and not (tmp_path / "work/tester").exists()
