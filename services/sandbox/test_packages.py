"""
Installing packages: where they land, what is counted, and what is restored.

Three of these guard a failure that is silent rather than loud, which is why they
exist at all (research/0024):

* an install whose caches land in the workspace is uploaded to GCS,
* a `uv sync` run from a pyproject.toml the *user* uploaded installs their
  project's dependencies into our venv,
* and an install nobody counts is one nobody can decide to bake into the image.

Run with `uv run --directory services/sandbox pytest`.
"""

from pathlib import Path

import pytest

import app
import tenancy
import workspace


@pytest.fixture
def venv(tmp_path, monkeypatch):
    """A venv-shaped directory whose contents the tests control."""
    site_packages = tmp_path / "venv" / "lib" / "python3.13" / "site-packages"
    site_packages.mkdir(parents=True)
    monkeypatch.setattr(tenancy, "VENV", tmp_path / "venv")
    return site_packages


def install(site_packages: Path, name: str, version: str) -> None:
    (site_packages / f"{name}-{version}.dist-info").mkdir()


# --- Where an install lands ---


def test_installs_target_the_venv_python_actually_runs(tmp_path):
    """
    The environment has to point every spelling of "install this" at the venv
    `python` runs - the tenant's own since research/0052. Without these, `pip
    install x` reported success, put the package in ~/.local where a venv ignores
    it, and the next import raised ModuleNotFoundError.
    """
    environment = app._environment(tmp_path)

    assert environment["VIRTUAL_ENV"] == str(tenancy.VENV)
    assert environment["UV_PROJECT_ENVIRONMENT"] == str(tenancy.VENV)
    assert environment["PIP_PYTHON"] == str(tenancy.VENV / "bin" / "python")
    # Its own bin first, so `python` is the interpreter that sees its installs.
    assert environment["PATH"].split(":")[0] == str(tenancy.VENV / "bin")


def test_installs_never_reach_the_baked_venv(tmp_path):
    """
    The baked venv is shared by every tenant an instance serves. An install that
    landed there would be in the next conversation's imports - which is how one
    poisoned package would have outlived the conversation that installed it.
    """
    environment = app._environment(tmp_path)

    for variable in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PIP_PYTHON"):
        assert not environment[variable].startswith(str(tenancy.BASE_VENV))


def test_an_install_is_recorded_in_the_workspace_wherever_it_is_run_from(tmp_path):
    """
    `uv add` writes its dependency into whatever project it finds from the
    current directory, so a model that `cd`s away first installs correctly and
    records the fact somewhere that never reaches GCS - the packages then die
    with the instance and `_restore` has nothing to put back. Seen live on
    2026-08-11: a turn ran `cd /tmp && uv add pandas statsmodels matplotlib`,
    got all fourteen packages, and left the workspace manifest reading
    `dependencies = []`.

    The root manifest is also the only one `_restore` ever reads, so this is the
    only target that can ever be restored from.
    """
    assert app._environment(tmp_path)["UV_PROJECT"] == str(tmp_path)


def test_package_caches_live_outside_the_workspace(tmp_path):
    """
    HOME is the workspace, so anything caching under `~` caches *inside* it - and
    everything in the workspace is uploaded to GCS after every command that
    wrote. A download cache is not the user's file.

    XDG_CACHE_HOME covers the tools nobody thought to name: matplotlib's font
    list was found in a real workspace after uv's and pip's caches were already
    redirected.
    """
    root = tmp_path / "workspace"
    environment = app._environment(root)

    for variable in ("UV_CACHE_DIR", "PIP_CACHE_DIR", "XDG_CACHE_HOME"):
        assert not Path(environment[variable]).is_relative_to(root)


def test_the_child_environment_still_carries_nothing_of_the_service(tmp_path, monkeypatch):
    """
    The scrub is the point of building this dict by hand. Adding the install
    variables must not have turned it into a copy of the parent's environment.
    """
    monkeypatch.setenv("WORKSPACE_BUCKET", "a-real-bucket")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-for-you")

    assert "WORKSPACE_BUCKET" not in app._environment(tmp_path)
    assert "ANTHROPIC_API_KEY" not in app._environment(tmp_path)


# --- What is reported as installed ---


def test_a_command_reports_what_it_added(venv):
    """
    Diffing the venv is what makes this hold for `uv add`, `uv pip install`,
    `pip install` and a script that runs one of them - the chat app counts the
    result, so a spelling this missed would be a library invisible to the
    decision about what to bake in.
    """
    install(venv, "polars", "1.17.0")
    before = app._distributions()

    install(venv, "scipy", "1.14.1")
    install(venv, "numpy", "2.3.1")

    assert app._installed_since(before) == ["numpy==2.3.1", "scipy==1.14.1"]


def test_an_upgrade_counts_and_an_untouched_environment_does_not(venv):
    install(venv, "polars", "1.17.0")
    before = app._distributions()

    assert app._installed_since(before) == []

    (venv / "polars-1.17.0.dist-info").rename(venv / "polars-1.18.0.dist-info")
    assert app._installed_since(before) == ["polars==1.18.0"]


def test_distributions_reads_names_with_hyphens_and_dots(venv):
    install(venv, "python_docx", "1.1.2")
    install(venv, "ruamel.yaml", "0.18.6")

    assert app._distributions() == {"python_docx": "1.1.2", "ruamel.yaml": "0.18.6"}


# --- What is restored on a cold landing ---


def test_nothing_is_restored_from_a_manifest_the_user_uploaded(tmp_path, monkeypatch):
    """
    A repository attached for review has a pyproject.toml too. Syncing it would
    install a stranger's dependency tree into the venv because somebody asked a
    question about their code.
    """
    monkeypatch.setattr(app.subprocess, "run", _refuse)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "their-app"\nversion = "1.0"\ndependencies = ["django"]\n'
    )

    assert app._restore(tmp_path) == []


def test_nothing_is_restored_when_the_workspace_has_added_nothing(tmp_path, monkeypatch):
    """The seeded manifest is the common case, and it must cost no subprocess."""
    monkeypatch.setattr(app.subprocess, "run", _refuse)
    workspace._seed_manifest(tmp_path)

    assert app._restore(tmp_path) == []


def test_a_broken_manifest_is_not_a_failed_command(tmp_path, monkeypatch):
    monkeypatch.setattr(app.subprocess, "run", _refuse)
    (tmp_path / "pyproject.toml").write_text("[project\nthis is not toml")

    assert app._restore(tmp_path) == []


def test_restoring_keeps_the_baked_libraries(tmp_path, venv, monkeypatch):
    """
    `--inexact` is the whole difference. A plain `uv sync` prunes everything the
    manifest does not name, which is every library baked into the image - and it
    would do it to an environment shared with the next conversation.
    """
    recorded = {}

    def record(argv, **kwargs):
        recorded["argv"] = argv
        recorded["cwd"] = kwargs.get("cwd")
        install(venv, "humanize", "4.16.0")
        return _Completed(0)

    monkeypatch.setattr(app.subprocess, "run", record)
    _manifest_requiring(tmp_path, "humanize")

    assert app._restore(tmp_path) == ["humanize==4.16.0"]
    assert "--inexact" in recorded["argv"]
    assert recorded["cwd"] == tmp_path


def test_a_failed_restore_is_survivable(tmp_path, venv, monkeypatch):
    """
    PyPI being unreachable should cost the model an ImportError it can read, not
    a tool call that never runs the command it was given.
    """
    monkeypatch.setattr(app.subprocess, "run", lambda *a, **k: _Completed(1, "network unreachable"))
    _manifest_requiring(tmp_path, "humanize")

    assert app._restore(tmp_path) == []


# --- The seeded manifest ---


def test_a_new_workspace_gets_a_manifest_so_uv_add_works(tmp_path):
    """`uv add` refuses to run without one, and that is the first thing a model
    reaches for."""
    workspace._seed_manifest(tmp_path)

    assert (tmp_path / "pyproject.toml").is_file()
    assert "[tool.sandbox]" in (tmp_path / "pyproject.toml").read_text()


def test_seeding_never_overwrites_what_is_already_there(tmp_path):
    """
    A hydrated workspace's manifest is the record of what this conversation
    installed. Overwriting it on every cold landing would lose exactly that.
    """
    (tmp_path / "pyproject.toml").write_text("mine")
    workspace._seed_manifest(tmp_path)

    assert (tmp_path / "pyproject.toml").read_text() == "mine"


def _manifest_requiring(root: Path, package: str) -> None:
    """The seeded manifest after a `uv add`, which is what a cold landing reads."""
    workspace._seed_manifest(root)
    manifest = root / workspace.MANIFEST
    manifest.write_text(
        manifest.read_text().replace("dependencies = []", f'dependencies = ["{package}"]')
    )


class _Completed:
    def __init__(self, returncode: int, stderr: str = ""):
        self.returncode = returncode
        self.stdout = ""
        self.stderr = stderr


def _refuse(*args, **kwargs):
    raise AssertionError("uv should not have been run")
