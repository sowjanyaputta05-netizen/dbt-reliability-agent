"""Optional dbt compile/test validation.

If the operator points ``DBT_PROJECT_DIR`` at a real dbt project we can:

  1. Write the proposed SQL to the model's file in a *copy* of the project
     (we never mutate the real source — that's the PR's job).
  2. Run ``dbt compile --select <model>`` to confirm it parses.
  3. Run ``dbt test --select <model>`` to confirm tests still pass.

The runner is intentionally tolerant: missing dbt, missing project dir, or
non-zero exits are reported back to the caller, never raised. The API and
demo work fine without dbt installed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class DbtRunResult:
    ran: bool
    ok: Optional[bool]
    stdout: str
    stderr: str
    command: str

    def to_dict(self) -> dict:
        return {
            "ran": self.ran,
            "ok": self.ok,
            "command": self.command,
            "stdout_tail": self.stdout[-2000:],
            "stderr_tail": self.stderr[-2000:],
        }


def _dbt_available() -> bool:
    return shutil.which("dbt") is not None


def _project_dir() -> Optional[Path]:
    p = os.getenv("DBT_PROJECT_DIR")
    if not p:
        return None
    path = Path(p).expanduser()
    return path if path.exists() else None


def _profiles_args() -> list[str]:
    p = os.getenv("DBT_PROFILES_DIR")
    return ["--profiles-dir", p] if p else []


def _run_dbt(args: list[str], cwd: Path) -> DbtRunResult:
    cmd = ["dbt", *args, *_profiles_args()]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=300,
        )
        return DbtRunResult(
            ran=True,
            ok=(proc.returncode == 0),
            stdout=proc.stdout,
            stderr=proc.stderr,
            command=" ".join(cmd),
        )
    except FileNotFoundError as exc:
        return DbtRunResult(
            ran=False, ok=None, stdout="", stderr=str(exc),
            command=" ".join(cmd),
        )
    except subprocess.TimeoutExpired as exc:
        return DbtRunResult(
            ran=True, ok=False,
            stdout=(exc.stdout or b"").decode(errors="ignore") if exc.stdout else "",
            stderr="timeout",
            command=" ".join(cmd),
        )


def compile_and_test_patch(
    *,
    model_name: str,
    target_path: str,
    proposed_sql: str,
) -> dict:
    """Apply the patch to a sandbox copy of the dbt project and run
    ``dbt compile`` + ``dbt test`` against the affected model.

    Returns a dict with ``compile`` and ``test`` keys (each a ``DbtRunResult``
    serialised). All callers can survive the project-dir-missing case.
    """
    project = _project_dir()
    if project is None or not _dbt_available():
        skipped = DbtRunResult(
            ran=False, ok=None, stdout="", stderr="dbt not available or DBT_PROJECT_DIR unset",
            command="(skipped)",
        )
        return {"compile": skipped.to_dict(), "test": skipped.to_dict()}

    with tempfile.TemporaryDirectory() as tmp:
        sandbox = Path(tmp) / project.name
        shutil.copytree(project, sandbox)
        # Apply patch to the sandbox copy.
        target = sandbox / target_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(proposed_sql)

        compile_res = _run_dbt(["compile", "--select", model_name], cwd=sandbox)
        test_res = _run_dbt(["test", "--select", model_name], cwd=sandbox)
        return {"compile": compile_res.to_dict(), "test": test_res.to_dict()}
