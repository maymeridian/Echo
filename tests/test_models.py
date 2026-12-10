'''
tests/test_models.py
Author: maymeridian
Description: Model downloads: a file is kept only if its SHA-256 is one of those pinned.
'''

import hashlib

import pytest

from echo_voice import identity, models

CONTENT = b"weights"  # the bytes of the stand-in model file


@pytest.fixture
def published(tmp_path, monkeypatch):
    """A stand-in model file served from a file:// URL, with the cache in a temporary
    folder. Returns the URL and the file's SHA-256."""
    monkeypatch.setenv("ECHO_CACHE", str(tmp_path / "cache"))
    source = tmp_path / "model.onnx"
    source.write_bytes(CONTENT)
    return source.as_uri(), hashlib.sha256(CONTENT).hexdigest()


def test_a_download_with_any_pinned_digest_is_kept(published):
    """A download matching the second of two pinned digests, as a republished file does,
    is kept, and no partial file is left beside it."""
    url, digest = published
    path = models.fetch("model.onnx", url, ("0" * 64, digest), "a test model")
    assert path.read_bytes() == CONTENT
    assert list(path.parent.iterdir()) == [path]


def test_a_download_matching_no_pinned_digest_is_refused(published):
    """A download matching no pinned digest raises, and leaves nothing in the cache."""
    url, _ = published
    with pytest.raises(RuntimeError, match="expected hash"):
        models.fetch("model.onnx", url, ("0" * 64,), "a test model")
    assert not any((models.cache_dir() / "models").iterdir())


def test_the_speaker_model_accepts_the_file_published_since_2026_12_07():
    """The speaker model's pins include the publisher's replacement file as well as the
    original, which existing caches hold."""
    assert identity.MODEL_SHA256S == (
        "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012",
        "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b",
    )
