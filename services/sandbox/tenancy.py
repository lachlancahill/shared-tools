"""
Who model-authored code runs as, and what it can leave behind for the next one.

This service runs one workspace's commands at a time (`containerConcurrency: 1`),
but an instance lives on between requests and serves whoever comes next. Before
research/0052 nothing separated them: every workspace was cached side by side
under one home directory, the model's code ran as the same user that owned the
service and its venv, and a package one conversation installed was there for the
next. A command could `ls ..` and read another user's files.

So this module makes **one workspace resident at a time**, and a different one
landing is a clean start:

* **Model code runs as its own user** (`SANDBOX_USER`), while the service runs as
  root. It cannot write the service's code, the baked venv, or read the service
  process's memory - which is where the request's storage token lives.
* **Everything that user can write is wiped on a switch** - its home (the
  workspace, the venv it installs into, its caches) and its files in the
  world-writable scratch directories.
* **Its processes are killed after every command**, so nothing it started keeps
  running into the next request. That was already the declared contract - a
  background process does not survive to the next call (research/0023) - and is
  now also enforced.

Installs go to a venv of the tenant's own that sees the baked one through a
`.pth` line, so `import polars` still costs nothing and `uv add` writes only into
what is about to be wiped.

`SANDBOX_USER` is unset in local development and in the tests, where there is no
second user to switch to and no root to switch with. Then commands run as the
caller, and nothing outside `TENANT_HOME` is touched - scrubbing a developer's
own /tmp would be a disaster, and that is the one branch here that exists for a
real platform difference.
"""

import contextlib
import logging
import os
import pwd
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

SANDBOX_USER = os.environ.get("SANDBOX_USER", "")

# Everything the tenant may write. The workspace, its venv and its caches all live
# here so that one rmtree is the whole of "forget the last tenant".
TENANT_HOME = Path(os.environ.get("SANDBOX_HOME", Path(tempfile.gettempdir()) / "sandbox-tenant"))
WORKSPACE = TENANT_HOME / "workspace"
VENV = TENANT_HOME / "venv"
CACHE = TENANT_HOME / ".cache"

# The venv the image was built with: the service's own, and the libraries the
# model gets for free. Read-only to the tenant.
BASE_VENV = Path(os.environ.get("SANDBOX_BASE_VENV", sys.prefix))

# The directories anyone may write to, besides TENANT_HOME. Whatever the tenant
# left in them is removed on a switch. Read off the image (`find / -xdev -type d
# -perm -0002`); the smoke test checks /tmp does not carry over.
SCRATCH_DIRECTORIES = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"), Path("/run/lock"))

# How many times to sweep for the tenant's processes. A process forking as fast
# as it is killed can outlast one pass; RLIMIT_NPROC (app._limits) bounds how
# many it can have, and repeated passes finish the job.
KILL_PASSES = 10


def _account() -> pwd.struct_passwd | None:
    return pwd.getpwnam(SANDBOX_USER) if SANDBOX_USER else None


def run_as() -> dict:
    """The `subprocess.run` arguments that drop a child to the tenant's user."""
    account = _account()
    if account is None:
        return {}
    return {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}


def give(path: Path) -> None:
    """Hand a file or directory the service created to the tenant."""
    account = _account()
    if account is not None:
        os.chown(path, account.pw_uid, account.pw_gid, follow_symlinks=False)


def make_directories(path: Path) -> None:
    """`mkdir -p`, with every directory it creates owned by the tenant."""
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        directory.mkdir()
        give(directory)


def kill_processes() -> int:
    """
    Kill every process the tenant's user owns, returning how many were killed.

    Read off /proc rather than with `pkill`, which the slim image does not have.
    """
    account = _account()
    if account is None:
        return 0

    killed = 0
    for _ in range(KILL_PASSES):
        found = 0
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                status = (entry / "status").read_text()
            except OSError:
                continue  # exited while we looked
            uids = next(line for line in status.splitlines() if line.startswith("Uid:"))
            if str(account.pw_uid) in uids.split()[1:3]:
                found += 1
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(entry.name), signal.SIGKILL)
        killed += found
        if not found:
            break
    if killed:
        logger.info("Killed %d process(es) left by the tenant", killed)
    return killed


def _remove(path: Path) -> None:
    """Remove a file, link or tree without following a link out of it."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _scrub_scratch() -> None:
    """Remove whatever the tenant's user left in the shared scratch directories."""
    account = _account()
    if account is None:
        return
    for directory in SCRATCH_DIRECTORIES:
        if not directory.is_dir():
            continue
        for entry in directory.iterdir():
            try:
                owner = entry.lstat().st_uid
            except OSError:
                continue
            if owner == account.pw_uid:
                _remove(entry)


def land() -> None:
    """
    Start a new tenant from nothing: kill, wipe, then build its venv.

    Called whenever a different workspace arrives than the one resident, and on
    the first request an instance serves - so a worker restarted mid-life does
    not trust whatever the last one left.
    """
    kill_processes()
    _scrub_scratch()
    if TENANT_HOME.exists():
        for child in TENANT_HOME.iterdir():
            _remove(child)
    make_directories(TENANT_HOME)
    for directory in (WORKSPACE, CACHE):
        make_directories(directory)
    _create_venv()


def _create_venv() -> None:
    """
    The venv the tenant installs into, layered over the baked one.

    `--system-site-packages` would not do it: from inside a venv it reaches the
    *base interpreter's* site-packages, not /srv/.venv's. A `.pth` line that
    calls `site.addsitedir` does, and it also processes the baked venv's own
    `.pth` files, which a plain path line would skip. The tenant's own
    site-packages come first on `sys.path`, so a package it installs shadows the
    baked copy rather than fighting it.

    Built as the tenant, so it owns what is inside and `uv add` can write there.
    Without pip: `PIP_PYTHON` points system pip at this interpreter.
    """
    subprocess.run(
        [str(BASE_VENV / "bin" / "python"), "-m", "venv", "--without-pip", str(VENV)],
        check=True,
        capture_output=True,
        **run_as(),
    )
    baked = next(BASE_VENV.glob("lib/python*/site-packages"))
    own = next(VENV.glob("lib/python*/site-packages"))
    link = own / "_baked.pth"
    link.write_text(f"import site; site.addsitedir({str(baked)!r})\n", encoding="utf-8")
    give(link)
