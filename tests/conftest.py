import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture
def sh(tmp_path):
    """Run a script with `myshell -c` inside a temp folder; returns (stdout, stderr, exit code)."""
    def run(script, stdin=None):
        env = {**os.environ, "PYTHONPATH": str(ROOT), "HOME": str(tmp_path)}
        p = subprocess.run([sys.executable, "-m", "myshell", "-c", script], cwd=tmp_path, env=env,
                           capture_output=True, text=True, timeout=20, input=stdin)
        return p.stdout, p.stderr, p.returncode
    run.path = tmp_path
    return run
