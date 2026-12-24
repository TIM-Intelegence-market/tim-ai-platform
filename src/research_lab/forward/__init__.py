"""Forward observation of frozen study candidates on live public data (paper only, no orders)."""

import sys as _sys

# S41 is NOT VALIDATED (docs/research_lab/studien/S41_STATUS_NICHT_VALIDIERT.md): it measured the call gamma wall, not
# the registered call open interest wall. The rules of the frozen study file stay as registered, so the lock sits
# in how the module is loaded (and, since 24.12.2026, the file calls it itself when it is run directly): whatever the frozen rule computes is kept as ``verdict_frozen_rule`` and the verdict
# itself says so. The lock is put on after every execution of the module (import, ``importlib.reload``), and
# ``python -m`` / ``runpy``, which run a module's code afresh, are handed a few lines that call the locked module.
S41_NOT_VALIDATED = "NICHT_VALIDIERT"
_S41_MODULE = "src.research_lab.forward.gamma_callwall"


def _s41_lock(module) -> None:
    _s41_lock_globals(vars(module))


def _s41_lock_globals(namespace: dict) -> None:
    """Puts the lock on a namespace the frozen file was executed in (the file calls this when run directly)."""
    frozen = namespace["summarize"]

    def summarize(*args, **kwargs) -> dict:
        result = frozen(*args, **kwargs)
        return {**result, "verdict_frozen_rule": result["verdict"], "verdict": S41_NOT_VALIDATED,
                "note": "S41 misst nicht das registrierte Merkmal; kein Ergebnis ist ein Beleg (S41_STATUS_NICHT_VALIDIERT.md)"}

    namespace["summarize"] = summarize


class _S41Loader:
    def __init__(self, loader) -> None:
        self._loader = loader

    def __getattr__(self, name):
        return getattr(self._loader, name)

    def create_module(self, spec):
        return self._loader.create_module(spec)

    def exec_module(self, module) -> None:
        self._loader.exec_module(module)
        _s41_lock(module)

    def get_code(self, fullname):
        return compile("import sys\nfrom src.research_lab.forward import gamma_callwall as _locked\n"
                       "if __name__ == '__main__':\n    raise SystemExit(_locked.main(sys.argv[1:]))\n"
                       "globals().update({k: v for k, v in vars(_locked).items() if not k.startswith('__')})\n",
                       f"<S41 locked: {fullname}>", "exec")


class _S41Finder:
    """First in ``sys.meta_path``: finds the frozen module like every other finder would and wraps its loader."""

    def find_spec(self, name, path=None, target=None):
        if name != _S41_MODULE:
            return None
        for finder in _sys.meta_path:
            find = None if type(finder).__name__ == "_S41Finder" else getattr(finder, "find_spec", None)
            spec = find(name, path, target) if find else None
            if spec is not None and spec.loader is not None:
                spec.loader = _S41Loader(spec.loader)
                return spec
        return None


# A reload of this package defines the classes anew: finders and loaders of the earlier definition are recognised by
# their name, the old finder is replaced (two of them would wrap each other's loader).
_sys.meta_path[:] = [finder for finder in _sys.meta_path if type(finder).__name__ != "_S41Finder"]
_sys.meta_path.insert(0, _S41Finder())
if _S41_MODULE in _sys.modules and type(getattr(_sys.modules[_S41_MODULE].__spec__, "loader", None)).__name__ != "_S41Loader":
    del _sys.modules[_S41_MODULE]  # imported before the lock existed: load it again, locked
from src.research_lab.forward import gamma_callwall as _s41  # noqa: E402,F401
