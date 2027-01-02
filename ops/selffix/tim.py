"""Starts one of TIM's self-fix programs from the installed, root-owned copy. Python's isolated mode needs the path named here."""
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tim"))
name = sys.argv[1]
if name not in {"self_fix_loop", "self_fix_review", "self_fix_resolve"}:
    sys.exit("unknown program")
del sys.argv[1]
runpy.run_module(f"scripts.{name}", run_name="__main__", alter_sys=True)
