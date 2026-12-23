"""Push drive logs to a dedicated drive-logs branch without dirtying main.

The laptop updater skips updates when the program folder has local edits.
Logs therefore stay gitignored on main and are committed only in a separate
worktree / clone checked out to ``drive-logs``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Callable, Optional

from obd.paths import data_dir
from obd.vin import profile_slug

BRANCH = "drive-logs"
Runner = Callable[..., subprocess.CompletedProcess]


class GitLogError(Exception):
    pass


def default_worktree() -> str:
    return os.path.join(os.path.expanduser("~"), "OBD-Scan-drive-logs")


def _git_env() -> dict:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_ASKPASS", "echo")
    return env


def _run(runner: Runner, args: list[str], cwd: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    try:
        kwargs = {
            "cwd": cwd,
            "capture_output": True,
            "text": True,
            "timeout": timeout,
        }
        if runner is subprocess.run:
            kwargs["env"] = _git_env()
        return runner(args, **kwargs)
    except FileNotFoundError as exc:
        raise GitLogError("Git is not installed. The OBD Scan installer can add Git.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitLogError("Git timed out. Check the network and try again.") from exc


def _ok(result: subprocess.CompletedProcess, action: str) -> str:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
        raise GitLogError(f"{action} failed. {detail}")
    return (result.stdout or "").strip()


def _commit_args(message: str) -> list[str]:
    return [
        "git",
        "-c", "user.name=OBD Scan",
        "-c", "user.email=obd-scan@local",
        "commit",
        "-m",
        message,
    ]


def github_url(remote: str, branch: str = BRANCH) -> str:
    text = (remote or "").strip()
    if text.endswith(".git"):
        text = text[:-4]
    if text.startswith("git@github.com:"):
        text = "https://github.com/" + text.split(":", 1)[1]
    if text.startswith("https://github.com/"):
        return f"{text}/tree/{branch}"
    return text


def push_logs(
    paths: list[str],
    *,
    note: str = "",
    repo: Optional[str] = None,
    worktree: Optional[str] = None,
    runner: Optional[Runner] = None,
) -> dict:
    """Copy logs into the drive-logs worktree, commit, and push.

    ``main`` is never checked out or committed here.
    """
    runner = runner or subprocess.run
    repo = repo or data_dir()
    worktree = worktree or default_worktree()
    files = [path for path in paths if path and os.path.exists(path)]
    if not files:
        raise GitLogError("Choose at least one saved drive log.")

    remote = _ok(_run(runner, ["git", "remote", "get-url", "origin"], repo), "Reading the GitHub remote")
    if not remote:
        raise GitLogError("This copy of OBD Scan has no GitHub remote.")

    os.makedirs(worktree, exist_ok=True)
    git_dir = os.path.join(worktree, ".git")
    if not os.path.exists(git_dir):
        if os.listdir(worktree):
            raise GitLogError(f"{worktree} is not empty and is not the drive-logs worktree.")
        clone = _run(runner, ["git", "clone", "--branch", BRANCH, "--single-branch", remote, worktree], repo, timeout=60)
        if clone.returncode != 0:
            detail = (clone.stderr or clone.stdout or "").strip()
            if "Authentication" in detail or "403" in detail or "could not read Username" in detail:
                raise GitLogError("GitHub refused the clone. Sign in to Git on this laptop, then try again.")
            if "Could not resolve host" in detail or "unable to access" in detail:
                raise GitLogError("No network path to GitHub. Connect to Wi-Fi and try again.")
            # First push: make an orphan branch in a fresh clone of main, then
            # replace its contents with logs only.
            if os.path.exists(worktree):
                shutil.rmtree(worktree, ignore_errors=True)
            _ok(_run(runner, ["git", "clone", remote, worktree], repo, timeout=60), "Cloning the repository")
            _ok(_run(runner, ["git", "checkout", "--orphan", BRANCH], worktree), "Creating the drive-logs branch")
            _run(runner, ["git", "rm", "-rf", "."], worktree)
            readme = os.path.join(worktree, "README.md")
            with open(readme, "w", encoding="utf-8") as handle:
                handle.write("Drive logs pushed from OBD Scan. This branch is not used by the laptop updater.\n")
            _ok(_run(runner, ["git", "add", "README.md"], worktree), "Staging the drive-logs README")
            _ok(
                _run(runner, _commit_args("Start the drive-logs branch"), worktree),
                "Creating the drive-logs branch",
            )

    _run(runner, ["git", "fetch", "origin", BRANCH], worktree, timeout=60)
    _run(runner, ["git", "checkout", BRANCH], worktree)
    _run(runner, ["git", "pull", "--ff-only", "origin", BRANCH], worktree, timeout=60)

    copied = []
    for path in files:
        from obd.library import read_sidecar

        sidecar_meta = read_sidecar(path)
        label = sidecar_meta.get("vehicle") or sidecar_meta.get("profile") or os.path.splitext(os.path.basename(path))[0].split("_")[0]
        meta_vehicle = profile_slug(str(label))
        folder = os.path.join(worktree, meta_vehicle or "vehicle")
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, os.path.basename(path))
        shutil.copy2(path, dest)
        copied.append(dest)
        sidecar = os.path.splitext(path)[0] + ".json"
        if os.path.exists(sidecar):
            shutil.copy2(sidecar, os.path.splitext(dest)[0] + ".json")

    _ok(_run(runner, ["git", "add", "."], worktree), "Staging drive logs")
    status = _ok(_run(runner, ["git", "status", "--porcelain"], worktree), "Checking drive-logs status")
    if not status:
        head = _ok(_run(runner, ["git", "rev-parse", "HEAD"], worktree), "Reading the drive-logs commit")
        return {
            "commit": head,
            "url": github_url(remote),
            "copied": copied,
            "message": "Those logs are already on the drive-logs branch.",
        }
    message = note.strip() or f"Add {len(files)} drive log{'s' if len(files) != 1 else ''}"
    _ok(_run(runner, _commit_args(message), worktree), "Committing drive logs")
    push = _run(runner, ["git", "push", "-u", "origin", BRANCH], worktree, timeout=60)
    if push.returncode != 0:
        detail = (push.stderr or push.stdout or "").strip()
        if "Authentication" in detail or "403" in detail or "could not read Username" in detail:
            raise GitLogError("GitHub refused the push. Sign in to Git on this laptop, then try again.")
        if "Could not resolve host" in detail or "unable to access" in detail:
            raise GitLogError("No network path to GitHub. Connect to Wi-Fi and try again.")
        raise GitLogError(f"Push failed. {detail}")
    head = _ok(_run(runner, ["git", "rev-parse", "HEAD"], worktree), "Reading the new commit")
    return {
        "commit": head,
        "url": github_url(remote),
        "copied": copied,
        "message": f"Pushed {len(files)} log{'s' if len(files) != 1 else ''} to {BRANCH}.",
    }
