"""Runs TIM's tests on a source tree from standard input and prints the JUnit report. Runs as `tester`, in its sandbox.

Same tools as .github/workflows/ci.yml: Python 3.13, the packages of tester-requirements.txt and a fresh PostgreSQL that
exists only for this run. Without an argument the whole suite runs, otherwise just the one named file.
"""
from __future__ import annotations

import io
import os
import secrets
import subprocess
import sys
import tarfile
import time
import xml.etree.ElementTree as ElementTree
from pathlib import Path

WORKERS = "2"
PORT = 5435


def start_database(work: Path, binaries: Path) -> tuple[subprocess.Popen[bytes], str]:
    password, data, note = secrets.token_hex(16), work / "database", work / "tmp/password"
    note.write_text(password, encoding="utf-8")
    subprocess.run([binaries / "initdb", "-D", data, "-U", "tim", "-E", "UTF8", "--locale=C", "--auth=scram-sha-256", f"--pwfile={note}",
                    "--no-sync"], check=True, stdout=sys.stderr, timeout=300)
    note.unlink()
    settings = {"listen_addresses": "127.0.0.1", "port": str(PORT), "unix_socket_directories": "", "fsync": "off", "max_connections": "60"}
    server = subprocess.Popen([binaries / "postgres", "-D", data, *(part for item in settings.items() for part in ("-c", "=".join(item)))],
                              stdin=subprocess.DEVNULL, stdout=sys.stderr)
    env = {**os.environ, "PGPASSWORD": password}
    deadline = time.monotonic() + 60
    while subprocess.run([binaries / "createdb", "-h", "127.0.0.1", "-p", str(PORT), "-U", "tim", "tim_test"], env=env,
                         stdout=sys.stderr).returncode:
        if server.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("the test database did not start")
        time.sleep(0.5)
    return server, f"postgresql://tim:{password}@127.0.0.1:{PORT}/tim_test"


def unpack(data: bytes, stand: Path) -> None:
    """The plain tree, as a repository of its own because some tests list the tracked files."""
    stand.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        archive.extractall(stand, filter="data")
    who = ["-c", "user.name=tester", "-c", "user.email=tester@localhost", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q", "-b", "platform-main"], ["add", "-A", "-f"], [*who, "commit", "-q", "-m", "stand"]):
        subprocess.run(["git", *command], cwd=stand, check=True, stdout=sys.stderr, timeout=300)


def pytest(stand: Path, report: Path, url: str, arguments: list[str]) -> ElementTree.Element:
    env = {**os.environ, "TIM_RUNTIME_ENV": "test", "TIM_ALLOW_DATABASE_URL_ENV_FOR_TESTS": "true", "TIM_DATABASE_SECRET_PROVIDER": "url-env",
           "TIM_DURABLE_TEST_DATABASE_URL": url}
    ended = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *arguments], cwd=stand, env=env,
                           stdin=subprocess.DEVNULL, stdout=sys.stderr).returncode
    if ended not in {0, 1}:  # 1: some tests failed, which the report shows
        raise RuntimeError(f"pytest ended with {ended}")
    root = ElementTree.parse(report).getroot()
    suites = list(root.iter("testsuite"))
    if not suites or any(not list(suite.iter("testcase")) for suite in suites):  # an empty part would vanish in the joined report
        raise RuntimeError("a part of the tests is missing in the report")
    return root


def main(argv: list[str]) -> int:
    work = Path(os.environ["TMPDIR"]).parent
    unpack(sys.stdin.buffer.read(), work / "stand")
    server, url = start_database(work, Path(os.environ.get("TIM_POSTGRES_BIN", "/Library/PostgreSQL/18/bin")))
    try:
        runs = [argv] if argv else [["tests/", "-m", "not local_env and not serial", "-n", WORKERS, "--dist", "loadgroup"],
                                    ["tests/", "-m", "not local_env and serial"]]
        joined = ElementTree.Element("testsuites")
        for number, arguments in enumerate(runs):
            joined.extend(pytest(work / "stand", work / f"report-{number}.xml", url, arguments).iter("testsuite"))
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
    sys.stdout.buffer.write(ElementTree.tostring(joined, encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
