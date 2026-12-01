"""
Path containment, one resident workspace, and syncing in both directions.

`resolve` is handed a path the *model* chose, and the service now runs as root,
so it is the one place where getting it wrong reaches the host. `ensure` is what
keeps one tenant's files away from the next (research/0052). And the sync is
what makes a deletion on either side - the model's `rm`, the user deleting a file
from a project's page - stick, where it used to be undone by the next push.

Run separately from the chat app's suite, because this service has its own
dependency set: `uv run --directory services/sandbox pytest`.
"""

import pytest
from google.api_core import exceptions as google_exceptions

import tenancy
import workspace


class FakeBlob:
    def __init__(self, bucket, name: str):
        self.bucket = bucket
        self.name = name
        self.generation = None

    @property
    def size(self):
        return len(self.bucket.objects[self.name][0])

    def download_to_filename(self, destination):
        self.bucket.downloads.append(self.name)
        with open(destination, "wb") as handle:
            handle.write(self.bucket.objects[self.name][0])

    def upload_from_file(self, handle, size=None):
        self.bucket.put(self.name, handle.read())
        self.generation = self.bucket.objects[self.name][1]

    def delete(self, if_generation_match=None):
        if self.name not in self.bucket.objects:
            raise google_exceptions.NotFound("gone")
        if if_generation_match is not None and self.bucket.objects[self.name][1] != (
            if_generation_match
        ):
            raise google_exceptions.PreconditionFailed("changed")
        del self.bucket.objects[self.name]


class FakeBucket:
    """A bucket that keeps generations, which is what the sync turns on."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, int]] = {}
        self.downloads: list[str] = []
        self._next = 1

    def put(self, name: str, data: bytes) -> None:
        self.objects[name] = (data, self._next)
        self._next += 1

    def blob(self, name):
        return FakeBlob(self, name)

    def list_blobs(self, prefix):
        for name in sorted(self.objects):
            if name.startswith(prefix):
                blob = FakeBlob(self, name)
                blob.generation = self.objects[name][1]
                yield blob


class FakeClient:
    def __init__(self):
        self.store = FakeBucket()

    def bucket(self, name):
        return self.store


@pytest.fixture(autouse=True)
def tenant_home(tmp_path, monkeypatch):
    """A tenant area of the test's own, and no workspace resident yet."""
    home = tmp_path / "tenant"
    monkeypatch.setattr(tenancy, "TENANT_HOME", home)
    monkeypatch.setattr(tenancy, "WORKSPACE", home / "workspace")
    monkeypatch.setattr(tenancy, "VENV", home / "venv")
    monkeypatch.setattr(tenancy, "CACHE", home / ".cache")
    monkeypatch.setattr(tenancy, "_create_venv", lambda: (home / "venv").mkdir())
    monkeypatch.setattr(workspace, "BUCKET", "test-bucket")
    monkeypatch.setattr(workspace, "_resident", None)
    monkeypatch.setattr(workspace, "_synced", {})
    return home


@pytest.fixture
def client():
    return FakeClient()


# --- Containment ---


@pytest.mark.parametrize(
    "path",
    ["../other/secrets.csv", "../../etc/passwd", "data/../../x", "./../../root/.ssh/id_rsa"],
)
def test_traversal_out_of_the_workspace_is_refused(client, path):
    """
    Resolving first and checking containment afterwards is what catches all of
    these. A prefix check on the raw string catches none of them.
    """
    workspace.ensure(client, "conv-1")
    with pytest.raises(ValueError, match="outside the workspace"):
        workspace.resolve(path)


@pytest.mark.parametrize("path", ["/etc/passwd", "/root/.ssh/id_rsa"])
def test_an_absolute_path_is_reinterpreted_rather_than_refused(client, path):
    """
    A leading slash means the workspace root, so `/etc/passwd` addresses
    `<workspace>/etc/passwd` and not the real one. Both are safe; answering what
    the model usually means is more useful than an error.
    """
    workspace.ensure(client, "conv-1")
    resolved = workspace.resolve(path)

    assert tenancy.WORKSPACE.resolve() in resolved.parents


def test_a_symlink_pointing_out_of_the_tree_is_refused(client, tmp_path):
    """The case a purely textual check cannot see at all."""
    workspace.ensure(client, "conv-1")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("theirs")
    (tenancy.WORKSPACE / "escape").symlink_to(outside)

    with pytest.raises(ValueError, match="outside the workspace"):
        workspace.resolve("escape/secret.txt")


@pytest.mark.parametrize("bad", ["../other", "a/b", "", "conv 1", "conv;rm -rf /"])
def test_an_unusable_workspace_id_is_refused(client, bad):
    """The id is a GCS prefix, so a slash or `..` would address another workspace."""
    with pytest.raises(ValueError, match="Unusable workspace id"):
        workspace.ensure(client, bad)


# --- One tenant at a time ---


def test_a_different_workspace_finds_nothing_of_the_last(client):
    """
    The hole research/0052 closed: every workspace used to be cached side by
    side, and a command could read another user's files with `ls ..`.
    """
    workspace.ensure(client, "theirs")
    (tenancy.WORKSPACE / "portfolio.xlsx").write_bytes(b"private")
    (tenancy.TENANT_HOME / ".cache" / "leftover").write_bytes(b"x")

    cold = workspace.ensure(client, "mine")

    assert cold is True
    assert not (tenancy.WORKSPACE / "portfolio.xlsx").exists()
    assert not (tenancy.TENANT_HOME / ".cache" / "leftover").exists()
    assert sorted(p.name for p in tenancy.TENANT_HOME.iterdir()) == [".cache", "venv", "workspace"]


def test_the_same_workspace_stays_warm(client):
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "notes.md").write_text("kept")

    assert workspace.ensure(client, "mine") is False
    assert (tenancy.WORKSPACE / "notes.md").read_text() == "kept"


def test_a_failed_landing_leaves_nothing_resident(client, monkeypatch):
    """Otherwise the next call would trust a half-hydrated workspace as warm."""

    def broken(*args, **kwargs):
        raise RuntimeError("bucket unreachable")

    monkeypatch.setattr(workspace, "_hydrate", broken)
    with pytest.raises(RuntimeError):
        workspace.ensure(client, "mine")

    assert workspace._resident is None


# --- Syncing ---


def test_a_landing_brings_the_workspace_down(client):
    client.store.put("workspaces/mine/uploads/data.csv", b"a,b\n")
    client.store.put("workspaces/someone-else/x.csv", b"no")

    workspace.ensure(client, "mine")

    assert (tenancy.WORKSPACE / "uploads" / "data.csv").read_bytes() == b"a,b\n"
    assert not (tenancy.WORKSPACE / "x.csv").exists()


def test_a_warm_workspace_sees_what_another_instance_pushed(client):
    """
    Consecutive calls in one turn can land on different instances. Reading GCS
    only on a turn's first call left the second instance's copy stale, so the
    model's own file vanished between calls (research/0022).
    """
    workspace.ensure(client, "mine")
    client.store.put("workspaces/mine/scripts/build.py", b"print(1)")

    workspace.ensure(client, "mine")

    assert (tenancy.WORKSPACE / "scripts" / "build.py").read_bytes() == b"print(1)"


def test_a_reread_brings_down_what_the_app_added_and_nothing_twice(client):
    """The upload case: the app staged it into GCS after this instance went warm."""
    client.store.put("workspaces/mine/old.txt", b"old")
    workspace.ensure(client, "mine")
    client.store.put("workspaces/mine/uploads/new.csv", b"1,2\n")
    client.store.downloads.clear()

    workspace.ensure(client, "mine")

    assert (tenancy.WORKSPACE / "uploads" / "new.csv").read_bytes() == b"1,2\n"
    assert client.store.downloads == ["workspaces/mine/uploads/new.csv"]


def test_a_reread_brings_down_a_replaced_file(client):
    """A new version uploaded from the project page has a new generation."""
    client.store.put("workspaces/mine/uploads/h.csv", b"v1")
    workspace.ensure(client, "mine")
    client.store.put("workspaces/mine/uploads/h.csv", b"v2")

    workspace.ensure(client, "mine")

    assert (tenancy.WORKSPACE / "uploads" / "h.csv").read_bytes() == b"v2"


def test_a_file_deleted_from_the_bucket_is_deleted_here_and_stays_deleted(client):
    """
    The user deleting a file from the project page. Before 0052 the warm copy
    survived and the next push uploaded it again.
    """
    client.store.put("workspaces/mine/uploads/wrong.xlsx", b"x")
    workspace.ensure(client, "mine")
    del client.store.objects["workspaces/mine/uploads/wrong.xlsx"]

    workspace.ensure(client, "mine")
    workspace.push(client, "mine")

    assert not (tenancy.WORKSPACE / "uploads" / "wrong.xlsx").exists()
    assert "workspaces/mine/uploads/wrong.xlsx" not in client.store.objects


def test_a_reread_never_deletes_local_work_gcs_never_had(client):
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "model-wrote-this.txt").write_bytes(b"x")

    workspace.ensure(client, "mine")

    assert (tenancy.WORKSPACE / "model-wrote-this.txt").exists()


def test_push_uploads_only_what_changed(client):
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "a.txt").write_text("a")
    workspace.push(client, "mine")
    first = client.store.objects["workspaces/mine/a.txt"][1]

    (tenancy.WORKSPACE / "b.txt").write_text("b")
    workspace.push(client, "mine")

    assert client.store.objects["workspaces/mine/a.txt"][1] == first
    assert client.store.objects["workspaces/mine/b.txt"][0] == b"b"


def test_push_mirrors_the_models_deletions(client):
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "scratch.txt").write_text("x")
    workspace.push(client, "mine")

    (tenancy.WORKSPACE / "scratch.txt").unlink()
    workspace.push(client, "mine")

    assert "workspaces/mine/scratch.txt" not in client.store.objects


def test_push_does_not_delete_a_version_it_never_saw(client):
    """A newer upload of the same name is the user's, not the model's to remove."""
    client.store.put("workspaces/mine/uploads/h.csv", b"v1")
    workspace.ensure(client, "mine")
    client.store.put("workspaces/mine/uploads/h.csv", b"v2")
    (tenancy.WORKSPACE / "uploads" / "h.csv").unlink()

    workspace.push(client, "mine")

    assert client.store.objects["workspaces/mine/uploads/h.csv"][0] == b"v2"


def test_push_never_follows_a_link(client, tmp_path):
    """
    The service runs as root. A link to /proc/1/environ, followed, would upload
    the service's own environment into the model's workspace.
    """
    secret = tmp_path / "service-secret"
    secret.write_text("not yours")
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "leak").symlink_to(secret)

    workspace.push(client, "mine")

    assert "workspaces/mine/leak" not in client.store.objects


def test_hydrating_over_a_planted_link_does_not_write_through_it(client, tmp_path):
    target = tmp_path / "service-file"
    target.write_text("original")
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "report.csv").symlink_to(target)
    client.store.put("workspaces/mine/report.csv", b"from the bucket")

    workspace.ensure(client, "mine")

    assert target.read_text() == "original"
    assert (tenancy.WORKSPACE / "report.csv").read_bytes() == b"from the bucket"


def test_an_oversized_workspace_is_refused_on_push(client, monkeypatch):
    monkeypatch.setattr(workspace, "MAX_WORKSPACE_BYTES", 3)
    workspace.ensure(client, "mine")
    (tenancy.WORKSPACE / "big.bin").write_bytes(b"1234")

    with pytest.raises(ValueError, match="over the"):
        workspace.push(client, "mine")
