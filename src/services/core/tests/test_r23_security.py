from __future__ import annotations

import ctypes
import gzip
import types
import zlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.adapters.sources import link
from app.adapters.sources.link import LinkImportError
from app.api.main import create_app
from app.domain.models import ContentKind, SourcePlatform
from app.platforms import secrets


def test_r23_bare_xiaohongshu_domain_and_ssrf_and_bounded_decompression(monkeypatch) -> None:
    assert link.detect_platform("https://xiaohongshu.com/explore/abc123") is SourcePlatform.XIAOHONGSHU

    with pytest.raises(LinkImportError, match="内网|本地"):
        link.fetch_public_page("http://127.0.0.1:8080/secret")
    with pytest.raises(LinkImportError, match="内网|本地"):
        link.fetch_public_page("http://192.168.1.10/admin")

    # Bounded decompression rejects zip-bomb payloads
    huge_html = b"<html><body>" + (b"A" * 2000) + b"</body></html>"
    gz = gzip.compress(huge_html)
    monkeypatch.setattr(link, "MAX_DECOMPRESSED_PAGE_BYTES", 512)
    with pytest.raises(LinkImportError, match="过大"):
        link._decompress(gz, {"Content-Encoding": "gzip"})
    df = zlib.compress(huge_html)
    with pytest.raises(LinkImportError, match="过大"):
        link._decompress(df, {"Content-Encoding": "deflate"})


def test_r23_open_url_requires_loopback_and_dpapi_frees_description(tmp_path: Path, monkeypatch) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r23.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    remote_client = TestClient(app, client=("192.168.1.30", 50000))
    resp = remote_client.post("/api/v1/system/open-url", json={"url": "https://example.com"})
    assert resp.status_code == 403
    assert resp.json()["detail"] == "access_local_only"

    local_client = TestClient(app, client=("127.0.0.1", 50000))
    monkeypatch.setattr("app.api.main.webbrowser.open", lambda url: True)
    ok_resp = local_client.post("/api/v1/system/open-url", json={"url": "https://example.com"})
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"opened": True}

    # Verify DPAPI frees both output_blob.pbData and description pointer (even empty string)
    if secrets.sys.platform == "win32":
        freed: list[int] = []
        fake_buf = ctypes.create_string_buffer(b"secret")

        def fake_unprotect(in_blob, desc_ptr, *_args):
            # Allocate a non-NULL description pointer and output buffer
            desc_val = ctypes.c_wchar_p("")
            ctypes.memmove(desc_ptr, ctypes.byref(desc_val), ctypes.sizeof(ctypes.c_wchar_p))
            out_blob_ptr = _args[-1]
            out_blob = ctypes.cast(out_blob_ptr, ctypes.POINTER(secrets._DataBlob)).contents
            out_blob.cbData = 6
            out_blob.pbData = ctypes.cast(fake_buf, ctypes.POINTER(ctypes.c_ubyte))
            return 1

        def fake_free(ptr):
            freed.append(ctypes.cast(ptr, ctypes.c_void_p).value or 0)
            return None

        monkeypatch.setattr(secrets, "_load_dpapi_functions", lambda: (MagicMock(), fake_unprotect, fake_free))
        import base64
        token = secrets._DPAPI_PREFIX + base64.urlsafe_b64encode(b"cipher").decode("ascii")
        assert secrets._unprotect_with_dpapi(token, purpose="test") == "secret"
        assert len(freed) == 2
