"""Asks one language model for a repair and prints it as JSON. Runs as `builder`, in its sandbox.

The model gets text and gives text: no command line, no files, no tools. Its answer is only split here, never executed.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
FIELDS = {"description", "expected_error", "file", "base", "source", "test_file"}
MAX_ANSWER = 2_000_000
TASK = """Du behebst genau einen kleinen Fehler in TIM (Python 3.13). Ändere nur die eine Datei und schreibe eine neue Testdatei.

Regeln für die Behebung: kleinste richtige Änderung an der Ursache; alles andere bleibt Zeichen für Zeichen gleich; keine Prüfung, Grenze oder
Fehlermeldung wird schwächer; kein Sonderfall für die Testwerte.
Regeln für die Testdatei `{test_file}`: nur ein Docstring, Importe, einfache Konstanten und Funktionen; keine Klassen, keine Fixtures außer
monkeypatch und tmp_path, keine anderen Dekoratoren als pytest.mark.parametrize mit festen Werten, keine Typangaben, kein Netz, keine anderen
Testdateien. Mindestens ein Test scheitert ohne die Behebung mit {expected_error}, mindestens ein Gutfall besteht auch ohne sie.

Antworte nur mit den zwei vollständigen Dateien, jede zwischen ihren Marken, ohne Code-Zäune:
<<<{nonce} FIX
(vollständiger neuer Inhalt von {file})
{nonce}>>>
<<<{nonce} TEST
(vollständiger Inhalt von {test_file})
{nonce}>>>

Fehlerbeschreibung:
{description}

Heutiger Inhalt von {file}:
{source}
"""


def split(answer: str, nonce: str) -> dict[str, str]:
    """Exactly one block of each kind. A sentence around them is dropped; the nonce keeps it from looking like a block."""
    found = re.findall(rf"^<<<{nonce} (FIX|TEST)\n(.*?)^{nonce}>>>$", answer.replace("\r\n", "\n"), re.M | re.S)
    parts = dict(found)
    if len(found) != 2 or set(parts) != {"FIX", "TEST"}:
        raise ValueError("the model did not answer in the asked form")
    return {"fix": parts["FIX"], "test": parts["TEST"]}


def text_of(events: bytes) -> str:
    """The text of one complete answer. Errors, tools and an answer that was cut off count as no answer."""
    rows = [json.loads(line) for line in events.splitlines() if line.startswith(b"{")]
    kinds = {row.get("type") for row in rows}
    if kinds & {"tool_use", "error"}:
        raise ValueError("the model used a tool or reported an error")
    ends = [row["part"].get("reason") for row in rows if row.get("type") == "step_finish"]
    if not ends or ends[-1] != "stop":
        raise ValueError("the answer is not complete")
    return "".join(row["part"]["text"] for row in rows if row.get("type") == "text")


def ask(question: str) -> str:
    """One answer of the model named in etc/builder.json through opencode, whose settings forbid every tool. launch.py limits the time."""
    config = json.loads((BASE / "etc/builder.json").read_text(encoding="utf-8"))
    empty = Path(os.environ["TMPDIR"]) / "empty"
    empty.mkdir()
    env = {**os.environ, "OPENCODE_CONFIG": str(BASE / "etc/opencode.json"), "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_FFF": "1"}
    with tempfile.TemporaryFile() as source:
        source.write(question.encode())
        source.seek(0)
        with subprocess.Popen([BASE / "opencode/bin/opencode", "run", "--pure", "--format", "json", "-m", config["model"]], stdin=source,
                              cwd=empty, env=env, stdout=subprocess.PIPE) as process:
            assert process.stdout
            events = process.stdout.read(MAX_ANSWER + 1)
            if len(events) > MAX_ANSWER:
                process.kill()
                raise ValueError("the answer is too long")
        if process.returncode:
            raise ValueError("the model gave no answer")
    return text_of(events)


def main() -> int:
    request = json.loads(sys.stdin.buffer.read(3_000_000))
    if set(request) != FIELDS or not all(isinstance(value, str) for value in request.values()):
        raise ValueError("request is malformed")
    nonce = secrets.token_hex(8)
    print(json.dumps(split(ask(TASK.format(nonce=nonce, **request)), nonce)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
