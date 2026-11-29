"""
The tenant's venv, layered over the baked one.

The layering is the part that would fail quietly: get the `.pth` wrong and every
`import polars` in a model's script fails, though the library is right there in
the image - the same shape as the `bash -lc` PATH bug 0023 found in production.
So this builds a real one, against this test run's own venv as the baked one.
"""

import subprocess
import sys

import tenancy


def test_the_tenants_venv_sees_the_baked_libraries(tmp_path, monkeypatch):
    monkeypatch.setattr(tenancy, "VENV", tmp_path / "venv")
    monkeypatch.setattr(tenancy, "BASE_VENV", tmp_path.__class__(sys.prefix))

    tenancy._create_venv()

    # flask is in the baked set (this service's own dependency), not the tenant's.
    completed = subprocess.run(
        [str(tmp_path / "venv" / "bin" / "python"), "-c", "import flask, sys; print(sys.prefix)"],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == str(tmp_path / "venv")


def test_landing_leaves_only_a_fresh_tenant(tmp_path, monkeypatch):
    home = tmp_path / "tenant"
    monkeypatch.setattr(tenancy, "TENANT_HOME", home)
    monkeypatch.setattr(tenancy, "WORKSPACE", home / "workspace")
    monkeypatch.setattr(tenancy, "VENV", home / "venv")
    monkeypatch.setattr(tenancy, "CACHE", home / ".cache")
    monkeypatch.setattr(tenancy, "BASE_VENV", tmp_path.__class__(sys.prefix))
    home.mkdir()
    (home / ".bash_history").write_text("cat portfolio.xlsx")
    (home / "workspace").mkdir()
    (home / "workspace" / "portfolio.xlsx").write_bytes(b"theirs")

    tenancy.land()

    assert sorted(p.name for p in home.iterdir()) == [".cache", "venv", "workspace"]
    assert list((home / "workspace").iterdir()) == []
