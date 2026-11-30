"""Tests for scripts/hook-python.sh — picks the Python the pre-push hook runs ruff and pytest with.

The hook must not run its Python checks with whatever Python is first on PATH: on a
machine with a shared Home Assistant environment there, that Python has no
aioesphomeapi and the suite dies at conftest import.
"""

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "hook-python.sh"


def _clean_env(path: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.pop("VIRTUAL_ENV", None)
    env["PATH"] = path
    return env


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=_clean_env(os.environ["PATH"]))


def _init_repo(path: Path) -> Path:
    path.mkdir()
    _git("init", "-q", "-b", "main", cwd=path)
    _git("config", "user.email", "t@test", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    _git("commit", "-q", "--allow-empty", "-m", "initial", cwd=path)
    return path


def _fake_python(bin_dir: Path, name: str, *, has_esphome: bool) -> Path:
    """A stand-in interpreter: `-c "import aioesphomeapi"` succeeds or fails."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe = bin_dir / name
    exe.write_text(f"#!/bin/sh\nexit {0 if has_esphome else 1}\n")
    exe.chmod(0o755)
    return exe


def _run(cwd: Path, path: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=cwd,
        env=_clean_env(path),
        capture_output=True,
        text=True,
    )


def _system_path() -> str:
    return "/usr/bin:/bin"


def test_uses_the_checkout_venv(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    venv_python = _fake_python(repo / ".venv" / "bin", "python", has_esphome=True)
    _fake_python(tmp_path / "shared", "python3", has_esphome=True)

    result = _run(repo, f"{tmp_path / 'shared'}:{_system_path()}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(venv_python)


def test_linked_worktree_falls_back_to_the_main_checkout_venv(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    venv_python = _fake_python(repo / ".venv" / "bin", "python", has_esphome=True)
    worktree = tmp_path / "worktrees" / "feature"
    _git("worktree", "add", "-q", "-b", "feature", str(worktree), cwd=repo)
    _fake_python(tmp_path / "shared", "python3", has_esphome=True)

    result = _run(worktree, f"{tmp_path / 'shared'}:{_system_path()}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(venv_python)


def test_linked_worktree_prefers_its_own_venv(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _fake_python(repo / ".venv" / "bin", "python", has_esphome=True)
    worktree = tmp_path / "worktrees" / "feature"
    _git("worktree", "add", "-q", "-b", "feature", str(worktree), cwd=repo)
    own_python = _fake_python(worktree / ".venv" / "bin", "python", has_esphome=True)

    result = _run(worktree, _system_path())

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(own_python)


def test_without_a_venv_uses_python3_on_path(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    path_python = _fake_python(tmp_path / "shared", "python3", has_esphome=True)

    result = _run(repo, f"{tmp_path / 'shared'}:{_system_path()}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(path_python)


def test_refuses_a_python_without_aioesphomeapi(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    path_python = _fake_python(tmp_path / "shared", "python3", has_esphome=False)

    result = _run(repo, f"{tmp_path / 'shared'}:{_system_path()}")

    assert result.returncode != 0
    assert result.stdout == ""
    assert str(path_python) in result.stderr
    assert "aioesphomeapi" in result.stderr
    assert "docs/developers/contributing.md" in result.stderr


def test_a_venv_without_aioesphomeapi_is_refused_not_skipped(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    venv_python = _fake_python(repo / ".venv" / "bin", "python", has_esphome=False)
    _fake_python(tmp_path / "shared", "python3", has_esphome=True)

    result = _run(repo, f"{tmp_path / 'shared'}:{_system_path()}")

    assert result.returncode != 0
    assert str(venv_python) in result.stderr
