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
    """Exactly one block of each kind."""
    found = re.findall(rf"^<<<{nonce} (FIX|TEST)\n(.*?)^{nonce}>>>$", answer.replace("\r\n", "\n"), re.M | re.S)
    parts = dict(found)
    if len(found) != 2 or set(parts) != {"FIX", "TEST"}:
        raise ValueError("the model did not answer in the asked form")
    return {"fix": parts["FIX"], "test": parts["TEST"]}


def ask(question: str) -> str:
    """One answer of the model named in etc/builder.json through opencode, whose settings forbid every tool."""
    config = json.loads((BASE / "etc/builder.json").read_text(encoding="utf-8"))
    empty = Path(os.environ["TMPDIR"]) / "empty"
    empty.mkdir()
    env = {**os.environ, "OPENCODE_CONFIG": str(BASE / "etc/opencode.json"), "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_FFF": "1"}
    events = subprocess.run([BASE / "opencode/bin/opencode", "run", "--pure", "--format", "json", "-m", config["model"]], input=question.encode(),
                            cwd=empty, env=env, stdout=subprocess.PIPE, check=True, timeout=840).stdout
    if len(events) > MAX_ANSWER:
        raise ValueError("the answer is too long")
    rows = [json.loads(line) for line in events.splitlines() if line.startswith(b"{")]
    if any(row.get("type") == "tool_use" for row in rows):
        raise ValueError("the model used a tool")
    return "\n".join(row["part"]["text"] for row in rows if row.get("type") == "text")


def main() -> int:
    request = json.loads(sys.stdin.buffer.read(3_000_000))
    if set(request) != FIELDS or not all(isinstance(value, str) for value in request.values()):
        raise ValueError("request is malformed")
    nonce = secrets.token_hex(8)
    print(json.dumps(split(ask(TASK.format(nonce=nonce, **request)), nonce)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
