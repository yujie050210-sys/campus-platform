"""回答生成与引用校验。

Mock 生成器只做“证据句子抽取 + 编号”，不调用外部模型，也不产出资料外内容。
真实模式可替换 LLMProvider；引用校验逻辑不变。
"""
from __future__ import annotations

import ipaddress
import json
import re
from http.client import HTTPException
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.core.config import settings
from app.core.errors import AppError
from app.rag.embedding import _TOKEN_RE

MAX_ANSWER_CHARS = 1200


class LLMProvider(Protocol):
    model: str

    def generate(self, system: str, user: str) -> str: ...


class MockLLMProvider:
    """确定性的抽取式生成器。"""

    model = "mock-extractive-v1"

    def generate(self, system: str, user: str) -> str:  # pragma: no cover - 由 build_answer 直接构造
        return user

    def generate_stream(self, system: str, user: str):
        for offset in range(0, len(user), 24):
            yield user[offset:offset+24]


llm: LLMProvider = MockLLMProvider()


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class OpenAICompatibleLLMProvider:
    """OpenAI-compatible HTTP transport without external dependencies."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float):
        try:
            raw = base_url.strip()
            parts = urlsplit(raw)
            host = (parts.hostname or "").lower()
        except ValueError:
            raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503) from None
        if not host or parts.scheme.lower() not in {"http", "https"}:
            raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503)
        try:
            address = ipaddress.ip_address(host)
            mapped = getattr(address, "ipv4_mapped", None)
            if mapped is not None:
                address = mapped
            is_loopback = address.is_loopback
        except ValueError:
            is_loopback = host == "localhost"
        if not is_loopback and parts.scheme.lower() != "https":
            raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503)
        if timeout <= 0 or (settings.model_provider in {"openai", "relay"} and not api_key.strip()):
            raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503)
        self.base_url = raw.rstrip("/")
        self.api_key = api_key.strip()
        self.model = model
        self.timeout = timeout

    def generate_stream(self, system: str, user: str):
        payload = {"model": self.model, "messages": [{"role": "system", "content": system},
                   {"role": "user", "content": user}], "temperature": 0, "stream": True}
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            req = Request(self.base_url + "/chat/completions", data=json.dumps(payload).encode(), headers=headers)
            with build_opener(_RejectRedirects()).open(req, timeout=self.timeout) as response:
                data = []
                for raw in response:
                    line = raw.decode("utf-8").rstrip("\r\n")
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        event = "\n".join(data); data = []
                        if event == "[DONE]":
                            return
                        chunk = json.loads(event)["choices"][0].get("delta", {}).get("content", "")
                        if not isinstance(chunk, str):
                            raise ValueError()
                        if chunk:
                            yield chunk
        except Exception:
            raise AppError("GENERATION_ERROR", "模型服务暂时不可用", 502) from None

    def generate(self, system: str, user: str) -> str:
        payload = {"model": self.model, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": user},
        ], "temperature": 0}
        headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "CampusKnowledge/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            request = Request(self.base_url + "/chat/completions", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              headers=headers, method="POST")
            with build_opener(_RejectRedirects()).open(request, timeout=self.timeout) as response:
                content = json.loads(response.read())["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
            return content
        except HTTPError as error:
            status = error.code
            error.close()
            if 400 <= status < 500:
                raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503) from None
            raise AppError("GENERATION_ERROR", "模型服务暂时不可用", 502) from None
        except (URLError, OSError, HTTPException, ValueError, TypeError, KeyError, IndexError):
            raise AppError("GENERATION_ERROR", "模型服务暂时不可用", 502) from None


def get_llm() -> LLMProvider:
    provider = settings.model_provider
    if provider == "mock":
        return MockLLMProvider()
    if provider in {"openai", "relay", "local", "ollama", "lmstudio"}:
        return OpenAICompatibleLLMProvider(
            base_url=settings.llm_base_url, api_key=settings.llm_api_key,
            model=settings.llm_model, timeout=settings.llm_timeout_seconds,
        )
    raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503)


def _tokens(text: str) -> set[str]:
    tokens = _TOKEN_RE.findall(text.lower())
    return set(tokens) | {a + b for a, b in zip(tokens, tokens[1:])}


def _score(sentence: str, query_tokens: set[str]) -> int:
    return len(_tokens(sentence) & query_tokens)


def _pick_sentences(text: str, query_tokens: set[str], limit: int = 2) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[。！？；])|\n", text) if p.strip()]
    ranked = sorted(parts, key=lambda s: _score(s, query_tokens), reverse=True)
    chosen = [s for s in ranked if _score(s, query_tokens) > 0][:limit]
    if not chosen:
        chosen = parts[:1]
    # 保持原文顺序
    return sorted(chosen, key=lambda s: text.find(s))


def build_answer(query: str, evidence: list[dict], scope: str, llm_override: LLMProvider | None = None,
                 *, prompts: tuple[str, str] | None = None) -> dict:
    if not evidence or not any(item.get("text", "").strip() for item in evidence):
        return {"status": "refused", "answer": "", "citation_ids": [], "reason_code": "NO_EVIDENCE"}
    active_llm = llm_override if llm_override is not None else get_llm()
    if not isinstance(active_llm, MockLLMProvider):
        system, user = prompts or build_prompts(query, evidence)
        answer = active_llm.generate(system, user)
        if "NO_EVIDENCE" in answer:
            return {"status": "refused", "answer": "", "citation_ids": [], "reason_code": "NO_EVIDENCE"}
        limit = MAX_ANSWER_CHARS
        for citation in re.finditer(r"\[[0-9]+\]", answer):
            if citation.start() < limit < citation.end():
                limit = citation.start()
                break
        answer = answer[:limit]
        cited = list(dict.fromkeys(int(number) for number in re.findall(r"\[([0-9]+)\]", answer)))
        result = validate_citations({"status": "answered", "answer": answer, "citation_ids": cited, "reason_code": "OK"}, evidence)
        if result["status"] == "error":
            result["citation_ids"] = []
        return result
    query_tokens = _tokens(query)
    lines: list[str] = []
    used: list[int] = []

    for number, item in enumerate(evidence, start=1):
        sentences = _pick_sentences(item["text"], query_tokens)
        for sentence in sentences:
            if len("".join(lines)) > MAX_ANSWER_CHARS:
                break
            lines.append(f"- {sentence} [{number}]")
            if number not in used:
                used.append(number)
        if len("".join(lines)) > MAX_ANSWER_CHARS:
            break

    if not lines:
        return {"status": "refused", "answer": "", "citation_ids": [], "reason_code": "NO_EVIDENCE"}

    primary = evidence[0]
    label = "已审核发布的校园资料" if scope == "campus" else "你上传的学习资料"
    header = f"根据{label}《{primary['title']}》（版本 {primary['version_no']}，{primary['publisher']}）[1]："
    footer = "以上内容仅来自列出的已发布资料；资料未覆盖的部分我没有回答。"
    if all(item.get("is_demo") for item in evidence):
        footer += "（演示资料，用于功能验证，不代表学校真实政策。）"

    answer = "\n".join([header, "", *lines, "", footer])
    return {
        "status": "answered",
        "answer": answer,
        "citation_ids": used,
        "reason_code": "OK",
    }


def validate_citations(result: dict, evidence: list[dict]) -> dict:
    known = {i + 1 for i in range(len(evidence))}
    cited = set(result.get("citation_ids") or [])
    if result.get("status") == "answered" and not cited:
        return {**result, "status": "error", "answer": "", "reason_code": "CITATION_MISSING"}
    if not cited.issubset(known):
        return {**result, "status": "error", "answer": "", "reason_code": "CITATION_INVALID"}
    return result


PROMPT_VERSION = "campus-evidence-v2"


def build_prompts(query: str, evidence: list[dict]) -> tuple[str, str]:
    system = "只依据给定资料回答，每个论断必须带 [n] 编号；资料未覆盖问题时独占一行返回 <REFUSE_NO_EVIDENCE>，不要推测。"
    sources, remaining = [], 3500
    for number, item in enumerate(evidence, 1):
        header = f"[{number}] " if "llm_context" in item else f"[{number}] 《{item['title']}》\n"
        content = item.get("llm_context", item["text"])
        entry = (header+content)[:max(0,remaining)]
        sources.append(entry)
        remaining -= len(entry)+2
    return system, "资料：\n" + "\n\n".join(sources) + f"\n\n问题：{query}"


def result_from_text(answer: str, evidence: list[dict]) -> dict:
    if "NO_EVIDENCE" in answer:
        return {"status": "refused", "answer": "", "citation_ids": [], "reason_code": "NO_EVIDENCE"}
    limit = MAX_ANSWER_CHARS
    for citation in re.finditer(r"\[[0-9]+\]", answer):
        if citation.start() < limit < citation.end():
            limit = citation.start()
            break
    answer = answer[:limit]
    cited = list(dict.fromkeys(int(n) for n in re.findall(r"\[([0-9]+)\]",answer)))
    return validate_citations({"status": "answered", "answer": answer, "citation_ids": cited, "reason_code": "OK"}, evidence)
