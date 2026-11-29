"""DeepInfra query embeddings and reranking for the existing legal search index."""

from functools import cache

import httpx

from chat_kit.constants import PROVIDER_API_KEYS
from chat_kit.lazy import load_openai

BASE_URL = "https://api.deepinfra.com/v1/openai"
INFERENCE_URL = "https://api.deepinfra.com/v1/inference"
EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-8B"
EMBEDDING_DIMENSIONS = 1024
RERANK_MODEL = "Qwen/Qwen3-Reranker-4B"
# Preserve the producer's query recipe, including its original wording; changing
# retrieval instructions needs a separate recall measurement, not an extraction.
QUERY_INSTRUCTION = (
    "Instruct: Given a legal question, principle or fact pattern, retrieve passages of "
    "Canadian case law and legislation that address it\nQuery: "
)


@cache
def _client():
    key = PROVIDER_API_KEYS.get("deepinfra")
    if not key:
        raise RuntimeError("Semantic search needs the DeepInfra API key; use keyword search.")
    return load_openai().OpenAI(api_key=key, base_url=BASE_URL)


def embed_query(text: str) -> tuple[list[float], float]:
    """The producer-compatible vector and its embedding charge in USD."""
    response = _client().embeddings.create(
        model=EMBEDDING_MODEL,
        input=[QUERY_INSTRUCTION + text],
        dimensions=EMBEDDING_DIMENSIONS,
        encoding_format="float",
    )
    tokens = response.usage.prompt_tokens if response.usage else 0
    return response.data[0].embedding, tokens * 1e-8


def rerank(query: str, documents: list[str]) -> tuple[list[float], float]:
    """Relevance scores and DeepInfra's own reported charge."""
    response = httpx.post(
        f"{INFERENCE_URL}/{RERANK_MODEL}",
        headers={"Authorization": f"Bearer {PROVIDER_API_KEYS['deepinfra']}"},
        json={"queries": [query], "documents": documents},
        timeout=60,
    )
    response.raise_for_status()
    body = response.json()
    return body["scores"], body.get("inference_status", {}).get("cost", 0.0)
