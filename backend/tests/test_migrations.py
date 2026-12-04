"""Alembic migrations build exactly the schema the models declare (no drift), and downgrade cleanly."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _alembic(*args: str, url: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": url}
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)


def test_upgrade_check_downgrade_roundtrip():
    url = os.getenv("TEST_MIGRATION_URL") or f"sqlite:///{tempfile.mkdtemp()}/mig.db"
    up = _alembic("upgrade", "head", url=url)
    assert up.returncode == 0, up.stderr
    chk = _alembic("check", url=url)
    assert chk.returncode == 0 and "No new upgrade operations detected" in (chk.stdout + chk.stderr), chk.stdout + chk.stderr
    down = _alembic("downgrade", "base", url=url)
    assert down.returncode == 0, down.stderr
    again = _alembic("upgrade", "head", url=url)
    assert again.returncode == 0, again.stderr
