"""Optional SSRF-guarded reranking; failures preserve the RRF ordering."""
import json
import math
import os
import time
from typing import Protocol
from urllib.request import Request
from app.core import ssrf
from app.core.config import settings

RERANK_SCORE_THRESHOLD = 0.35


class Reranker(Protocol):
    def rerank(self, query: str, items: list[dict], top_k: int) -> list[dict]: ...


class IdentityReranker:
    model = "identity"
    used_fallback = False

    def rerank(self, query, items, top_k):
        return items[:top_k]


class OpenAICompatibleReranker:
    def __init__(self, base_url: str, api_key: str = "", model: str = "BAAI/bge-reranker-v2-m3",
                 *, allow_loopback: bool = False):
        self.base_url = ssrf.validate_outbound_url(base_url, allow_loopback=allow_loopback)
        self.api_key, self.model, self.allow_loopback = api_key, model, allow_loopback
        self.used_fallback = False

    def rerank(self, query, items, top_k):
        self.used_fallback = False
        began = time.monotonic()
        try:
            url = ssrf.validate_outbound_url(self.base_url, allow_loopback=self.allow_loopback)
            req = Request(url + "/rerank", data=json.dumps({"model": self.model, "query": query,
                "documents": [i["text"] for i in items], "top_n": len(items)}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"})
            with ssrf.safe_opener().open(req, timeout=3.0) as response:
                data = json.loads(response.read())["results"]
            if time.monotonic() - began > 3.0 or len(data) != len(items):
                raise ValueError("Invalid rerank response")
            seen, result = set(), []
            for row in data:
                index, score = row["index"], float(row["relevance_score"])
                if type(index) is not int or not 0 <= index < len(items) or index in seen or not math.isfinite(score):
                    raise ValueError("Invalid rerank result")
                seen.add(index)
                result.append({**items[index], "rerank_score": score})
            return sorted(result, key=lambda x: -x["rerank_score"])[:top_k]
        except Exception:
            self.used_fallback = True
            return items[:top_k]


def get_reranker() -> Reranker:
    url = os.getenv("RERANK_BASE_URL", "").strip()
    if settings.model_provider == "mock" or not url:
        return IdentityReranker()
    return OpenAICompatibleReranker(url, os.getenv("RERANK_API_KEY", ""),
                                   os.getenv("RERANK_MODEL", "BAAI/bge-reranker-v2-m3"))
