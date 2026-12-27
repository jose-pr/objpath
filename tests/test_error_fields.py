"""The `OSError`s a path raises on its own, on every store and for both classes:
the `pathlib` type, with `errno`, `strerror` and a `filename` that is the path as
it prints, so that a password in a URI shows nowhere."""

from __future__ import annotations

import errno

import pytest

from store_support import make_path

PASSWORD = "hunter2"
OBJECTS = {"file": b"x", "other": b"y", "dir/inside": b"z"}


class _Store:
    """`at(key)` is the path of `key` in a fresh bucket or container holding
    `OBJECTS`, on one backend."""

    def __init__(self, flavor, root, backend, userinfo, query):
        self.flavor = flavor
        self.root = root
        self.backend = backend
        self.userinfo = userinfo
        self.query = query

    def at(self, key):
        scheme, _, rest = self.root.partition("://")
        url = f"{scheme}://{self.userinfo}{rest}{key}{self.query}"
        return make_path(self.flavor, url, backend=self.backend)


def _build(request, name):
    if name == "s3":
        request.getfixturevalue("s3_server")
        import boto3

        from objpath import S3Backend

        client = boto3.client("s3")
        client.create_bucket(Bucket="errors")
        for key, data in OBJECTS.items():
            client.put_object(Bucket="errors", Key=key, Body=data)
        return "s3://errors/", S3Backend()
    if name == "gs":
        from gs_fakes import _bucket_with

        return "gs://bucket/", _bucket_with(**OBJECTS)[0]
    from az_fakes import _container_with

    return "az://account/container/", _container_with(**OBJECTS)[0]


@pytest.fixture(params=["s3", "gs", "az"])
def store_name(request):
    return request.param


@pytest.fixture(params=["path", "uri", "credentialed-uri"])
def store(request, store_name):
    """The store under test, for the path of the store, the URI path and a URI
    path with a password, which its text does not show, and a query, which it
    does."""
    flavor = "path"
    userinfo = query = ""
    if request.param != "path":
        pytest.importorskip("uripath")
        pytest.importorskip("objpath.uri")
        flavor = "uri"
    if request.param == "credentialed-uri":
        userinfo, query = f"user:{PASSWORD}@", "?version=3"
    root, backend = _build(request, store_name)
    return _Store(flavor, root, backend, userinfo, query)


def _check(error, error_class, number, path):
    assert type(error) is error_class
    assert error.errno == number
    assert error.strerror
    assert error.filename == str(path)
    shown = f"{error} {error!r} {error.args} {error.filename}"
    assert PASSWORD not in shown


@pytest.mark.parametrize(
    "operation",
    [
        lambda path: path.stat(),
        lambda path: path.unlink(),
        lambda path: path.checksum(),
        lambda path: path.rm(recursive=True),
        lambda path: path.rename("elsewhere"),
    ],
    ids=["stat", "unlink", "checksum", "rm-recursive", "rename"],
)
def test_a_missing_path(store, operation):
    path = store.at("missing")
    with pytest.raises(FileNotFoundError) as info:
        operation(path)
    _check(info.value, FileNotFoundError, errno.ENOENT, path)


@pytest.mark.parametrize("key", ["file", "dir"])
def test_mkdir_of_what_exists(store, key):
    path = store.at(key)
    with pytest.raises(FileExistsError) as info:
        path.mkdir()
    _check(info.value, FileExistsError, errno.EEXIST, path)


def test_an_exclusive_create_of_what_exists(store):
    path = store.at("file")
    with pytest.raises(FileExistsError) as info:
        path.open("xb")
    _check(info.value, FileExistsError, errno.EEXIST, path)


def test_a_recursive_remove_of_the_top(store):
    path = store.at("")
    with pytest.raises(PermissionError) as info:
        path.rm(recursive=True)
    _check(info.value, PermissionError, errno.EACCES, path)
    assert "recursive" in info.value.strerror


def test_a_copy_onto_an_existing_object_names_the_target(store):
    target = store.at("other")
    with pytest.raises(FileExistsError) as info:
        store.at("file").copy(target)
    _check(info.value, FileExistsError, errno.EEXIST, target)


def test_a_copy_onto_a_directory_names_the_target(store):
    target = store.at("dir")
    with pytest.raises(IsADirectoryError) as info:
        store.at("file").copy(target)
    _check(info.value, IsADirectoryError, errno.EISDIR, target)


@pytest.mark.parametrize(
    "key, error_class, number",
    [
        ("missing", FileNotFoundError, errno.ENOENT),
        ("", PermissionError, errno.EACCES),
    ],
    ids=["missing", "top"],
)
def test_the_error_given_to_ignore_error_names_its_path(
    store, key, error_class, number
):
    offered = []
    store.at(key).rm(
        recursive=True,
        ignore_error=lambda error, path: offered.append((error, path)) or True,
    )
    [(error, path)] = offered
    _check(error, error_class, number, path)


@pytest.mark.parametrize("store_name", ["az"])
def test_a_copy_the_service_reports_as_failed(store, monkeypatch):
    from az_fakes import _FakeBlobClient

    monkeypatch.setattr(
        _FakeBlobClient,
        "start_copy_from_url",
        lambda self, url: {"copy_status": "failed", "copy_id": "copy-1"},
    )
    path = store.at("file")
    with pytest.raises(OSError) as info:
        path.rename("elsewhere")
    _check(info.value, OSError, errno.EIO, path)
    assert "Copy failed" in info.value.strerror
