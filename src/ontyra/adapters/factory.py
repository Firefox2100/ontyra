"""Build adapters from settings. Provider classes are imported lazily from `class_path`, so
LangChain integrations (`langchain_openai`, `langchain_ollama`, …) stay optional."""

from __future__ import annotations

import importlib
from typing import Any

from ontyra.adapters.decider import LangChainDecider, SystemOneDecider
from ontyra.adapters.embeddings import HashEmbedder, LangChainEmbedder
from ontyra.adapters.oidc import OidcProvider
from ontyra.adapters.rerank import HttpReranker, LangChainReranker, WorkerReranker
from ontyra.config import DecisionSettings, EmbeddingSettings, OidcSettings, RerankSettings
from ontyra.ports.adapters import Decider, Embedder, IdentityProvider, Reranker


def _instantiate(class_path: str | None, kwargs: dict[str, Any]) -> Any:
    if not class_path or "." not in class_path:
        raise ValueError(
            "class_path must be a dotted path such as 'langchain_openai.OpenAIEmbeddings'"
        )
    module, _, name = class_path.rpartition(".")
    try:
        cls = getattr(importlib.import_module(module), name)
    except ImportError as exc:
        raise ValueError(f"cannot import {class_path}: {exc} (install the integration)") from exc
    return cls(**kwargs)


def embedder_name(settings: EmbeddingSettings) -> str | None:
    """The name `build_embedder` gives the embedder (without loading it); None for `none`."""
    if settings.provider == "none":
        return None
    if settings.provider == "hash":
        return f"hash-{settings.dimension}"
    model = settings.name or str(settings.kwargs.get("model") or settings.class_path)
    return f"{model}:utf8-mean-v1:{settings.max_context_tokens}"


def build_embedder(settings: EmbeddingSettings) -> Embedder | None:
    if settings.provider == "none":
        return None
    if settings.provider == "hash":
        return HashEmbedder(settings.dimension)
    emb = _instantiate(settings.class_path, settings.kwargs)
    name = embedder_name(settings) or ""  # never empty for a langchain provider
    return LangChainEmbedder(
        emb,
        name=name,
        dimension=settings.dimension,
        query_prefix=settings.query_prefix,
        document_prefix=settings.document_prefix,
        max_context_tokens=settings.max_context_tokens,
    )


def build_reranker(settings: RerankSettings) -> Reranker | None:
    if settings.provider == "none":
        return None
    if settings.provider == "http":
        if not settings.url or not settings.model:
            raise ValueError("rerank provider http needs ONTYRA_RERANK__URL and __MODEL")
        return HttpReranker(
            settings.url, settings.model, api_key=settings.api_key, timeout=settings.timeout
        )
    if settings.provider == "worker":
        if not settings.url:
            raise ValueError("rerank provider worker needs ONTYRA_RERANK__URL")
        return WorkerReranker(
            settings.url,
            settings.model or "worker",
            api_key=settings.api_key,
            timeout=settings.timeout,
            train_timeout=settings.train_timeout,
        )
    return LangChainReranker(_instantiate(settings.class_path, settings.kwargs))


def build_decider(settings: DecisionSettings) -> Decider | None:
    if settings.provider == "none":
        return None
    if settings.provider == "systemone":
        if not settings.url or not settings.model:
            raise ValueError("decision provider systemone needs ONTYRA_DECISION__URL and __MODEL")
        return SystemOneDecider(
            settings.url,
            settings.model,
            api_key=settings.api_key,
            format=settings.format,
            memory_chars=settings.memory_chars,
            compare_chars=settings.compare_chars,
            timeout=settings.timeout,
        )
    model = _instantiate(settings.class_path, settings.kwargs)
    name = settings.name or str(settings.kwargs.get("model") or settings.class_path)
    return LangChainDecider(
        model,
        name=name,
        format=settings.format,
        memory_chars=settings.memory_chars,
        compare_chars=settings.compare_chars,
    )


def build_identity_provider(settings: OidcSettings) -> IdentityProvider | None:
    """The configured OpenID Connect provider, or `None` when external identity is off."""
    return OidcProvider(settings) if settings.enabled else None
