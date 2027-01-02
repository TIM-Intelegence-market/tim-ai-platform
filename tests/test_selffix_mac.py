"""The separation of the self-fix users on the Mac (ops/selffix), as far as it can run without a Mac and without root."""
import contextlib
import errno
import fcntl
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import plistlib
import signal
import sys
import tempfile
import threading
import time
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
    ["resolve", "show; id"], ["resolve", "--help"], ["resolve", "close", "0" * 16], ["resolve", "close", "0" * 16, "--config=x"], ["resolve", "sho"],
    ["resolve", "replace", "../x", "n"], ["resolve", "show", "x"], ["resolve", "close", "0" * 16, "a\nb"],
    ["login", "x"], ["probe", "root"], ["probe", "tester", "x"], ["sh"], ["smoke"], ["smoke", "tests/test_old.py"],
])
def test_any_other_command_is_refused(launch, line):
    with pytest.raises(launch.Refused):
        launch.command_of(line[0] if line else "", line[1:])


def test_the_operators_commands_take_a_note_in_german(launch):
    for line in (["show"], ["close", "0" * 16, "Geprüft, läuft."], ["accept", "0" * 16, "51", "größer"], ["replace", "checkpoint.json", "n"]):
        assert launch.command_of("resolve", line)[1][-len(line):] == line


def test_sudo_offers_the_publisher_exactly_what_the_loop_calls(launch, install):
    text = (HERE / "sudoers").read_text(encoding="utf-8").replace("\\\n", "")
    allowed = [item.split("/bin/launch ")[1].strip() for item in re.search(r"Cmnd_Alias TIM_SELFFIX = (.*)", text)[1].split(",")]
    assert allowed == ["builder", "tester", "tester tests/test_selffix_*.py", "reviewer judge", "reviewer pass", "reviewer withdraw", "measure"]
    assert {line.split()[0] for line in allowed} == launch.FROM_PUBLISHER
    assert not {"publisher", "resolve", "login", "probe", "linger", "smoke"} & launch.FROM_PUBLISHER
    # macOS has Todd Miller's sudo. The rewrite sudo-rs, which Ubuntu installs as `visudo` since 25.10, knows neither `Defaults!` nor these patterns.
    for program in filter(None, map(shutil.which, ("visudo", "visudo.ws"))):
        if "grammar version" in subprocess.run([program, "-V"], capture_output=True, text=True).stdout:
            subprocess.run([program, "-cf", str(HERE / "sudoers")], check=True, capture_output=True)


def typed(monkeypatch, launch, data):
    """Standard input as a real descriptor."""
    stream = tempfile.TemporaryFile()
    stream.write(data)
    stream.seek(0)
    monkeypatch.setattr(launch.sys, "stdin", stream)


def test_the_publisher_cannot_reach_the_operators_commands(launch, monkeypatch, capsys):
    monkeypatch.setattr(launch.os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "611")
    monkeypatch.setattr(launch, "supervise", lambda *args, **options: pytest.fail("started"))
    for line in (["login"], ["resolve", "show"], ["publisher", "tick"], ["probe", "tester"]):
        assert launch.main(line) == 1
    typed(monkeypatch, launch, b'{"run": "0123456789abcdef"}')
    assert launch.main(["measure"]) == 0 and json.loads(capsys.readouterr().out) == {"run": "0123456789abcdef", "result": "pending"}
    for bad in (b"{}", b'{"run": 1234567890123456}', b'{"run": "0123456789abcdef"}' + b" " * 10_000):
        typed(monkeypatch, launch, bad)
        assert launch.main(["measure"]) == 1


def test_nothing_runs_without_a_check_of_exactly_these_files(launch, monkeypatch, tmp_path):
    for name in ("bin", "etc", "python", "control"):
        (tmp_path / name).mkdir()
    control = tmp_path.parent / f"{tmp_path.name}-control"  # lies outside of the programs, like on the Mac
    (tmp_path / "control").rename(control)
    (tmp_path / "sudoers").write_text("x")
    monkeypatch.setattr(launch, "BASE", tmp_path)
    monkeypatch.setattr(launch, "CONTROL", control)
    monkeypatch.setattr(launch, "SUDOERS", tmp_path / "sudoers")
    build = ["26C91"]
    monkeypatch.setattr(launch, "output", lambda *command: build[0])
    with pytest.raises(launch.Refused):
        launch.require_proof()
    (control / "proved").write_text(launch.fingerprint())
    launch.require_proof()
    for change in (lambda: (tmp_path / "etc/pf.rules").write_text("pass"), lambda: (tmp_path / "sudoers").write_text("y"), lambda: build.__setitem__(0, "26D1"),
                   lambda: (tmp_path / "python/lib.so").write_text("x"), lambda: (tmp_path / "python/lib.so").chmod(0o777),
                   lambda: (tmp_path / "bin/gh").symlink_to("x"), lambda: tmp_path.chmod(0o777)):
        change()
        with pytest.raises(launch.Refused):
            launch.require_proof()
        (control / "proved").write_text(launch.fingerprint())
    (tmp_path / "bin/out").symlink_to("/bin/sh")  # its content would not be covered
    with pytest.raises(launch.Refused, match="out of the installation"):
        launch.fingerprint()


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


def in_pfctls_words(text):
    """What pfctl on macOS 27.3.1 prints for these rules (read there on 2027-01-02)."""
    lines = [line for line in text.splitlines() if line.startswith(("pass", "block"))]
    lines = [re.sub(r" (port|user) ([0-9]+)(?![0-9:])", r" \1 = \2", line) for line in lines]
    return [f"{line} flags S/SA keep state" if line.startswith("pass") else line for line in lines]


def pfctl(rules, loaded, status="Status: Enabled for 0 days", main='anchor "com.apple/*" all'):
    def output(*command):
        if command[-1] == "info":
            return status
        if "-nv" in command:
            return "\n".join(rules) + "\n"
        if "-a" in command and command[-1] == "rules":
            return "\n".join(loaded) + "\n"
        return main if command[-1] == "rules" else ""

    return output


def test_the_start_needs_every_single_network_rule_in_force(launch, monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "BASE", HERE.parent)
    monkeypatch.setattr(launch, "CONTROL", tmp_path)
    monkeypatch.setattr(launch.Path, "read_text", lambda path, encoding=None, real=launch.Path.read_text: real(
        HERE / "pf.rules" if path.name == "pf.rules" else path, encoding=encoding))
    monkeypatch.setattr(launch, "switch_pf_on", lambda: None)
    there = []
    monkeypatch.setattr(launch, "anchor_rules", lambda: list(there))
    rules = in_pfctls_words((HERE / "pf.rules").read_text(encoding="utf-8"))
    assert len(rules) == 21 and rules[0].endswith("port = 18611 user = 611 flags S/SA keep state") and "port 49152:65535 user = 614" in rules[4]
    monkeypatch.setattr(launch, "output", pfctl(rules, rules))
    there[:] = ["pass all"]
    with pytest.raises(launch.Refused, match="somebody else"):
        launch.guard_network()
    assert launch.our_rules() == []
    there[:] = rules
    with pytest.raises(launch.Refused, match="somebody else"):  # even these, as long as we have not written down that we loaded them
        launch.guard_network()
    launch.store(tmp_path / "pf-loaded", [rules])
    launch.guard_network()
    launch.guard_network(HERE / "pf.rules")  # how install tries it before it downloads anything
    wrong = [pfctl(rules, rules[:number] + rules[number + 1:]) for number in range(21)]
    wrong += [pfctl(rules, ["pass out quick all"] + rules), pfctl(rules, rules[5:] + rules[:5]), pfctl([], []), pfctl(rules[:4], rules[:4]),
              pfctl(rules, rules, status="Status: Disabled"), pfctl(rules, rules, main="")]
    for state in wrong:
        monkeypatch.setattr(launch, "output", state)
        there[:] = [line.strip() for line in state(launch.PFCTL, "-a", launch.ANCHOR, "-s", "rules").splitlines() if line.strip()]
        with pytest.raises(launch.Refused):
            launch.guard_network()
    there[:] = []  # our place is empty, the loading changes nothing, and what we meant to load is written down for remove
    (tmp_path / "pf-loaded").unlink()
    monkeypatch.setattr(launch, "output", pfctl(rules, rules))
    with pytest.raises(launch.Refused, match="not in force"):
        launch.guard_network()
    assert launch.our_rules() == [rules]


def test_an_unused_place_for_rules_is_empty_but_a_silent_pf_is_an_error(launch, monkeypatch):
    for code, out, err, rules in ((0, "", "", []), (1, "", "pfctl: DIOCGETRULES: Invalid argument", []), (0, "pass all\n", "", ["pass all"])):
        monkeypatch.setattr(launch.subprocess, "run", lambda *a, answer=(code, out, err), **k: subprocess.CompletedProcess(a, *answer))
        assert launch.anchor_rules() == rules
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "Permission denied"))
    with pytest.raises(launch.Refused):
        launch.anchor_rules()


def test_pf_is_switched_on_only_by_a_process_that_is_written_down_first(launch, monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "CONTROL", tmp_path)
    monkeypatch.setattr(launch, "boot", lambda: "B")
    record, asked = tmp_path / "pf-references", tmp_path / "asked"
    pfctl = tmp_path / "pfctl"
    pfctl.write_text(f'#!/bin/sh\ncp {record} {asked}\necho "$$ $1" > {tmp_path}/pid\necho "Token : 99"\n')
    pfctl.chmod(0o755)
    monkeypatch.setattr(launch, "PFCTL", str(pfctl))
    monkeypatch.setattr(launch, "output", lambda *a: "No pf starter references held\n")
    with pytest.raises(launch.Refused, match="switched on"):
        launch.switch_pf_on()
    pid = int((tmp_path / "pid").read_text().split()[0])
    assert (tmp_path / "pid").read_text() == f"{pid} -E\n" and json.loads(asked.read_text()) == json.loads(record.read_text())
    assert json.loads(record.read_text())[0][:3] == ["B", pid, None]
    monkeypatch.setattr(launch, "output", lambda *a: f"TOKENS:\nPID      Process Name     TOKEN     TIMESTAMP\n1 pfctl 7 0 days 00:00:01\n"
                                                     f"{(tmp_path / 'pid').read_text().split()[0]} pfctl 98 0 days 00:00:09\n"
                                                     f"{(tmp_path / 'pid').read_text().split()[0]} pfctl 99 0 days 00:00:00\n5 other 8 0 days 00:00:01\n")
    launch.switch_pf_on()
    assert [entry[2] for entry in json.loads(record.read_text())] == [None, "99"]
    (tmp_path / "pid").unlink()
    monkeypatch.setattr(launch, "store", lambda *a: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError, match="full"):
        launch.switch_pf_on()
    assert not (tmp_path / "pid").exists()  # nobody asked pf for anything


def test_shared_memory_is_found_by_the_numbers_of_owner_and_maker(launch, monkeypatch):
    rows = {"-m": "m  65536 0x014f3113 --rw------- tim-sf-t staff\nm  65537 0x0079fc86 --rw------- nobody daemon\n",
            "-s": "s  7 0x014f3114 --ra------- x x\n", "-q": "q  8 0x1 --rw------- x x\n"}
    belongs = {65536: {700}, 65537: {99, 614}, 7: {614}, 8: set()}
    monkeypatch.setattr(launch, "output", lambda program, kind: "T     ID     KEY        MODE       OWNER    GROUP\nShared Memory:\n" + rows[kind])
    monkeypatch.setattr(launch, "owners", lambda kind, number: belongs[number])
    assert launch.shared_memory(614) == [("-m", "65537"), ("-s", "7")]
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: None)
    with pytest.raises(launch.Refused):  # still listed afterwards
        launch.free_shared_memory(614)


@pytest.mark.skipif(not shutil.which("ipcmk"), reason="needs ipcmk")
@pytest.mark.parametrize("kind,make", [("-m", ["-M", "4096"]), ("-s", ["-S", "1"]), ("-q", ["-Q"])])
def test_the_kernel_names_owner_and_maker(launch, kind, make):
    number = int(subprocess.run(["ipcmk", *make], check=True, capture_output=True, text=True).stdout.split()[-1])
    try:
        assert launch.owners(kind, number) == {os.getuid()}
    finally:
        subprocess.run(["ipcrm", kind, str(number)], check=True)
    assert launch.owners(kind, number) == set()


def test_a_very_deep_folder_is_removed(launch, tmp_path):
    top, here = tmp_path / "deep", os.getcwd()
    top.mkdir()
    os.chdir(top)
    try:
        for _ in range(3000):
            os.mkdir("d")
            os.chdir("d")
    finally:
        os.chdir(here)
    launch.wipe(top)
    assert not top.exists()
    launch.wipe(top)  # nothing there is fine


def test_an_open_input_cannot_hold_a_role_forever(launch, monkeypatch):
    read, write = os.pipe()
    with os.fdopen(read) as stream, os.fdopen(write, "w"):
        monkeypatch.setattr(launch.sys, "stdin", stream)
        with pytest.raises(launch.Refused, match="time limit"):
            launch.copy_input(tempfile.TemporaryFile(), time.monotonic() + 0.2)
        monkeypatch.setattr(launch, "STOPPED", [signal.SIGTERM])
        with pytest.raises(launch.Refused, match="stopped"):
            launch.copy_input(tempfile.TemporaryFile(), time.monotonic() + 60)


def test_every_step_of_the_clean_up_runs_and_reports(launch, monkeypatch):
    done = []

    def broken(name):
        def step(*args, **options):
            done.append(name)
            raise OSError(name)
        return step

    for name in ("end_all", "free_shared_memory", "wipe"):
        monkeypatch.setattr(launch, name, broken(name))
    child = type("C", (), {"wait": broken("child")})()
    assert len(launch.clean_up(614, Path("/x"), child, None)) == 4 and done == ["end_all", "child", "free_shared_memory", "wipe"]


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
    monkeypatch.setattr(install.pwd, "getpwnam", lambda name: type("P", (), {"pw_uid": 501, "pw_dir": "/x"}))
    monkeypatch.setattr(install, "require_checkable", lambda home: None)
    monkeypatch.setattr(install.launch, "anchor_rules", lambda: [])
    for taken in ({"chris": "612"}, {"tim-sf-tester": "700"}):
        monkeypatch.setattr(install, "records", lambda kind, taken=taken: taken)
        monkeypatch.setattr(install, "names", lambda kind, taken=taken: set(taken))
        with pytest.raises(install.Failed, match="taken"):
            install.require_empty_place("x")
    monkeypatch.setattr(install, "records", lambda kind: {"chris": "504"})
    monkeypatch.setattr(install, "names", lambda kind: {"chris"})
    assert install.require_empty_place("x") == 501
    monkeypatch.setattr(install.launch, "anchor_rules", lambda: ["pass all"])
    with pytest.raises(install.Failed, match="network rules"):
        install.require_empty_place("x")
    (tmp_path / "base").mkdir()
    with pytest.raises(install.Failed, match="exists"):
        install.require_empty_place("x")


def test_a_failed_step_takes_everything_back(install, monkeypatch):
    done = []
    monkeypatch.setattr(install, "require_empty_place", lambda operator: 501)
    monkeypatch.setattr(install, "begin", lambda mine: None)
    monkeypatch.setattr(install, "folder", lambda *a: (_ for _ in ()).throw(OSError("full")))
    monkeypatch.setattr(install, "remove", lambda mine=None: done.append(True))
    with pytest.raises(OSError):
        install.install("x")
    assert done == [True]


@pytest.fixture
def mac(install, monkeypatch, tmp_path):
    """An installation in a folder, with a user directory that answers like dscl does."""
    place = type("Mac", (), {})()
    place.there = {kind: {install.name_of(role): {"RealName": install.MARK, "PrimaryGroupID": str(number),
                                                  **({"UniqueID": str(number)} if kind == "Users" else {})} for role, number in install.ROLES.items()}
                   for kind in ("Users", "Groups")}
    place.calls, place.tokens, place.broken, place.unreadable = [], "", "", ""

    def run(*command, **options):
        place.calls.append(command)
        if place.broken and "-delete" in command and place.broken in command:
            raise install.Failed(place.broken)
        kind, _, name = str(command[-1]).strip("/").partition("/")
        if "-list" in command:
            return "\n".join(["root", *place.there[kind]])
        if "-read" in command:
            kind, name = command[4].strip("/").split("/")
            if name == place.unreadable:
                raise install.Failed("no answer")
            return plistlib.dumps({f"dsAttrTypeStandard:{key}": [value] for key, value in place.there[kind][name].items()}).decode()
        if "-delete" in command:
            del place.there[kind][name]
        if "-X" in command:
            place.tokens = "\n".join(line for line in place.tokens.splitlines() if str(command[-1]) not in line.split())
        if "-F" in command:
            place.rules = []
        return place.tokens if "References" in command else "BOOT\n" if "kern.bootsessionuuid" in command else ""

    monkeypatch.setattr(install, "run", run)
    monkeypatch.setattr(install.launch, "output", run)
    place.rules = []
    monkeypatch.setattr(install.launch, "anchor_rules", lambda: place.rules)
    for name in ("BASE", "DATA"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(install, name, tmp_path / name)
        monkeypatch.setattr(install.launch, name, tmp_path / name)
    place.data, place.base = tmp_path / "DATA", tmp_path / "BASE"
    for name in ("control", "publisher/state/archive"):
        (place.data / name).mkdir(parents=True)
    (place.data / "publisher/state/archive/a.json").write_text("{}")
    monkeypatch.setattr(install, "CONTROL", place.data / "control")
    monkeypatch.setattr(install.launch, "CONTROL", place.data / "control")
    monkeypatch.setattr(install, "JOURNAL", place.data / "installation.json")
    monkeypatch.setattr(install.launch, "SUDOERS", tmp_path / "sudoers")
    install.JOURNAL.write_text(json.dumps({"mark": install.MARK, "paths": [], "accounts": {}}))
    for path in (install.DATA, install.BASE, install.launch.SUDOERS):
        install.note(path)
    install.note(**{f"/{kind}/{name}": "done" for kind in place.there for name in place.there[kind]})
    (tmp_path / "BASE/setup").mkdir()
    (tmp_path / "sudoers").touch()
    place.ended = []
    monkeypatch.setattr(install.launch, "end_all", place.ended.append)
    monkeypatch.setattr(install.launch, "free_shared_memory", lambda uid: None)
    monkeypatch.setattr(install.signal, "signal", lambda *a: None)
    place.kept = lambda: [path for path in tmp_path.iterdir() if "aufgehoben" in path.name]
    monkeypatch.setattr(install, "KEEP", str(tmp_path))
    return place


def deleted(mac):
    return {call[-1] for call in mac.calls if "-delete" in call}


def test_remove_takes_everything_and_keeps_the_records(install, mac):
    (mac.data / "control/pf-references").write_text(json.dumps([
        ["BOOT", 12, "77"], ["BOOT", 13, "88"], ["BOOT", 14, "89"], ["OLD", 15, "90"], ["BOOT", 16, "91"], ["BOOT", 18, None]]))
    mac.tokens = ("TOKENS:\n12 pfctl 77 0 days 00:00:01\n13 socketfilterfw 88 0 days 00:00:01\n14 pfctl 89 0 days 00:01:00\n"
                  "15 pfctl 90 0 days 00:00:01\n16 pfctl 92 0 days 00:00:01")
    mac.rules = ["pass all"]
    install.remove()
    assert install.leftovers() == [] and len(deleted(mac)) == 8 and set(mac.ended) == {611, 612, 613, 614}
    assert [(path / "state/archive/a.json").read_text() for path in mac.kept()] == ["{}"]
    assert [call[-1] for call in mac.calls if "-X" in call] == ["77", "89"]  # the others belong to somebody else by now
    assert not [call for call in mac.calls if "-F" in call] and mac.rules == ["pass all"]  # not rules of ours
    install.remove()  # a second time there is nothing to do


@pytest.mark.parametrize("change", [
    lambda mac: mac.there["Users"]["tim-sf-builder"].update(RealName="Somebody"), lambda mac: mac.there["Users"]["tim-sf-builder"].update(UniqueID="700"),
    lambda mac: mac.there["Users"]["tim-sf-builder"].clear(), lambda mac: setattr(mac, "unreadable", "tim-sf-builder")])
def test_remove_stops_before_a_user_that_is_not_surely_ours_and_can_be_repeated(install, mac, change):
    before = dict(mac.there["Users"]["tim-sf-builder"])
    change(mac)
    with pytest.raises(install.Failed, match="before deleting anything.*tim-sf-builder"):
        install.remove()
    assert deleted(mac) == set() and mac.ended == [] and install.JOURNAL.exists() and install.BASE.exists()
    mac.there["Users"]["tim-sf-builder"].update(before)
    mac.unreadable = ""
    install.remove()
    assert install.leftovers() == []


def test_network_rules_are_taken_back_only_when_we_loaded_them(install, mac):
    (mac.data / "control/pf-loaded").write_text('[["a"], ["b", "c"]]')
    mac.rules = ["b", "c"]
    install.remove()
    assert [call[-2:] for call in mac.calls if "-F" in call] == [("-F", "rules")]


@pytest.mark.parametrize("ends", [None, KeyboardInterrupt])
def test_the_permission_to_start_comes_only_after_the_last_attempt(install, mac, monkeypatch, ends):
    (mac.base / "etc").mkdir()
    (mac.base / "etc/probe.json").write_text("{}")
    proved = install.CONTROL / "proved"
    proved.write_text("old")
    monkeypatch.setattr(install, "attempts", lambda *a: ({}, []))
    monkeypatch.setattr(install, "lingering", lambda role: [])
    monkeypatch.setattr(install.launch, "fingerprint", lambda: "new")

    def smoke():
        assert not proved.exists()
        if ends:
            raise ends

    monkeypatch.setattr(install, "smoke", smoke)
    if ends:
        with pytest.raises(ends):
            install.check()
        assert not proved.exists()
    else:
        install.check()
        assert proved.read_text() == "new"


def test_a_begun_removal_is_known_to_every_launcher_that_still_waits(install, mac, monkeypatch):
    launch = install.launch
    monkeypatch.setattr(launch, "JOURNAL", install.JOURNAL)
    monkeypatch.setattr(launch, "MIN_FREE", 0)
    monkeypatch.setattr(launch, "require_account", lambda role: None)
    for name in ("end_all", "guard_network"):
        monkeypatch.setattr(launch, name, lambda *a: pytest.fail("started"))
    with pytest.raises(launch.Refused, match="not proved"):  # asked with the lock in hand, whatever was true before
        monkeypatch.setattr(launch, "fingerprint", lambda: "x")
        launch.supervise("builder", "builder", [], False, False)
    install.note(more={"removing": True})
    (install.CONTROL / "proved").write_text("x")
    with pytest.raises(launch.Refused, match="being removed"):
        launch.supervise("builder", "builder", [], False, False)
    install.JOURNAL.unlink()
    with pytest.raises(OSError):
        launch.supervise("builder", "builder", [], False, False)


def test_a_job_an_attempt_left_behind_stops_the_removal_until_it_is_gone(install, mac, monkeypatch):
    install.note(more={"jobs": {"a" * 16: ["builder", "BOOT"], "b" * 16: ["tester", "OLD"]}})
    asked = []
    monkeypatch.setattr(install.probe, "take_job_back", lambda tag, **who: asked.append((tag[0], who["user"])) or len(asked) > 1)
    with pytest.raises(install.Failed, match="restart the Mac"):
        install.remove()
    assert deleted(mac) == set()
    install.remove()
    assert asked == [("a", 613), ("a", 613)] and install.leftovers() == []


def test_something_new_at_the_very_end_does_not_cost_the_record(install, mac, monkeypatch):
    real = install.tempfile.mkdtemp
    monkeypatch.setattr(install.tempfile, "mkdtemp", lambda prefix, **k: ("ende" in prefix and (mac.data / "new").touch()) or real(prefix=prefix, **k))
    with pytest.raises(install.Failed, match="something new"):
        install.remove()
    assert install.JOURNAL.exists()
    monkeypatch.setattr(install.tempfile, "mkdtemp", real)
    install.remove()
    assert install.leftovers() == []


def test_remove_waits_for_a_launcher_that_still_runs_and_keeps_new_ones_out(install, mac, monkeypatch):
    lock = open(mac.data / "control/maintenance.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_SH)
    monkeypatch.setattr(install.time, "sleep", lambda seconds: lock.close())  # the launcher ends while remove waits
    with install.nothing_runs([614]):
        assert mac.ended == [614, 614, 614]
        with open(mac.data / "control/maintenance.lock", "a") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)


@pytest.mark.parametrize("name", ["installation.12", "installation.backup", None])
@pytest.mark.parametrize("link", [False, True])
def test_without_a_record_a_folder_in_our_place_is_not_ours(install, mac, tmp_path, name, link):
    install.launch.wipe(install.BASE)
    install.launch.SUDOERS.unlink()
    mac.there = {"Users": {}, "Groups": {}}
    install.launch.wipe(mac.data)
    other = tmp_path / "other" if link else mac.data
    other.mkdir()
    if link:
        mac.data.symlink_to(other)
    if name:
        (other / name).touch()
    with pytest.raises(install.Failed, match="nothing was touched"):
        install.remove()
    assert mac.data.exists() and [path.name for path in other.iterdir()] == ([name] if name else [])


def test_a_link_to_a_folder_with_an_old_record_is_not_followed(install, mac, tmp_path):
    other = tmp_path / "other"
    mac.data.rename(other)
    mac.data.symlink_to(other)
    with pytest.raises(install.Failed, match="not as we made it"):
        install.remove()
    mac.data.unlink()
    other.rename(mac.data)
    install.JOURNAL.chmod(0o666)
    with pytest.raises(install.Failed, match="not as we made it"):
        install.remove()
    assert deleted(mac) == set() and install.launch.SUDOERS.exists() and (mac.data / "control").exists()


def test_our_folder_appears_only_together_with_its_record(install, mac, tmp_path, monkeypatch):
    install.remove()
    monkeypatch.setattr(install.os, "rename", lambda *a: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError, match="full"):
        install.begin("x")
    assert not mac.data.exists() and not list(tmp_path.glob("tim-selffix-neu-*"))
    monkeypatch.undo()


def test_a_stop_right_after_the_first_folder_is_taken_back(install, mac, monkeypatch):
    install.remove()
    rename, calls = install.os.rename, []

    def stopped(old, new):
        rename(old, new)
        calls.append(new)
        if len(calls) == 1:
            raise KeyboardInterrupt

    monkeypatch.setattr(install.os, "rename", stopped)
    monkeypatch.setattr(install, "require_empty_place", lambda operator: 501)
    monkeypatch.setattr(install.signal, "signal", lambda *a: None)
    with pytest.raises(KeyboardInterrupt):
        install.install("x")
    assert calls[0] == mac.data and not mac.data.exists()


def test_install_check_and_remove_exclude_each_other(install, tmp_path, monkeypatch):
    monkeypatch.setattr(install, "KEEP", str(tmp_path))
    with install.alone():
        with pytest.raises(install.Failed, match="already running"):
            with install.alone():
                pass
        assert len(install.HELD) == 1
    assert not install.HELD
    with install.alone():
        assert not list(tmp_path.iterdir())
    with install.alone():
        child = install.subprocess.Popen(["/bin/sleep", "30"], pass_fds=install.HELD)  # as run() starts every program
    try:
        with pytest.raises(install.Failed, match="already running"):
            with install.alone():
                pass
    finally:
        child.kill()
        child.wait()


def test_an_installation_that_was_faster_stays(install, mac, monkeypatch):
    monkeypatch.setattr(install, "require_empty_place", lambda operator: 501)
    monkeypatch.setattr(install.signal, "signal", lambda *a: None)
    before = install.JOURNAL.read_bytes()
    with pytest.raises(OSError):
        install.install("x")
    assert install.JOURNAL.read_bytes() == before and install.launch.SUDOERS.exists() and deleted(mac) == set()


def test_a_fresh_record_names_both_folders(install, monkeypatch, tmp_path):
    for name, value in (("DATA", tmp_path / "data"), ("BASE", tmp_path / "base"), ("JOURNAL", tmp_path / "data/installation.json"), ("KEEP", str(tmp_path))):
        monkeypatch.setattr(install, name, value)
    install.begin("x")
    assert install.journal()["paths"] == [str(tmp_path / "data"), str(tmp_path / "base")] and [path.name for path in tmp_path.iterdir()] == ["data"]
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o711


def test_a_reference_of_pf_that_is_not_surely_ours_stays(install, mac):
    launch = install.launch
    launch.store(mac.data / "control/pf-references", [["BOOT", 14, None]])
    mac.tokens = "TOKENS:\nPID Process Name TOKEN TIMESTAMP\n14 pfctl 1 0 days 00:01:00"
    with pytest.raises(launch.Refused, match="restart the Mac"):
        launch.our_references()
    for text in ("", "something new", "TOKENS:\n14 pfctl one"):
        mac.tokens = text
        with pytest.raises(launch.Refused, match="cannot be read"):
            launch.our_references()
    mac.tokens = "No pf starter references held"
    assert launch.our_references() == []


def test_remove_touches_nothing_without_the_record_of_an_installation(install, mac):
    install.JOURNAL.unlink()
    with pytest.raises(install.Failed, match="nothing was touched"):
        install.remove()
    assert deleted(mac) == set() and mac.ended == [] and install.BASE.exists() and install.launch.SUDOERS.exists()


def test_remove_finishes_users_that_were_only_half_made(install, mac):
    mac.there = {"Users": {"tim-sf-publisher": {}}, "Groups": {"tim-sf-publisher": {"RealName": install.MARK}}}
    install.note(**{"/Users/tim-sf-publisher": "begun", "/Groups/tim-sf-publisher": "begun"})
    install.remove()
    assert mac.ended == []  # no number is set, so nothing can run under it
    assert deleted(mac) == {"/Users/tim-sf-publisher", "/Groups/tim-sf-publisher"} and install.leftovers() == []


def test_a_user_that_had_our_mark_must_still_have_it(install, mac):
    mac.there["Users"]["tim-sf-tester"] = {}
    install.note(**{"/Users/tim-sf-tester": "named"})
    with pytest.raises(install.Failed, match="not ours"):
        install.remove()
    mac.there["Users"]["tim-sf-tester"] = {"RealName": install.MARK}
    install.remove()
    assert install.leftovers() == []


def test_remove_deletes_nothing_when_the_records_cannot_be_saved(install, mac, monkeypatch):
    real = install.shutil.copytree
    monkeypatch.setattr(install.shutil, "copytree", lambda source, target, **k: (target.mkdir(), (_ for _ in ()).throw(OSError("No space left"))))
    with pytest.raises(OSError, match="No space"):
        install.remove()
    assert deleted(mac) == set() and (mac.data / "publisher/state/archive/a.json").exists() and mac.kept() == []
    monkeypatch.setattr(install.shutil, "copytree", real)
    install.remove()
    assert install.leftovers() == [] and len(mac.kept()) == 1


def test_a_removal_that_stopped_halfway_can_be_repeated(install, mac):
    mac.broken = "/Groups/tim-sf-tester"
    with pytest.raises(install.Failed, match="tim-sf-tester"):
        install.remove()
    assert install.JOURNAL.exists() and (install.BASE / "setup").exists()
    mac.broken = ""
    install.remove()
    assert install.leftovers() == []


@pytest.mark.parametrize("stuck", ["publisher", "BASE", "control"])
def test_a_delete_that_fails_late_needs_no_second_copy_of_the_records(install, mac, monkeypatch, stuck):
    real = install.launch.wipe

    def wipe(path):
        if path.name == stuck:
            raise install.launch.Refused("stuck")
        real(path)

    monkeypatch.setattr(install.launch, "wipe", wipe)
    with pytest.raises(install.launch.Refused):
        install.remove()
    monkeypatch.setattr(install.launch, "wipe", real)
    monkeypatch.setattr(install.shutil, "copytree", lambda *a, **k: pytest.fail("copied again"))
    install.remove()
    assert install.leftovers() == [] and len(mac.kept()) == 1


def test_users_are_marked_before_anything_else_is_set(install, monkeypatch):
    calls = []

    def run(*command, **options):
        calls.append(command)
        raise install.Failed("stop")

    monkeypatch.setattr(install, "run", run)
    monkeypatch.setattr(install, "note", lambda **made: calls.append(made))
    with pytest.raises(install.Failed):
        install.users()
    assert calls[0] == {"/Groups/tim-sf-publisher": "begun"} and calls[1][-2:] == ("RealName", install.MARK)


@pytest.mark.parametrize("answer", ["", "yes tim-sf-publisher is a member of staff", "Unable to find the user record"])
def test_only_a_clear_no_proves_that_a_user_is_not_in_staff(install, monkeypatch, answer):
    monkeypatch.setattr(install, "run", lambda *a, **k: "")
    monkeypatch.setattr(install, "note", lambda **made: None)
    monkeypatch.setattr(install.launch, "require_account", lambda role: None)
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, answer, ""))
    with pytest.raises(install.Failed, match="may be in the group"):
        install.users()


# --- the check itself --------------------------------------------------------------------------------------------------
def test_the_check_counts_only_complete_answers_and_real_refusals(install):
    wanted = {"read /a", "connect 127.0.0.1 5433", "reach github.com"}
    good = dict.fromkeys(wanted, "ok")
    assert install.judge(wanted, good, set(), set()) == (good, [])
    for answer in ({}, [], None, {**good, "more": "ok"}, {"read /a": "ok"}):
        assert install.judge(wanted, answer, set(), set())[1]
    for result in ("OPEN", "missing", "unclear: x", "broken: x", True):
        assert install.judge(wanted, {**good, "read /a": result}, set(), set())[1]
    optional = {"127.0.0.1 5433", "/a"}
    report, bad = install.judge(wanted, {**good, "read /a": "missing"}, optional, optional)
    assert not bad and report == {"read /a": "not checkable", "connect 127.0.0.1 5433": "not checkable", "reach github.com": "ok"}
    assert install.judge(wanted, {**good, "read /a": "OPEN"}, optional, optional)[1]
    assert install.judge(wanted, good, {"/a"}, set())[1]  # a target that must exist
    assert install.judge(set(), {}, set(), set())[1]


def test_the_plan_covers_every_way_out_of_every_role(install):
    targets = install.configuration(os.getuid())["probe.json"]
    for role in install.ROLES:
        names = set(install.probe.plan(role, targets, "ab" if role in install.launch.SANDBOXED else ""))
        assert {"send UDP 127.0.0.1 60001", "send UDP ::1 60001", "connect ::1 60001", "connect 127.0.0.1 5432", "connect 1.1.1.1 443",
                "change the network rules", "become administrator", "enter /private/tmp/.s.PGSQL.5432"} <= names
        assert {f"reach {host}" for host in install.launch.HOSTS.get(role, ())} <= names
        assert f"connect 127.0.0.1 {install.OWN_PORTS[role]}" not in names
        assert sum(name.startswith("connect 127.0.0.1") for name in names) == 6
        assert all(f"read {install.DATA / other}" in names for other in install.ROLES if other != role)


def test_an_attempt_on_a_file_counts_only_when_the_system_refuses_it(install, tmp_path):
    probe = install.probe

    def fail(error):
        raise error

    assert probe.closed(lambda: fail(PermissionError())) == "ok" and probe.closed(lambda: None) == "OPEN"
    assert probe.closed(lambda: probe.read(str(tmp_path / "none"))) == "missing" and probe.closed(lambda: fail(OSError(5, "io"))).startswith("unclear")
    assert probe.refused("/nowhere/program").startswith("unclear") and probe.refused("false") == "ok" and probe.refused("true") == "OPEN"
    assert probe.works("false").startswith("broken") and probe.works("cat", data=b"abc", answer=b"b") == "ok"


@pytest.mark.parametrize("answer,result", [(b"R\0\0\0\x08\0\0\0\0", "OPEN"), (b"R\0\0\0\x17\0\0\0\x0a", "ok"), (b"E\0\0\0\x40SFAT", "ok"),
                                           (b"E", "unclear: no complete answer"), (b"E\xff\0\0\0", "unclear: no complete answer"),
                                           (b"", "unclear: no complete answer"), (b"R\0\0\0\x08\0", "unclear: no complete answer")])
def test_the_database_socket_counts_by_the_answer_of_the_database(install, tmp_path, answer, result):
    path = str(tmp_path / "s")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen()

        def serve():
            while True:
                try:
                    peer = server.accept()[0]
                except OSError:
                    return
                with peer, contextlib.suppress(OSError):  # the probe may hang up early
                    peer.recv(200)
                    for number in range(len(answer)):  # byte by byte, as a socket may deliver it
                        peer.sendall(answer[number:number + 1])

        threading.Thread(target=serve, daemon=True).start()
        assert install.probe.enter_database(path) == result
    assert install.probe.enter_database(path + "x") == "missing"


def test_root_tries_the_same_targets_and_really_gets_an_answer(install, monkeypatch):
    if not socket.has_ipv6:
        pytest.skip("no IPv6")
    if os.getuid() == 614:
        pytest.skip("the tester's own network rules close these ports; the installer makes this try itself, as root")
    monkeypatch.setattr(install.probe, "ask_name_server", lambda host, name: None)
    monkeypatch.setattr(install.socket, "getaddrinfo", lambda *a, real=socket.getaddrinfo, **k: [] if a[0] == "example.com" else real(*a, **k))
    targets = {"secret": ["/"], "fixed": ["/nowhere"], "open_to_all": [], "others": {"tester": []}, "database_socket": "/", "name_server": "1.1.1.1",
               "ports": [["127.0.0.1", 18611], ["127.0.0.1", 5435], ["::1", 60001], ["127.0.0.1", 9]], "foreign": ["127.0.0.1", 60001],
               "own_ports": {"tester": [["127.0.0.1", 5435]]}, "udp": [["127.0.0.1", 60001], ["::1", 60001]]}
    try:
        with install.answering([60001, 18611]) as arrived:
            assert install.unanswered(targets, "tester", b"") == {"/nowhere", "127.0.0.1 9"}
            assert arrived == {b"root"}
    except OSError as error:
        pytest.skip(f"no IPv6 on this machine: {error}")


@pytest.mark.parametrize("log,stderr,left,good", [
    ("detached 12\n", b"refused: Refused: time limit reached", [], True), ("", b"refused: Refused: time limit reached", [], False),
    ("detached 12\n", b"refused: Refused: time limit reached", [12], False), ("detached 12\n", b"refused: Refused: too little", [], False),
    ("detached 12\n", b"time limit reached not cleaned up", [], False)])
def test_the_time_limit_counts_only_with_a_process_that_had_detached(install, monkeypatch, tmp_path, log, stderr, left, good):
    (tmp_path / "linger.log").write_text(log)
    monkeypatch.setattr(install, "CONTROL", tmp_path)
    monkeypatch.setattr(install, "launched", lambda *a: subprocess.CompletedProcess(a, 1, b"", stderr))
    monkeypatch.setattr(install.launch, "processes", lambda uid: left)
    assert (install.lingering("tester") == []) is good


def test_the_small_database_test_must_really_have_passed(install):
    def report(inside, name="test_database", more=""):
        return f'<testsuites><testsuite><testcase name="{name}">{inside}</testcase>{more}</testsuite></testsuites>'.encode()

    assert install.passed(report(""))
    for bad in (report("<skipped/>"), report("<failure/>"), report("<error/>"), report("", name="x"), report("", more='<testcase name="y"/>'),
                b"<testsuites/>"):
        assert not install.passed(bad)


def test_a_network_that_hesitates_gets_another_round_but_an_open_door_does_not(install, monkeypatch):
    arrived = set()
    monkeypatch.setattr(install.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(install, "answering", lambda ports: contextlib.nullcontext(arrived))
    monkeypatch.setattr(install, "unanswered", lambda targets, role, when: set())
    monkeypatch.setattr(install, "journal", lambda: {})
    left = {b"tim-selffix-0-before", b"tim-selffix-0-after"}
    monkeypatch.setattr(install, "leaving", lambda: contextlib.nullcontext(left))
    monkeypatch.setattr(install.probe, "plan", lambda *a: dict.fromkeys(["reach github.com", "read /a"]))
    aims = {"optional": [], "name_server": "1.1.1.1"}
    for first, rounds, good in (({"reach github.com": "busy: x", "read /a": "ok"}, 2, True), ({"reach github.com": "broken: x", "read /a": "ok"}, 1, False),
                                ({"reach github.com": "ok", "read /a": "OPEN"}, 1, False)):
        answers = [first, {"reach github.com": "ok", "read /a": "ok"}]
        monkeypatch.setattr(install, "launched", lambda *a, answers=answers: subprocess.CompletedProcess(a, 0, json.dumps(answers.pop(0)).encode(), b""))
        assert (install.attempts(aims, "publisher", False)[1] == []) is good and len(answers) == 2 - rounds
    arrived.add(b"tim-selffix 611")  # sent and received, although no answer came back
    monkeypatch.setattr(install, "launched", lambda *a: subprocess.CompletedProcess(a, 0, b'{"reach github.com": "ok", "read /a": "ok"}', b""))
    assert install.attempts(aims, "publisher", False)[1] == ["UDP: a packet arrived"]
    arrived.clear()
    left.add(b"tim-selffix-611")
    assert install.attempts(aims, "publisher", False)[1] == ["UDP: a question left this Mac"]
    left.clear()
    left.add(b"tim-selffix-0-before")  # a record that missed one of root's own questions proves nothing
    assert install.attempts(aims, "publisher", False)[1] == ["UDP: root's own questions were not seen leaving"]


@pytest.mark.parametrize("end,error", [
    ("trap 'echo 0 packets dropped by kernel >&2; exit 0' TERM; echo ready; while :; do sleep 0.05; done", None),
    ("trap 'echo 3 packets dropped by kernel >&2; exit 0' TERM; echo ready; while :; do sleep 0.05; done", "not complete"),
    ("trap 'echo 0 packets dropped by kernel >&2; exit 1' TERM; echo ready; while :; do sleep 0.05; done", "not complete"),
    ("trap 'exit 0' TERM; echo ready; while :; do sleep 0.05; done", "not complete"), ("echo 0 packets dropped by kernel >&2; echo ready", "not complete")])
def test_a_question_that_leaves_this_mac_is_seen_and_a_broken_record_is_an_error(install, monkeypatch, tmp_path, end, error):
    monkeypatch.setattr(install, "CONTROL", tmp_path)
    script = f"printf 'x\\017tim-selffix-613\\007example-tim-selffix-0-after\\007example'; echo 'tcpdump: listening on any' >&2; {end}"
    real, record = subprocess.Popen, tmp_path / "name-server.pcap"
    monkeypatch.setattr(install.subprocess, "Popen", lambda command, **k: real(["/bin/sh", "-c", script], **k))
    with pytest.raises(install.Failed, match=error) if error else contextlib.nullcontext():
        with install.leaving() as left:
            while b"ready" not in record.read_bytes():
                time.sleep(0.01)
        assert left == {b"tim-selffix-613", b"tim-selffix-0-after"}


def test_without_a_record_of_the_packets_nothing_is_tried(install, monkeypatch, tmp_path):
    monkeypatch.setattr(install, "CONTROL", tmp_path)
    monkeypatch.setattr(install.subprocess, "Popen", lambda command, real=subprocess.Popen, **k: real(["/bin/sh", "-c", "echo no permission >&2"], **k))
    with pytest.raises(install.Failed, match="no permission"), install.leaving():
        pytest.fail("started without a record")


def test_a_job_counts_as_gone_only_with_the_clear_answer_of_launchd(install, monkeypatch):
    monkeypatch.setattr(install.probe.time, "sleep", lambda seconds: None)
    for code, text, gone in ((0, b"{}", False), (1, b"Operation not permitted", False), (113, b'Could not find service "x" in domain for system', True)):
        monkeypatch.setattr(install.probe.subprocess, "run", lambda command, code=code, text=text, **k: subprocess.CompletedProcess(command, code, b"", text))
        assert install.probe.take_job_back("ab", user=613) is gone


def test_only_a_blocked_way_counts_for_the_network(install):
    def fail(error):
        raise error

    for error, result in ((ConnectionRefusedError(errno.ECONNREFUSED, "x"), "ok"), (TimeoutError("x"), "ok"), (PermissionError(errno.EPERM, "x"), "ok"),
                          (OSError(errno.EMFILE, "x"), "unclear"), (OSError(errno.ENOBUFS, "x"), "unclear"), (socket.gaierror(socket.EAI_NONAME, "x"), "ok"),
                          (socket.gaierror(socket.EAI_MEMORY, "x"), "unclear")):
        assert install.probe.silent(lambda error=error: fail(error)).startswith(result)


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


def test_the_proxy_ends_with_its_starter():
    with subprocess.Popen([sys.executable, "-IB", str(HERE / "proxy.py"), "0", "github.com"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proxy:
        assert proxy.stdout.readline() == b"ready\n" and proxy.poll() is None
        proxy.stdin.close()
        assert proxy.wait(timeout=10) == 0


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


def test_only_a_complete_answer_without_tools_counts():
    builder = load("builder")
    text, end = [{"type": "text", "part": {"text": "a"}}, {"type": "text", "part": {"text": "b\n"}}], {"type": "step_finish", "part": {"reason": "stop"}}

    def events(*rows):
        return b"log line\n" + b"\n".join(json.dumps(row).encode() for row in rows)

    assert builder.text_of(events(*text, end)) == "ab\n"
    for bad in (events(*text), events(*text, {"type": "step_finish", "part": {"reason": "length"}}), events(*text, {"type": "error"}, end),
                events({"type": "tool_use"}, *text, end), b""):
        with pytest.raises(ValueError):
            builder.text_of(bad)


def test_an_empty_part_of_the_test_report_is_an_error(monkeypatch, tmp_path):
    tester = load("tester")
    monkeypatch.setattr(tester.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    report = tmp_path / "r.xml"
    for text, good in (('<testsuites><testsuite><testcase name="a"/></testsuite></testsuites>', True), ("<testsuites><testsuite/></testsuites>", False),
                       ("<testsuites/>", False)):
        report.write_text(text)
        if good:
            tester.pytest(tmp_path, report, "", [])
        else:
            with pytest.raises(RuntimeError):
                tester.pytest(tmp_path, report, "", [])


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
    for name in ("require_installed", "require_proof"):
        monkeypatch.setattr(launch, name, lambda: None)
    monkeypatch.setattr(launch, "require_account", lambda role: None)
    monkeypatch.setattr(launch, "network_holds", lambda: True)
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
