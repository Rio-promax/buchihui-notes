import hashlib
import socket
from pathlib import Path
from types import SimpleNamespace
import urllib.request

from fastapi.testclient import TestClient

from app.api.main import create_app
import app.api.main as main_module


def test_thumbnail_cache_returns_private_revalidation_headers_and_304(
    tmp_path: Path, monkeypatch
) -> None:
    content_id = "thumbnail-test"
    source_url = "https://i0.hdslb.com/bfs/archive/cover.jpg"
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge-root")
    monkeypatch.setattr(main_module, "resolve_product_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        app.state.store,
        "get_content",
        lambda _content_id: SimpleNamespace(
            source=SimpleNamespace(thumbnail_url=source_url), thumbnail_url=None
        ),
    )

    cache = tmp_path / "cache" / "thumbnails"
    cache.mkdir(parents=True)
    key = hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:32]
    (cache / f"{key}.img").write_bytes(b"cached-image")
    (cache / f"{key}.type").write_text("image/jpeg", encoding="utf-8")

    with TestClient(app) as client:
        response = client.get(f"/api/v1/contents/{content_id}/thumbnail")
        assert response.status_code == 200
        assert response.content == b"cached-image"
        assert response.headers["cache-control"] == "private, no-cache"
        etag = response.headers["etag"]
        assert etag

        unchanged = client.get(
            f"/api/v1/contents/{content_id}/thumbnail",
            headers={"If-None-Match": etag},
        )
        assert unchanged.status_code == 304
        assert unchanged.content == b""
        assert unchanged.headers["cache-control"] == "private, no-cache"

        (cache / f"{key}.img").write_bytes(b"replacement-image")
        changed = client.get(
            f"/api/v1/contents/{content_id}/thumbnail",
            headers={"If-None-Match": etag},
        )
        assert changed.status_code == 200
        assert changed.content == b"replacement-image"
        assert changed.headers["etag"] != etag


def test_thumbnail_cold_cache_honors_if_none_match(
    tmp_path: Path, monkeypatch
) -> None:
    content_id = "thumbnail-cold-test"
    source_url = "https://i0.hdslb.com/bfs/archive/cover.jpg"
    payload = b"cold-cache-image"
    etag = f'"{hashlib.sha256(payload).hexdigest()}"'
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge-root")
    monkeypatch.setattr(main_module, "resolve_product_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        app.state.store,
        "get_content",
        lambda _content_id: SimpleNamespace(
            source=SimpleNamespace(thumbnail_url=source_url), thumbnail_url=None
        ),
    )
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ],
    )

    class FakeResponse:
        headers = {"Content-Type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return payload

    class FakeOpener:
        def open(self, _request, timeout):
            assert timeout == 8
            return FakeResponse()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: FakeOpener())

    with TestClient(app) as client:
        response = client.get(
            f"/api/v1/contents/{content_id}/thumbnail",
            headers={"If-None-Match": etag},
        )

    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["etag"] == etag
