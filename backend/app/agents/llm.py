"""Configurable LLM + embedding provider abstraction (OpenAI or Gemini via LangChain).

When no provider is configured the agents still run: deterministic nodes (investigation, policy,
risk, execution) are unaffected, and language steps use transparent rule-based fallbacks. The mode is
recorded on every AgentExecution (`llm_mode`) and shown in the UI, so nothing pretends to be an LLM.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from functools import lru_cache
from typing import Any, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel

from app.core.config import get_settings

log = logging.getLogger("supportflow.llm")
T = TypeVar("T", bound=BaseModel)


def llm_mode() -> str:
    s = get_settings()
    if not s.llm_configured:
        return "deterministic"
    return f"{s.llm_provider}:{s.openai_model if s.llm_provider == 'openai' else s.gemini_model}"


@lru_cache
def get_chat_model() -> BaseChatModel | None:
    s = get_settings()
    if not s.llm_configured:
        return None
    if s.llm_provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=s.openai_model, api_key=s.openai_api_key, temperature=0.1, timeout=s.llm_timeout_seconds, max_retries=2)  # type: ignore[arg-type]
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(model=s.gemini_model, google_api_key=s.gemini_api_key, temperature=0.1, timeout=s.llm_timeout_seconds, max_retries=2)  # type: ignore[call-arg]


def structured(system: str, user: str, schema: type[T]) -> T | None:
    """Structured output call; returns None (caller falls back) on any provider failure."""
    model = get_chat_model()
    if model is None:
        return None
    try:
        runnable = model.with_structured_output(schema)
        out = runnable.invoke([("system", system), ("human", user)])
        return out if isinstance(out, schema) else schema.model_validate(out)
    except Exception as exc:  # provider/network/parse failure → deterministic fallback
        log.warning("structured LLM call failed: %s", type(exc).__name__)
        return None


def complete(system: str, user: str) -> str | None:
    model = get_chat_model()
    if model is None:
        return None
    try:
        res = model.invoke([("system", system), ("human", user)])
        content: Any = res.content
        if isinstance(content, list):
            content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
        return str(content).strip() or None
    except Exception as exc:
        log.warning("LLM completion failed: %s", type(exc).__name__)
        return None


# ------------------------------------------------------------------------------------ embeddings
def embedding_model_name() -> str:
    s = get_settings()
    if s.llm_provider == "openai" and s.openai_api_key:
        return f"openai:{s.openai_embedding_model}@{s.embedding_dimensions}"
    if s.llm_provider == "gemini" and s.gemini_api_key:
        return f"gemini:{s.gemini_embedding_model}"
    return f"local-hash@{s.embedding_dimensions}"


_TOKEN = re.compile(r"[a-z0-9]+")


def _hash_embed(text: str, dim: int) -> list[float]:
    """Deterministic lexical embedding (feature hashing of unigrams+bigrams). Not semantic; used
    only when no embedding provider is configured, and labelled as such."""
    vec = [0.0] * dim
    toks = _TOKEN.findall(text.lower())
    feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
    for f in feats:
        h = int(hashlib.md5(f.encode()).hexdigest(), 16)
        vec[h % dim] += 1.0 if (h >> 8) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def embed_texts(texts: list[str]) -> list[list[float]]:
    s = get_settings()
    dim = s.embedding_dimensions
    try:
        if s.llm_provider == "openai" and s.openai_api_key:
            from langchain_openai import OpenAIEmbeddings

            return OpenAIEmbeddings(model=s.openai_embedding_model, api_key=s.openai_api_key, dimensions=dim).embed_documents(texts)  # type: ignore[arg-type]
        if s.llm_provider == "gemini" and s.gemini_api_key:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            emb = GoogleGenerativeAIEmbeddings(model=s.gemini_embedding_model, google_api_key=s.gemini_api_key)  # type: ignore[call-arg]
            vecs = emb.embed_documents(texts)
            return [v[:dim] + [0.0] * max(0, dim - len(v)) for v in vecs]
    except Exception as exc:
        log.warning("embedding provider failed (%s); refusing to silently mix embedding spaces", type(exc).__name__)
        raise
    return [_hash_embed(t, dim) for t in texts]


def embed_query(text: str) -> list[float]:
    return embed_texts([text])[0]
