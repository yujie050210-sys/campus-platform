"""回答生成与引用校验。

Mock 生成器只做“证据句子抽取 + 编号”，不调用外部模型，也不产出资料外内容。
真实模式可替换 LLMProvider；引用校验逻辑不变。
"""
from __future__ import annotations

import re
from typing import Protocol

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


llm: LLMProvider = MockLLMProvider()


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


def build_answer(query: str, evidence: list[dict], scope: str) -> dict:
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
