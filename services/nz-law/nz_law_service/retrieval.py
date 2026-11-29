"""
Query embeddings and reranking on DeepInfra, for semantic search over the NZ index.

The vectors must match the ones the ingest job wrote, so the model, dimensions and
query instruction are the producer's, word for word: changing the instruction needs a
recall measurement, not an edit (it says "Canadian" because the NZ index was built
with the same recipe).
"""

import httpx

from nz_law_service.constants import DEEPINFRA_API_KEY

EMBEDDINGS_URL = "https://api.deepinfra.com/v1/openai/embeddings"
INFERENCE_URL = "https://api.deepinfra.com/v1/inference"
EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-8B"
EMBEDDING_DIMENSIONS = 1024
# DeepInfra's price for the embedding model, per input token.
EMBEDDING_USD_PER_TOKEN = 1e-8
RERANK_MODEL = "Qwen/Qwen3-Reranker-4B"
QUERY_INSTRUCTION = (
    "Instruct: Given a legal question, principle or fact pattern, retrieve passages of "
    "Canadian case law and legislation that address it\nQuery: "
)
TIMEOUT = 60


def _headers() -> dict:
    if not DEEPINFRA_API_KEY:
        raise RuntimeError("Semantic search needs DEEPINFRA_API_KEY; use keyword search.")
    return {"Authorization": f"Bearer {DEEPINFRA_API_KEY}"}


def embed_query(text: str) -> tuple[list[float], float]:
    """The producer-compatible vector and its charge in USD."""
    response = httpx.post(
        EMBEDDINGS_URL,
        headers=_headers(),
        json={
            "model": EMBEDDING_MODEL,
            "input": [QUERY_INSTRUCTION + text],
            "dimensions": EMBEDDING_DIMENSIONS,
            "encoding_format": "float",
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    body = response.json()
    tokens = (body.get("usage") or {}).get("prompt_tokens", 0)
    return body["data"][0]["embedding"], tokens * EMBEDDING_USD_PER_TOKEN


def rerank(query: str, documents: list[str]) -> tuple[list[float], float]:
    """Relevance scores and DeepInfra's own reported charge."""
    response = httpx.post(
        f"{INFERENCE_URL}/{RERANK_MODEL}",
        headers=_headers(),
        json={"queries": [query], "documents": documents},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    body = response.json()
    return body["scores"], body.get("inference_status", {}).get("cost", 0.0)
