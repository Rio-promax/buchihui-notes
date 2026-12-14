"""Provider-specific ASR protocols added alongside the compatible client."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.adapters.asr.openai_compatible import (
    AsrModelsUnavailable,
    AsrProviderError,
    OpenAICompatibleTranscriber,
    TranscriptionError,
    TranscriptionSettings,
    _multipart_body,
    _parse_transcription,
)
from app.adapters.http_client import get_shared_http_client


ASR_MODEL_CANDIDATES = {
    "bailian": ("qwen3-asr-flash",),
    "zhipu": ("glm-asr-2512",),
    "xai": ("grok-voice-transcribe-2.0",),
}


def _endpoint(api_url: str, suffix: str) -> str:
    url = api_url.strip().rstrip("/")
    if url.lower().endswith(suffix.lower()):
        return url
    return f"{url}/{suffix.lstrip('/')}"


class DashScopeQwenAsr:
    def __init__(self, settings: TranscriptionSettings) -> None:
        self.settings = settings

    def transcribe(self, audio_path: Path, *, language: str | None = None):
        if not self.settings.api_key.strip():
            raise TranscriptionError("未配置 ASR 服务密钥")
        if not self.settings.model.strip():
            raise TranscriptionError("未配置 ASR 模型 ID")
        if not audio_path.is_file():
            raise TranscriptionError("缺少可转写的音频文件")
        audio = base64.b64encode(audio_path.read_bytes()).decode("ascii")
        payload = {
            "model": self.settings.model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "input_audio", "input_audio": {
                        "data": f"data:audio/wav;base64,{audio}",
                    }},
                    {"type": "text", "text": "请转写音频中的语音。"},
                ],
            }],
            "stream": False,
        }
        try:
            response = get_shared_http_client().post(
                _endpoint(self.settings.api_url, "chat/completions"),
                json=payload,
                headers={"Authorization": f"Bearer {self.settings.api_key.strip()}"},
                timeout=max(1, self.settings.timeout_seconds),
            )
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            raise TranscriptionError("无法连接百炼语音模型接口") from error
        if response.status_code >= 400:
            raise TranscriptionError(f"百炼语音模型请求失败（HTTP {response.status_code}）")
        try:
            result = response.json()
        except ValueError as error:
            raise TranscriptionError("百炼语音模型返回了无法解析的 JSON") from error
        choices = result.get("choices") if isinstance(result, dict) else None
        content = choices[0].get("message", {}).get("content") if choices else None
        if isinstance(content, list):
            content = "".join(
                str(item.get("text") or "") for item in content if isinstance(item, dict)
            )
        text = str(content or "").strip()
        if not text:
            raise TranscriptionError("百炼语音模型没有返回转写文本")
        return _parse_transcription(json.dumps({"text": text}).encode("utf-8"))


class XaiSpeechToText:
    def __init__(self, settings: TranscriptionSettings) -> None:
        self.settings = settings

    def transcribe(self, audio_path: Path, *, language: str | None = None):
        if not self.settings.api_key.strip():
            raise TranscriptionError("未配置 ASR 服务密钥")
        if not self.settings.model.strip():
            raise TranscriptionError("未配置 ASR 模型 ID")
        if not audio_path.is_file():
            raise TranscriptionError("缺少可转写的音频文件")
        content_type = "audio/wav" if audio_path.suffix.lower() == ".wav" else "audio/mpeg"
        body, boundary = _multipart_body(
            {"model": self.settings.model},
            file_field="file",
            file_name=audio_path.name,
            file_bytes=audio_path.read_bytes(),
            content_type=content_type,
        )
        try:
            response = get_shared_http_client().post(
                _endpoint(self.settings.api_url, "stt"),
                content=body,
                headers={
                    "Authorization": f"Bearer {self.settings.api_key.strip()}",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
                timeout=max(1, self.settings.timeout_seconds),
            )
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            raise TranscriptionError("无法连接 xAI 语音转写接口") from error
        if response.status_code >= 400:
            raise TranscriptionError(f"xAI 语音转写请求失败（HTTP {response.status_code}）")
        return _parse_transcription(response.content)


def create_transcriber(settings: TranscriptionSettings):
    provider = (settings.provider or "").strip().lower()
    if provider in {"bailian", "aliyun", "alibaba", "dashscope", "qwen"}:
        return DashScopeQwenAsr(settings)
    if provider in {"xai", "grok"}:
        return XaiSpeechToText(settings)
    return OpenAICompatibleTranscriber(settings)


def discover_asr_models(settings: TranscriptionSettings) -> tuple[list[str], bool, str]:
    provider = (settings.provider or "").strip().lower()
    provider = {
        "aliyun": "bailian", "alibaba": "bailian", "dashscope": "bailian",
        "qwen": "bailian", "glm": "zhipu", "grok": "xai",
    }.get(provider, provider)
    if provider in ASR_MODEL_CANDIDATES:
        return (
            list(ASR_MODEL_CANDIDATES[provider]),
            False,
            "平台没有可用的语音模型目录，请选择候选或手动填写模型 ID",
        )
    try:
        models = OpenAICompatibleTranscriber(settings).list_models()
    except AsrModelsUnavailable as error:
        return [], False, str(error)
    except AsrProviderError:
        raise
    return list(models), True, "已获取语音模型目录"


def test_asr_connection(settings: TranscriptionSettings) -> str:
    if not settings.api_key.strip():
        raise AsrProviderError("请先填写 API Key")
    if not settings.model.strip():
        raise AsrProviderError("请先填写模型 ID")
    sample = Path(__file__).with_name("assets") / "selftest.wav"
    transcript = create_transcriber(settings).transcribe(sample)
    if not transcript.segments:
        raise AsrProviderError("语音模型没有返回转写结果")
    return "连接成功，已收到语音转写响应"
