"""Forward observation of frozen study candidates on live public data (paper only, no orders)."""

import sys as _sys

from src.research_lab.forward import gamma_callwall as _s41

# S41 is NOT VALIDATED (docs/research_lab/studien/S41_STATUS_NICHT_VALIDIERT.md): it measured the call gamma wall, not
# the registered call open interest wall. The frozen study file stays byte for byte as registered, so the lock sits
# here: whatever the frozen rule computes is kept as ``verdict_frozen_rule`` and the verdict itself says so.
S41_NOT_VALIDATED = "NICHT_VALIDIERT"
_s41_frozen_summarize = _s41.summarize


def _s41_summarize(*args, **kwargs) -> dict:
    result = _s41_frozen_summarize(*args, **kwargs)
    return {**result, "verdict_frozen_rule": result["verdict"], "verdict": S41_NOT_VALIDATED,
            "note": "S41 misst nicht das registrierte Merkmal; kein Ergebnis ist ein Beleg (S41_STATUS_NICHT_VALIDIERT.md)"}


_s41.summarize = _s41_summarize

_S41_MODULE = "src.research_lab.forward.gamma_callwall"
_argv = list(getattr(_sys, "orig_argv", ()))
_at = next((i for i, word in enumerate(_argv[1:], 1)  # "-m mod", "-mmod", "-Bm mod", "-Bmmod", after any options
            if word == _S41_MODULE or (word.startswith("-") and word.endswith("m" + _S41_MODULE))), None)
if _at is not None and _sys.argv[:1] == ["-m"]:
    # ``python -m`` (with whatever interpreter options before it) would run the frozen file again as a fresh,
    # unlocked module: run the locked one instead.
    raise SystemExit(_s41.main(_argv[_at + 1:]))
