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



class _S41LockedLoader:
    """Loader of the frozen module that hands ``runpy`` the locked module instead of the frozen source.

    ``python -m <module>`` and ``runpy.run_module`` do not use the imported module: they ask its loader for the code
    and run that afresh, unlocked. They find the loader through the module already imported here, so this one
    answers with a few lines that call the locked ``main``. Everything else is passed on to the real loader."""

    def __init__(self, loader) -> None:
        self._loader = loader

    def __getattr__(self, name):
        return getattr(self._loader, name)

    def get_code(self, fullname):
        return compile("import sys\nfrom src.research_lab.forward import gamma_callwall as _locked\n"
                       "if __name__ == '__main__':\n    raise SystemExit(_locked.main(sys.argv[1:]))\n"
                       "globals().update({k: v for k, v in vars(_locked).items() if not k.startswith('__')})\n",
                       f"<S41 locked: {fullname}>", "exec")


_s41.__spec__.loader = _S41LockedLoader(_s41.__spec__.loader)
