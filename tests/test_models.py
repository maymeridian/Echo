'''
tests/test_models.py
Author: maymeridian
Description: Finding the models: the ones installed with the app first, else a download, which
             is kept only if its SHA-256 is one of those pinned.
'''

import hashlib
import io

import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from synth import SR, voice

from echo_voice import identity, line, models

CONTENT = b"weights"  # the bytes of the stand-in model file


def wav(samples) -> bytes:
    """`samples` as the bytes of a WAV file."""
    buffer = io.BytesIO()
    sf.write(buffer, samples, SR, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


@pytest.fixture
def published(tmp_path, monkeypatch):
    """A stand-in model file served from a file:// URL, with the cache in a temporary folder
    and no models that came with the app. Returns the URL and the file's SHA-256."""
    monkeypatch.setenv("ECHO_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("ECHO_MODELS", raising=False)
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


def test_a_download_that_fails_says_what_to_do_and_leaves_nothing(published, monkeypatch):
    """Without a connection, a model's download raises one clear message, whichever model it
    is, and leaves no partial file; the server answers a line added then with that message."""
    from echo_voice import server

    def no_connection(*args, **kwargs):
        """What urlopen, or Whisper's download, does offline."""
        raise OSError("no route to host")

    # 1. A file fetched by Echo.
    monkeypatch.setattr(models.urllib.request, "urlopen", no_connection)
    with pytest.raises(models.ModelError, match="Couldn't download a test model. Check the"):
        models.fetch("model.onnx", "https://example.com/m", ("0" * 64,), "a test model")
    assert not any((models.cache_dir() / "models").iterdir())

    # 2. The recogniser, which faster-whisper fetches.
    monkeypatch.setattr("faster_whisper.WhisperModel", no_connection)
    with pytest.raises(models.ModelError, match="Couldn't download the speech recogniser"):
        line.load_model(threads=1)

    # 3. The answer to a line added meanwhile.
    monkeypatch.setattr(server.clean, "_separator", None)
    client = TestClient(server.create_app(models.cache_dir() / "data"))
    answer = client.post("/api/targets", params={"name": "V"}, content=wav(voice()))
    assert answer.status_code == 503 and "vocal separation model" in answer.json()["detail"]


def test_models_installed_with_the_app_are_used_without_a_download(tmp_path, monkeypatch):
    """With ECHO_MODELS set, a model in that folder is used as it is and nothing is fetched;
    one that isn't there is still found the usual way."""
    monkeypatch.setenv("ECHO_CACHE", str(tmp_path / "cache"))
    folder = tmp_path / "models"
    (folder / line.MODEL_FOLDER).mkdir(parents=True)
    (folder / identity.MODEL_NAME).write_bytes(CONTENT)
    monkeypatch.setenv("ECHO_MODELS", str(folder))
    assert models.installed(line.MODEL_FOLDER) == folder / line.MODEL_FOLDER
    assert identity.model_path() == folder / identity.MODEL_NAME
    assert models.installed("another.onnx") is None
    assert not (tmp_path / "cache").exists()


def test_the_speaker_model_accepts_the_file_published_since_2026_12_07():
    """The speaker model's pins include the publisher's replacement file as well as the
    original, which existing caches hold."""
    assert identity.MODEL_SHA256S == (
        "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012",
        "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b",
    )
