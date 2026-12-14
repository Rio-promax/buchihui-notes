"""Configured embedding and reranking clients for model settings."""

from __future__ import annotations

import math
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.adapters.http_client import get_shared_http_client
from app.knowledge.siliconflow_retrieval import (
    API_ROOT as SILICONFLOW_API_ROOT,
    DIMENSION as LEGACY_DIMENSION,
    EMBED_BATCH_SIZE,
    EMBEDDING_MODEL as LEGACY_EMBEDDING_MODEL,
    RERANK_MODEL as LEGACY_RERANK_MODEL,
    AskEmbeddingUnavailableError,
    SiliconFlowRetrieval,
)


RETRIEVAL_CANDIDATES = {
    "embedding": {
        "siliconflow": (LEGACY_EMBEDDING_MODEL,),
        "bailian": ("qwen3.7-text-embedding",),
        "zhipu": ("embedding-3", "embedding-2"),
        "ark": ("doubao-embedding-vision-250615",),
        "openai": ("text-embedding-3-small", "text-embedding-3-large"),
    },
    "rerank": {
        "siliconflow": (LEGACY_RERANK_MODEL, "BAAI/bge-reranker-v2-m3"),
        "bailian": ("qwen3-rerank",),
        "zhipu": ("rerank",),
    },
}


class RetrievalProviderError(AskEmbeddingUnavailableError):
    """The selected retrieval provider did not return a valid result."""


def canonical_provider(value: str) -> str:
    aliases = {
        "aliyun": "bailian",
        "alibaba": "bailian",
        "dashscope": "bailian",
        "volcengine": "ark",
        "doubao": "ark",
        "glm": "zhipu",
        "custom": "custom",
    }
    provider = value.strip().lower()
    provider = aliases.get(provider, provider)
    if provider not in {"siliconflow", "bailian", "zhipu", "ark", "openai", "custom"}:
        raise RetrievalProviderError("不支持该检索模型平台")
    return provider


def _validated_base_url(value: str) -> str:
    base_url = value.strip().rstrip("/")
    try:
        parsed = urlsplit(base_url)
    except ValueError as error:
        raise RetrievalProviderError("模型接口地址格式不正确") from error
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RetrievalProviderError("模型接口地址必须是完整的 http 或 https 地址")
    return base_url


def _strip_endpoint_suffix(value: str, suffixes: tuple[str, ...]) -> str:
    normalized = value.rstrip("/")
    for suffix in suffixes:
        if normalized.lower().endswith(suffix.lower()):
            return normalized[:-len(suffix)]
    return normalized


def _endpoint(base_url: str, suffix: str) -> str:
    normalized = base_url.rstrip("/")
    if normalized.lower().endswith(suffix.lower()):
        return normalized
    return f"{normalized}/{suffix.lstrip('/')}"


def _safe_json_request(
    method: str,
    url: str,
    api_key: str,
    *,
    payload: dict[str, object] | None = None,
    timeout: float = 30,
) -> dict[str, object]:
    try:
        response = get_shared_http_client().request(
            method,
            url,
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=max(1, int(timeout)),
        )
    except (httpx.HTTPError, TimeoutError, OSError) as error:
        raise RetrievalProviderError("无法连接检索模型接口") from error
    if response.status_code >= 400:
        raise RetrievalProviderError(f"检索模型接口返回错误（HTTP {response.status_code}）")
    try:
        result = response.json()
    except ValueError as error:
        raise RetrievalProviderError("检索模型接口返回了无法解析的 JSON") from error
    if not isinstance(result, dict):
        raise RetrievalProviderError("检索模型接口返回格式无效")
    return result


def _normalize_embedding(raw: object, dimension: int | None) -> list[float]:
    if not isinstance(raw, list) or (dimension is not None and len(raw) != dimension):
        raise RetrievalProviderError("检索模型返回的向量维度与配置不一致")
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in raw):
        raise RetrievalProviderError("检索模型返回的向量数值无效")
    vector = [float(value) for value in raw]
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        raise RetrievalProviderError("检索模型返回了零向量")
    return [value / norm for value in vector]


@dataclass(frozen=True, slots=True)
class RetrievalSettings:
    category: str
    provider: str
    api_url: str
    api_key: str
    model: str
    dimension: int | None = None


class ConfiguredRetrieval:
    """Embedding backend whose profile identity excludes credentials."""

    def __init__(self, settings: RetrievalSettings) -> None:
        if settings.category != "embedding":
            raise RetrievalProviderError("嵌入配置类别无效")
        self.provider = canonical_provider(settings.provider)
        self.api_url = _validated_base_url(_strip_endpoint_suffix(
            settings.api_url, ("/embeddings/multimodal", "/embeddings"),
        ))
        self._api_key = settings.api_key.strip()
        if not self._api_key:
            raise RetrievalProviderError("未配置嵌入模型 API Key")
        if not settings.model.strip():
            raise RetrievalProviderError("未配置嵌入模型 ID")
        if settings.dimension is not None and (
            not isinstance(settings.dimension, int) or settings.dimension < 1
        ):
            raise RetrievalProviderError("嵌入向量维度无效")
        self.model = settings.model.strip()
        self.dimension = settings.dimension
        old_default = (
            self.provider == "siliconflow"
            and self.api_url == SILICONFLOW_API_ROOT
            and self.model == LEGACY_EMBEDDING_MODEL
            and self.dimension in {None, LEGACY_DIMENSION}
        )
        if old_default:
            self.dimension = LEGACY_DIMENSION
            self.config = dict(SiliconFlowRetrieval.config)
        else:
            self.config = {
                "engine": "sqlite-vec",
                "embedding_runtime": f"{self.provider}-api",
                "api_target": self.api_url,
                "model_id": self.model,
                "dimension": self.dimension,
                "batch_size": 1 if self.provider == "ark" else EMBED_BATCH_SIZE,
                "source_map": "archive-transcript-v1",
                "span_rule": "model-advised-ordered-chunks-v1",
                "schema": "ask-index-vector-v3",
            }

    def embed_documents(self, texts: list[str], *, timeout: float = 60) -> list[list[float]]:
        if not texts:
            return []
        if self.provider == "ark":
            return [self._embed_ark(text, timeout=timeout) for text in texts]
        response = _safe_json_request(
            "POST",
            _endpoint(self.api_url, "embeddings"),
            self._api_key,
            payload={
                "model": self.model,
                "input": texts,
                **({"dimensions": self.dimension} if self.dimension is not None else {}),
            },
            timeout=timeout,
        )
        data = response.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise RetrievalProviderError("检索模型返回的向量数量不匹配")
        vectors: list[list[float] | None] = [None] * len(texts)
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("index"), int):
                raise RetrievalProviderError("检索模型返回的向量格式无效")
            index = item["index"]
            if not 0 <= index < len(texts) or vectors[index] is not None:
                raise RetrievalProviderError("检索模型返回的向量序号无效")
            raw_vector = item.get("embedding")
            if self.dimension is None:
                if not isinstance(raw_vector, list) or not raw_vector:
                    raise RetrievalProviderError("检索模型返回的向量格式无效")
                self.dimension = len(raw_vector)
                self.config["dimension"] = self.dimension
            vectors[index] = _normalize_embedding(raw_vector, self.dimension)
        if any(vector is None for vector in vectors):
            raise RetrievalProviderError("检索模型返回的向量序号不完整")
        return [vector for vector in vectors if vector is not None]

    def embed_query(self, query: str, *, timeout: float = 60) -> list[float]:
        vectors = self.embed_documents([query], timeout=timeout)
        if not vectors:
            raise RetrievalProviderError("检索模型未返回查询向量")
        return vectors[0]

    def _embed_ark(self, text: str, *, timeout: float) -> list[float]:
        response = _safe_json_request(
            "POST",
            _endpoint(self.api_url, "embeddings/multimodal"),
            self._api_key,
            payload={
                "model": self.model,
                "input": [{"type": "text", "text": text}],
                "instruction": "Represent the input text for semantic retrieval.",
                **({"dimensions": self.dimension} if self.dimension is not None else {}),
            },
            timeout=timeout,
        )
        data = response.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            vector = data[0].get("embedding")
        elif isinstance(data, dict):
            vector = data.get("embedding")
        else:
            vector = response.get("embedding")
        if self.dimension is None:
            if not isinstance(vector, list) or not vector:
                raise RetrievalProviderError("检索模型返回的向量格式无效")
            self.dimension = len(vector)
            self.config["dimension"] = self.dimension
        return _normalize_embedding(vector, self.dimension)


class ConfiguredReranker:
    def __init__(self, settings: RetrievalSettings) -> None:
        if settings.category != "rerank":
            raise RetrievalProviderError("重排配置类别无效")
        self.provider = canonical_provider(settings.provider)
        self.api_url = _validated_base_url(_strip_endpoint_suffix(
            settings.api_url, ("/reranks", "/rerank"),
        ))
        self._api_key = settings.api_key.strip()
        self.model = settings.model.strip()
        if not self._api_key:
            raise RetrievalProviderError("未配置重排模型 API Key")
        if not self.model:
            raise RetrievalProviderError("未配置重排模型 ID")
        if self.provider not in {"siliconflow", "bailian", "zhipu", "custom"}:
            raise RetrievalProviderError("该平台未接入重排模型")

    def rerank(
        self, query: str, documents: list[str], *, timeout: float = 60,
    ) -> list[tuple[int, float]]:
        if not documents:
            return []
        if self.provider == "bailian":
            url = _endpoint(self.api_url, "reranks")
            payload = {
                "model": self.model,
                "input": {"query": query, "documents": documents},
                "parameters": {"return_documents": False},
            }
        else:
            url = _endpoint(self.api_url, "rerank")
            payload = {
                "model": self.model,
                "query": query,
                "documents": documents,
                "top_n": len(documents),
                "return_documents": False,
            }
        response = _safe_json_request(
            "POST", url, self._api_key, payload=payload, timeout=timeout,
        )
        raw_results: object = response.get("results")
        if raw_results is None and isinstance(response.get("output"), dict):
            raw_results = response["output"].get("results")
        if not isinstance(raw_results, list) or len(raw_results) != len(documents):
            raise RetrievalProviderError("重排模型返回的结果数量不匹配")
        ranked: list[tuple[int, float]] = []
        seen: set[int] = set()
        for item in raw_results:
            if not isinstance(item, dict):
                raise RetrievalProviderError("重排模型返回的结果格式无效")
            index = item.get("index")
            score = item.get("relevance_score", item.get("score"))
            if (
                not isinstance(index, int)
                or not 0 <= index < len(documents)
                or index in seen
                or not isinstance(score, (int, float))
                or not math.isfinite(score)
            ):
                raise RetrievalProviderError("重排模型返回的序号或分数无效")
            seen.add(index)
            ranked.append((index, float(score)))
        return ranked


def discover_retrieval_models(
    category: str, provider: str, api_url: str, api_key: str,
) -> tuple[list[str], bool, str]:
    provider = canonical_provider(provider)
    if category not in RETRIEVAL_CANDIDATES:
        raise RetrievalProviderError("模型类别无效")
    candidates = list(RETRIEVAL_CANDIDATES[category].get(provider, ()))
    if provider == "ark" and category == "rerank":
        return [], False, "方舟尚未接入重排模型"
    if provider in {"bailian", "zhipu"} or (provider == "openai" and category == "embedding"):
        return candidates, False, "平台未提供可按模型类别核实的目录，请选择候选或手动填写模型 ID"
    suffixes = (
        ("/embeddings/multimodal", "/embeddings")
        if category == "embedding" else ("/reranks", "/rerank")
    )
    base = _validated_base_url(_strip_endpoint_suffix(api_url, suffixes))
    if not api_key.strip():
        raise RetrievalProviderError("请先填写 API Key")
    if provider == "ark":
        url = f"{_endpoint(base, 'models')}?domain=Embedding"
    elif provider == "siliconflow":
        subtype = "embedding" if category == "embedding" else "reranker"
        url = f"{_endpoint(base, 'models')}?sub_type={subtype}"
    else:
        url = _endpoint(base, "models")
    try:
        response = get_shared_http_client().get(
            url,
            headers={"Authorization": f"Bearer {api_key.strip()}"},
            timeout=20,
        )
    except (httpx.HTTPError, TimeoutError, OSError) as error:
        return candidates, False, "模型目录暂不可用，可选择候选或手动填写模型 ID"
    if response.status_code >= 400:
        return candidates, False, "平台目录不可用，可选择候选或手动填写模型 ID"
    try:
        payload = response.json()
    except ValueError:
        return candidates, False, "平台目录返回格式无效，可选择候选或手动填写模型 ID"
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return candidates, False, "平台未返回可用模型目录，可选择候选或手动填写模型 ID"
    def supports_category(item: dict[str, object]) -> bool:
        if provider == "ark":
            domain = str(item.get("domain") or "").lower()
            api_supported = item.get("api_supported")
            if api_supported is False or domain not in {"embedding", "multimodal_embedding"}:
                return False
            if isinstance(api_supported, list):
                return any(str(value).lower() in {"embeddings", "embedding", "multimodal_embedding"} for value in api_supported)
            return api_supported is True
        capability_fields = ("type", "sub_type", "task", "capability")
        values = {str(item.get(key) or "").lower() for key in capability_fields}
        if not any(values):
            return True
        if category == "embedding":
            return bool(values & {"embedding", "embeddings", "text_embedding", "multimodal_embedding"})
        return bool(values & {"rerank", "reranker", "reranking"})

    models = [
        str(item.get("id"))
        for item in entries
        if isinstance(item, dict) and isinstance(item.get("id"), str)
        and item["id"].strip() and supports_category(item)
    ]
    if not models:
        return candidates, False, "平台未返回可用模型目录，可选择候选或手动填写模型 ID"
    return models, True, "已获取模型目录"


def test_retrieval_connection(settings: RetrievalSettings) -> tuple[str, int | None]:
    if settings.category == "embedding":
        backend = ConfiguredRetrieval(settings)
        vector = backend.embed_query("模型连接测试")
        return f"连接成功，向量维度 {len(vector)}", len(vector)
    backend = ConfiguredReranker(settings)
    ranking = backend.rerank("模型连接测试", ["相关测试文本", "无关测试文本"])
    if len(ranking) != 2:
        raise RetrievalProviderError("重排模型未返回完整测试结果")
    return "连接成功，已收到两条重排结果", None
