import json
import os
import time
from pathlib import Path

from app.adapters.asr import local as local_asr
from app.api import main as api_main
from app.api.main import create_app
from fastapi.testclient import TestClient


def _write_model(path: Path, payload: bytes = b"model") -> Path:
    path.mkdir(parents=True)
    (path / "config.json").write_text(json.dumps({"model_type": "whisper"}), encoding="utf-8")
    (path / "model.bin").write_bytes(payload)
    (path / "tokenizer.json").write_text("{}", encoding="utf-8")
    (path / "vocabulary.txt").write_text("hello" + chr(10), encoding="utf-8")
    return path


def _client(tmp_path: Path) -> TestClient:
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archive"))
    client.app.state.asr_model_root = tmp_path / "models"
    return client


def _model(payload: dict) -> dict:
    return next(item for item in payload["models"] if item["id"] == "small")


def test_local_model_manifest_detects_same_size_corruption(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "small"
    _write_model(model_path, b"good-model")
    local_asr.write_model_manifest(model_path, "small")
    model_file = model_path / "model.bin"
    previous_mtime_ns = model_file.stat().st_mtime_ns
    model_file.write_bytes(b"bad-model!")
    os.utime(
        model_file,
        ns=(model_file.stat().st_atime_ns, previous_mtime_ns + 1_000_000_000),
    )

    validation = local_asr.validate_local_model(tmp_path / "models", "small")

    assert validation.ready is False
    assert validation.status == "corrupt"
    assert "model.bin" in validation.invalid_files


def test_whisper_catalog_is_pinned_and_validates_its_files(tmp_path: Path) -> None:
    definition = local_asr.get_local_model_definition("small")
    assert definition is not None
    assert definition.repo_id == "Systran/faster-whisper-small"
    assert definition.revision == "main"
    assert definition.license == "MIT"
    model_path = _write_model(tmp_path / "models" / "small")
    local_asr.write_model_manifest(
        model_path,
        "small",
        source_revision=definition.revision,
    )
    validation = local_asr.validate_local_model(tmp_path / "models", "small")
    assert validation.ready
    assert validation.sha256
    assert local_asr.resolved_local_model_identity(model_path, "small") == validation.sha256


def test_whisper_fingerprint_uses_manifest_digest(tmp_path: Path) -> None:
    from app.workflows.analyze import asr_config_fingerprint

    model_path = _write_model(tmp_path / "models" / "small")
    local_asr.write_model_manifest(model_path, "small", source_revision="main")
    digest = local_asr.resolved_local_model_identity(model_path, "small")

    assert asr_config_fingerprint(
        model_id="small",
        language="zh",
        model_sha256=digest,
    ) != asr_config_fingerprint(
        model_id="small",
        language="zh",
        model_sha256="main",
    )


def test_download_failure_is_not_reported_as_downloaded(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    monkeypatch.setattr(api_main, "local_asr_download_available", lambda: True)

    def fail_download(*_args, **_kwargs):
        raise local_asr.LocalAsrError("network unavailable")

    monkeypatch.setattr(api_main, "download_local_asr_model", fail_download)
    response = client.post("/api/v1/asr/local-models/small/download")
    assert response.status_code == 202

    item = _model(client.get("/api/v1/asr/local-models").json())
    for _ in range(20):
        if item["status"] == "error":
            break
        time.sleep(0.02)
        item = _model(client.get("/api/v1/asr/local-models").json())

    assert item["status"] == "error"
    assert item["installed"] is False
    assert item["validation_status"] != "ready"
    assert "network unavailable" in item["error"]


def test_download_completion_requires_post_download_validation(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    monkeypatch.setattr(api_main, "local_asr_download_available", lambda: True)
    monkeypatch.setattr(
        api_main,
        "download_local_asr_model",
        lambda model_root, _model_id, **_kwargs: model_root / "small",
    )

    response = client.post("/api/v1/asr/local-models/small/download")
    assert response.status_code == 202
    item = _model(client.get("/api/v1/asr/local-models").json())
    for _ in range(20):
        if item["status"] == "error":
            break
        time.sleep(0.02)
        item = _model(client.get("/api/v1/asr/local-models").json())

    assert item["status"] == "error"
    assert item["installed"] is False
    assert "校验" in item["error"]


def test_model_file_ready_is_separate_from_runtime_availability(
    tmp_path: Path, monkeypatch
) -> None:
    model_path = tmp_path / "models" / "small"
    _write_model(model_path)
    local_asr.write_model_manifest(model_path, "small")
    client = _client(tmp_path)
    monkeypatch.setattr(api_main, "local_asr_runtime_available", lambda *_a, **_kw: False)

    item = _model(client.get("/api/v1/asr/local-models").json())

    assert item["installed"] is True
    assert item["model_ready"] is True
    assert item["usable"] is False
    assert item["compatibility_status"] == "runtime_unavailable"


def test_runtime_install_endpoint_tracks_completion(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    available = {"value": False}
    monkeypatch.setattr(api_main, "local_asr_runtime_available", lambda *_a, **_kw: available["value"])

    def fake_install(*_args, **_kwargs):
        available["value"] = True
        return {}

    monkeypatch.setattr(api_main, "install_whisper_runtime_from_catalog", fake_install)
    response = client.post("/api/v1/asr/local-runtime/install")

    assert response.status_code == 202
    for _ in range(20):
        payload = client.get("/api/v1/asr/local-models").json()
        if payload["runtime_status"] == "ready":
            break
        time.sleep(0.02)
    assert payload["runtime_available"] is True
    assert payload["runtime_installing"] is False


def test_model_removal_moves_to_recoverable_trash(tmp_path: Path) -> None:
    model_path = tmp_path / "models" / "small"
    _write_model(model_path)
    local_asr.write_model_manifest(model_path, "small")
    client = _client(tmp_path)

    client.app.state.store.set_setting("asr_local_model", "small")
    response = client.delete("/api/v1/asr/local-models/small")

    assert response.status_code == 200
    assert client.get("/api/v1/settings").json()["asr_local_model"] is None
    assert response.json()["status"] == "moved_to_trash"
    assert not model_path.exists()
    assert Path(response.json()["trash_path"]).is_dir()

def test_change_asr_root_copies_runtime_and_active_model(tmp_path: Path, monkeypatch) -> None:
    from app.adapters.asr.runtime_installer import runtime_manifest_path, runtime_site_packages_dir

    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "profile"))
    database_url = f"sqlite:///{tmp_path / 'config.db'}"
    client = TestClient(create_app(database_url, tmp_path / "archive"))
    old_root = client.app.state.asr_root
    model = _write_model(client.app.state.asr_model_root / "small")
    local_asr.write_model_manifest(model, "small")
    package = runtime_site_packages_dir(old_root) / "faster_whisper"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    runtime_manifest_path(old_root).write_text('{"ready": true}', encoding="utf-8")
    target = tmp_path / "new"

    response = client.put("/api/v1/asr/root", json={"path": str(target)})

    assert response.status_code == 200
    assert client.app.state.store.get_setting("asr_root") == str(target)
    assert client.app.state.workflow.asr_model_root == target / "models"
    assert local_asr.is_local_model_ready(target / "models", "small")
    assert local_asr.is_whisper_runtime_ready(target)
    assert model.is_dir() and package.is_dir()
    restarted = create_app(database_url, tmp_path / "archive")
    assert restarted.state.asr_root == target
    assert restarted.state.asr_model_root == target / "models"
    assert local_asr.is_whisper_runtime_ready(restarted.state.asr_root)
    restarted.state.store.engine.dispose()
    client.app.state.store.engine.dispose()


def test_change_asr_root_keeps_original_on_conflict_or_busy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "profile"))
    client = _client(tmp_path)
    original = client.app.state.asr_root
    model = _write_model(client.app.state.asr_model_root / "small")
    local_asr.write_model_manifest(model, "small")
    target = tmp_path / "new"
    conflict = _write_model(target / "models" / "small", b"existing")
    with client.app.state.workflow.asr_operation_lock:
        assert client.put("/api/v1/asr/root", json={"path": str(target)}).status_code == 409
        assert client.delete("/api/v1/asr/local-models/small").status_code == 409

    assert client.put("/api/v1/asr/root", json={"path": str(target)}).status_code == 422
    assert client.app.state.asr_root == original
    assert client.app.state.store.get_setting("asr_root") is None
    assert (conflict / "model.bin").read_bytes() == b"existing"
    assert model.is_dir()


def test_change_asr_root_keeps_original_when_copy_fails(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "profile"))
    client = _client(tmp_path)
    original = client.app.state.asr_root
    model = _write_model(client.app.state.asr_model_root / "small")
    local_asr.write_model_manifest(model, "small")

    def fail_copy(source, target):
        target.mkdir(parents=True)
        raise OSError("copy interrupted")

    monkeypatch.setattr(local_asr.shutil, "copytree", fail_copy)
    target = tmp_path / "new"
    assert client.put("/api/v1/asr/root", json={"path": str(target)}).status_code == 422
    assert client.app.state.asr_root == original
    assert client.app.state.store.get_setting("asr_root") is None
    assert not (target / "models" / "small").exists()
    assert local_asr.is_local_model_ready(client.app.state.asr_model_root, "small")
