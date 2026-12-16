"""Deterministic offline A2 experiment over the frozen synthetic snapshot."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re

from app.rag.answering import MockLLMProvider, build_answer
from app.rag.chunking import split_hierarchy
from app.rag.embedding import HashEmbeddingProvider, cosine
from app.rag.parsing import ParsedDocument, Segment
from app.rag.tokenizer import tokenize_for_fts, expand_synonyms, equivalent_text

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_PATH = ROOT / "evaluation" / "questions.json"
DEVELOPMENT_PATH = ROOT / "evaluation" / "development.json"
CANDIDATES = ("sparse", "hash256", "rrf")


def canonical_digest(snapshot: dict) -> str:
    payload = {key: value for key, value in snapshot.items() if key != "corpus_sha256"}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_snapshot(path: Path | None = None) -> dict:
    data = json.loads((path or SNAPSHOT_PATH).read_text(encoding="utf-8"))
    questions = data.get("questions", [])
    counts = Counter(item.get("group") for item in questions)
    if len(questions) != 36 or counts != {"fact": 24, "conflict": 6, "negative": 6}:
        raise ValueError("Frozen A2 snapshot must contain 24 fact, 6 conflict and 6 negative questions")
    if data.get("candidate_budget") != 36:
        raise ValueError("Frozen A2 candidate_budget must equal 36")
    expected_chunking = {"parent_target": 1000, "parent_max": 1400,
                         "child_target": 320, "child_overlap": 50, "child_hard_limit": 600}
    if data.get("chunking") != expected_chunking:
        raise ValueError("Frozen A2 chunking parameters differ from split_hierarchy")
    actual = canonical_digest(data)
    if data.get("corpus_sha256") != actual:
        raise ValueError(f"Frozen corpus SHA-256 mismatch: expected {data.get('corpus_sha256')}, got {actual}")
    passages = {(passage.get("version"), passage.get("locator")): passage
                for passage in data.get("passages", [])}
    for question in questions:
        if question.get("group") == "negative":
            continue
        key = (question.get("expected_version"), question.get("expected_locator"))
        passage = passages.get(key)
        if passage is None:
            raise ValueError(f"Gold passage missing for {question.get('id')}")
        keywords = question.get("expected_keywords") or []
        if not keywords or any(not keyword or keyword not in passage.get("text", "")
                               for keyword in keywords):
            raise ValueError(f"Gold keywords must be passage substrings for {question.get('id')}")
    return data


def corpus_digest(snapshot: dict) -> str:
    return canonical_digest(snapshot)


def load_development(path: Path | None = None) -> dict:
    data = json.loads((path or DEVELOPMENT_PATH).read_text(encoding="utf-8"))
    if canonical_digest(data) != data.get("corpus_sha256"):
        raise ValueError("Development corpus SHA-256 mismatch")
    if len(data["pairs"]) != 12 or sum(pair["relevant"] for pair in data["pairs"]) != 6:
        raise ValueError("Gate development split requires six positive and six negative pairs")
    return data


def calibrate_gate(development: dict) -> dict:
    """Select thresholds using development labels only, before reading test outcomes."""
    trials = []
    embedder = HashEmbeddingProvider(256)
    for name, thresholds in development["threshold_presets"].items():
        decisions = [{"id": pair["id"], "relevant": pair["relevant"],
                      "accepted": _gate_passes({"question": pair["question"]},
                          {"text": pair["text"], "vector": embedder.embed([pair["text"]])[0]}, thresholds)}
                     for pair in development["pairs"]]
        false_answers = sum(row["accepted"] and not row["relevant"] for row in decisions)
        false_refusals = sum(not row["accepted"] and row["relevant"] for row in decisions)
        trials.append({"preset": name, "balanced_accuracy": 1 - (false_answers + false_refusals) / 12,
                       "false_answers": false_answers, "false_refusals": false_refusals, "items": decisions})
    selected = max(trials, key=lambda row: (row["balanced_accuracy"], -row["false_answers"], -row["false_refusals"]))
    return {"development_sha256": development["corpus_sha256"], "sample_count": 12,
            "selection_rule": development["selection_rule"], "selected_preset": selected["preset"],
            "selected_thresholds": development["threshold_presets"][selected["preset"]], "trials": trials}


def _normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower()).strip()


def _prepare(snapshot: dict) -> list[dict]:
    documents = {doc["version"]: doc for doc in snapshot["documents"]}
    grouped: dict[str, list[dict]] = {}
    for passage in snapshot["passages"]:
        grouped.setdefault(passage["version"], []).append(passage)
    embedder = HashEmbeddingProvider(256)
    rows = []
    for version, passages in grouped.items():
        metadata = documents[version]
        # Frozen document identifiers encode their revision as a -vN suffix.
        revision = re.search(r"-v(\d+)$", version)
        version_no = metadata.get("version_no", int(revision[1]) if revision else "unknown")
        segments = [Segment(text=item["text"], heading_path=metadata["title"],
                            locator={"type": "text", "paragraph": item["locator"]})
                    for item in passages]
        _, chunks = split_hierarchy(ParsedDocument(segments=segments, title=metadata["title"]))
        for chunk in chunks:
            locator = chunk["locator"].get("paragraph", metadata["title"])
            text = _normalized(chunk["content"])
            rows.append({"version": version, "version_no": version_no, "grade": metadata["grade"],
                         "department": metadata["department"], "status": metadata["status"],
                         "title": metadata["title"], "locator": locator, "text": text,
                         "tokens": Counter(tokenize_for_fts(text).split()),
                         "vector": embedder.embed([text])[0]})
    return rows


def _rank(question: dict, passages: list[dict], method: str, budget: int) -> list[dict]:
    query = _normalized(question["question"])
    terms = sorted(set(tokenize_for_fts(expand_synonyms(query)).split()))
    df = Counter(term for passage in passages for term in passage["tokens"])
    avg = sum(sum(p["tokens"].values()) for p in passages) / max(1, len(passages)) or 1
    vector = HashEmbeddingProvider(256).embed([query])[0]
    scored = []
    for passage in passages:
        counts = passage["tokens"]
        sparse = sum(math.log(1 + (len(passages) - df[term] + .5) / (df[term] + .5)) *
                     counts[term] * 2.2 / (counts[term] + 1.2 * (.25 + .75 * sum(counts.values()) / avg))
                     for term in terms if counts[term])
        dense = cosine(vector, passage["vector"])
        scored.append((passage, sparse, dense))
    tie = lambda row: (row[0]["version"], row[0]["locator"], row[0]["text"])
    sparse_order = sorted(scored, key=lambda row: (-row[1], *tie(row)))
    dense_order = sorted(scored, key=lambda row: (-row[2], *tie(row)))
    sparse_rank = {id(row[0]): rank for rank, row in enumerate(sparse_order, 1)}
    dense_rank = {id(row[0]): rank for rank, row in enumerate(dense_order, 1)}
    if method == "sparse":
        ordered = sparse_order
    elif method == "hash256":
        ordered = dense_order
    else:
        ordered = sorted(scored, key=lambda row: (
            -(1 / (60 + sparse_rank[id(row[0])]) + 1 / (60 + dense_rank[id(row[0])])),
            -row[2], -row[1], *tie(row)))
    return [{**passage, "rank": rank, "sparse_score": round(sparse, 9),
             "hash_score": round(dense, 9)}
            for rank, (passage, sparse, dense) in enumerate(ordered[:budget], 1)]


def _eligible(question: dict, passage: dict, snapshot: dict) -> bool:
    doc = next(doc for doc in snapshot["documents"] if doc["version"] == passage["version"])
    return (doc["status"] == "published" and doc["grade"] in ("", question.get("profile_grade")) and
            doc["department"] == snapshot["profile"]["department"])


def _gate_passes(question: dict, passage: dict, thresholds: dict | None = None) -> bool:
    from app.rag.retrieval import (content_grams, STOP_CHARS, COVERAGE_STRONG, COVERAGE_MIN, SIM_MIN,
                                   COVERAGE_WITH_SIM, SIM_WITH_COVERAGE, LONG_PHRASE, _longest_common)
    query = question["question"]
    text = passage["text"]
    qgrams = content_grams(query)
    coverage = len(qgrams & content_grams(text)) / max(1, len(qgrams))
    eq_query, eq_text = equivalent_text(query), equivalent_text(text)
    eq_tokens = set(re.findall(r"synonym\d+", eq_query))
    if eq_tokens:
        other = {term for term in tokenize_for_fts(re.sub(r"synonym\d+", " ", eq_query)).split()
                 if not any(char in STOP_CHARS for char in term)}
        matched = len(eq_tokens & set(re.findall(r"synonym\d+", eq_text)))
        coverage = max(coverage, (2 * matched + len(other & content_grams(eq_text))) /
                       (2 * len(eq_tokens) + len(other) or 1))
    coverage = round(coverage, 4)
    similarity = round(cosine(HashEmbeddingProvider(256).embed([query])[0], passage["vector"]), 4)
    thresholds = thresholds or {"coverage_strong": COVERAGE_STRONG, "coverage_min": COVERAGE_MIN,
        "sim_min": SIM_MIN, "coverage_with_sim": COVERAGE_WITH_SIM,
        "sim_with_coverage": SIM_WITH_COVERAGE, "long_phrase": LONG_PHRASE}
    return (coverage >= thresholds["coverage_strong"] or
            (coverage >= thresholds["coverage_min"] and similarity >= thresholds["sim_min"] and
             _longest_common(query, text) >= thresholds["long_phrase"]) or
            (coverage >= thresholds["coverage_with_sim"] and similarity >= thresholds["sim_with_coverage"]))


def _evaluate_items(questions: list[dict], rankings: dict[str, list[dict]],
                    snapshot: dict, *, gate: bool, thresholds: dict | None = None) -> list[dict]:
    items = []
    for question in questions:
        ranking = rankings[question["id"]]
        eligible = [item for item in ranking if _eligible(question, item, snapshot)]
        selected = next((item for item in eligible if not gate or _gate_passes(question, item, thresholds)), None)
        top = ranking[0] if ranking else None
        expected_version = question.get("expected_version")
        expected_locator = question.get("expected_locator")
        correct_rank = next((item["rank"] for item in ranking
                             if item["version"] == expected_version and
                             (expected_locator is None or item["locator"] == expected_locator)), None)
        if question["group"] == "negative":
            status = "false_answer" if selected else "refused"
            reason = "published applicable evidence passed the relevance gate" if selected else None
            answer_status = status
            answer_reason = reason
        else:
            # Retrieval labels and answer/gate labels are separate. A correct
            # raw rank-1 can still be refused after filtering; neither result
            # should overwrite the other.
            if top is None:
                status, reason = "miss", "no ranked candidates"
            elif top["version"] != expected_version:
                # Version/ranking errors describe the raw list, even if filtering
                # later finds applicable evidence. Never attribute that gain to ranking.
                status, reason = "wrong_version", f"rank-1 version {top['version']} differs from expected {expected_version}"
            elif correct_rank == 1:
                status, reason = "hit", None
            else:
                status, reason = "miss", (f"expected locator {expected_locator} at raw rank {correct_rank}; "
                                          f"rank-1 locator {top['locator']}")
            if selected is None:
                answer_status = "false_refusal"
                answer_reason = ("no eligible candidate passed relevance gate" if gate
                                 else "no published applicable candidate")
            else:
                answer_status = "answered"
                answer_reason = None
        items.append({"id": question["id"], "question": question["question"],
                      "group": question["group"], "fact_id": question.get("fact_id"),
                      "profile_grade": question.get("profile_grade"),
                      "expected_version": expected_version,
                      "retrieved_version": top["version"] if top else None,
                      "expected_locator": expected_locator,
                      "retrieved_locator": top["locator"] if top else None,
                      "rank": correct_rank,
                      "hit": bool(top and top["version"] == expected_version and top["locator"] == expected_locator),
                      "status": status, "failure_reason": reason,
                      "answer_status": answer_status, "answer_failure_reason": answer_reason,
                      "gate_passed": bool(selected),
                      "selected_version": selected["version"] if selected else None,
                      "selected_locator": selected["locator"] if selected else None})
    return items


def _positive_groups(questions: list[dict]) -> dict[tuple[str, str], list[dict]]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for question in questions:
        if question["group"] != "negative":
            key = (question.get("fact_id") or question["id"], question.get("profile_grade") or "")
            groups.setdefault(key, []).append(question)
    return groups


def _grouped_mean(questions: list[dict], scores: dict[str, float]) -> float | None:
    """Average paraphrases within fact/profile groups, then weight groups equally."""
    grouped: dict[tuple[str, str], list[float]] = {}
    negatives: list[float] = []
    for question in questions:
        score = scores[question["id"]]
        if question["group"] == "negative":
            negatives.append(score)
        else:
            key = (question.get("fact_id") or question["id"],
                   question.get("profile_grade") or "")
            grouped.setdefault(key, []).append(score)
    means = [sum(values) / len(values) for values in grouped.values()]
    means.extend(negatives)
    return sum(means) / len(means) if means else None


def compute_metrics(questions: list[dict], rows: list[dict]) -> dict:
    by_id = {row["id"]: row for row in rows}
    groups = _positive_groups(questions)
    reciprocal, recalled, first_hit, refused = [], [], [], []
    wrong_version_groups = 0
    for samples in groups.values():
        group_rr, group_recall, group_hit = [], [], []
        group_wrong_version = False
        for question in samples:
            row = by_id[question["id"]]
            rank = row.get("rank")
            # ``rank`` is the gold passage's position in the unfiltered candidate list.
            # Do not use eligibility/gating or the top result's version to improve ranking scores.
            correct = rank is not None
            group_rr.append(1 / rank if correct and rank else 0.0)
            group_recall.append(bool(correct and rank <= 5))
            group_hit.append(bool(correct and rank == 1))
            if row.get("retrieved_version") not in (None, question.get("expected_version")):
                group_wrong_version = True
        # Paraphrases are repeated measurements within one fact/profile group.
        # Average inside each group first, then give each group one equal vote.
        reciprocal.append(sum(group_rr) / len(group_rr))
        recalled.append(sum(group_recall) / len(group_recall))
        first_hit.append(sum(group_hit) / len(group_hit))
        refused.append(sum(not by_id[q["id"]].get("gate_passed") for q in samples) / len(samples))
        wrong_version_groups += int(group_wrong_version)
    negatives = [q for q in questions if q["group"] == "negative"]
    return {"hit_at_1": sum(first_hit) / len(first_hit) if first_hit else None,
            "mrr": sum(reciprocal) / len(reciprocal) if reciprocal else None,
            "recall_at_5": sum(recalled) / len(recalled) if recalled else None,
            "wrong_version": wrong_version_groups if groups else None,
            "negative_false_answer_rate": (sum(bool(by_id[q["id"]].get("gate_passed")) for q in negatives) / len(negatives)
                                             if negatives else None),
            "positive_false_refusal_rate": sum(refused) / len(refused) if refused else None,
            "total_items": len(questions), "positive_fact_groups": len(groups)}


def _candidate(name: str, questions: list[dict], passages: list[dict], snapshot: dict, thresholds: dict):
    rankings = {q["id"]: _rank(q, passages, name, snapshot["candidate_budget"]) for q in questions}
    items = _evaluate_items(questions, rankings, snapshot, gate=True, thresholds=thresholds)
    return {"name": name, "metrics": compute_metrics(questions, items), "items": items}, rankings


def _generation_report(questions: list[dict], rankings: dict, snapshot: dict, thresholds: dict) -> dict:
    provider = MockLLMProvider()
    arms = []
    for arm, method, use_gate in (("no_retrieval", None, False),
                                  ("basic_retrieval", "sparse", False),
                                  ("enhanced_retrieval", "rrf", True)):
        correct, citation_supported, refused = [], [], []
        for question in questions:
            ranking = rankings[method][question["id"]] if method else []
            evidence = []
            for item in ranking:
                if _eligible(question, item, snapshot) and (not use_gate or _gate_passes(question, item, thresholds)):
                    evidence.append({"text": item["text"], "title": item["title"],
                                     "version_no": item["version_no"],
                                     "publisher": "A2 synthetic snapshot", "is_demo": True})
                    break
            answer = build_answer(question["question"], evidence, "campus", llm_override=provider)
            keywords = question.get("expected_keywords") or []
            is_refused = answer["status"] == "refused"
            refused.append(is_refused)
            # A reproducible gold-keyword proxy, not semantic/human claim verification.
            citation_supported.append(not is_refused and bool(keywords) and bool(answer["citation_ids"]) and
                                      all(1 <= cite <= len(evidence) and
                                          all(word in evidence[cite - 1]["text"] for word in keywords)
                                          for cite in answer["citation_ids"]))
            if question["group"] == "negative":
                correct.append(is_refused)
            else:
                correct.append(not is_refused and all(word in answer["answer"] for word in keywords))
        correctness_by_id = {question["id"]: float(correct[index])
                             for index, question in enumerate(questions)}
        support_by_id = {question["id"]: float(not refused[index] and citation_supported[index])
                         for index, question in enumerate(questions)
                         if question["group"] != "negative"}
        refusal_accuracy_by_id = {question["id"]: float((question["group"] == "negative") == refused[index])
                                  for index, question in enumerate(questions)}
        positive_questions = [question for question in questions if question["group"] != "negative"]
        arms.append({"arm": arm, "correctness_avg": _grouped_mean(questions, correctness_by_id),
                     "citation_support_rate": _grouped_mean(positive_questions, support_by_id),
                     "refusal_accuracy": _grouped_mean(questions, refusal_accuracy_by_id),
                     "prompt_tokens": None, "completion_tokens": None, "total_tokens": None,
                     "sample_count": len(questions)})
    return {"mock": {"mode": "mock", "provider": "mock", "model_name": provider.model,
                      "note": ("抽取式 mock 已在冻结的 36 题上实跑；expected_keywords 全匹配记为正确；"
                               "引用支持率为正例事实组的关键词代理：未拒答、引用编号有效，且每个被引段落含全部金标准关键词。"
                               "这不替代人工逐主张评审，token 用量未知。"),
                      "arms": arms, "token_usage": None}, "real": None}


def run_evaluation(snapshot: dict | None = None) -> dict:
    calibration = calibrate_gate(load_development())
    thresholds = calibration["selected_thresholds"]
    snapshot = load_snapshot() if snapshot is None else snapshot
    if canonical_digest(snapshot) != snapshot.get("corpus_sha256"):
        raise ValueError("Frozen corpus SHA-256 mismatch")
    questions, passages = snapshot["questions"], _prepare(snapshot)
    candidates, by_method = [], {}
    for name in CANDIDATES:
        candidate, by_method[name] = _candidate(name, questions, passages, snapshot, thresholds)
        candidates.append(candidate)
    gated = _evaluate_items(questions, by_method["rrf"], snapshot, gate=True, thresholds=thresholds)
    ungated = _evaluate_items(questions, by_method["rrf"], snapshot, gate=False)
    gate = {"summary": "检索指标基于同一原始排序；错版按门控前 rank-1 单独统计，门控准入收益不计为排序收益。",
            "threshold_calibration_note": snapshot["threshold_calibration_note"],
            "calibration": calibration,
            "rows": [{"variant": "with_gate", **compute_metrics(questions, gated)},
                     {"variant": "without_gate", **compute_metrics(questions, ungated)}]}
    return {"schema_version": "a2-v1", "generated_at": datetime.now(timezone.utc).isoformat(),
            "corpus_sha256": snapshot["corpus_sha256"], "split_date": snapshot["split_date"],
            "chunking": ("parent {parent_target}/{parent_max}; child {child_target}/"
                          "{child_overlap}; hard limit {child_hard_limit}").format(**snapshot["chunking"]),
            "candidate_budget": snapshot["candidate_budget"],
            "cross_ref_enabled": False,
            "profile": {key: snapshot["profile"].get(key) for key in ("school_name", "department", "grade")},
            "candidates": candidates, "gate_ablation": gate,
            "generation": _generation_report(questions, by_method, snapshot, thresholds)}


def _render_summary(report: dict) -> None:
    for candidate in report["candidates"]:
        print(f"{candidate['name']}: {candidate['metrics']}")
        for item in candidate["items"]:
            if item["failure_reason"]:
                print(f"  {item['id']} [{item['status']}] {item['failure_reason']}")
            if item.get("answer_failure_reason"):
                print(f"  {item['id']} answer[{item['answer_status']}] {item['answer_failure_reason']}")
    for row in report["gate_ablation"]["rows"]:
        print(f"gate {row['variant']}: {row}")
    print(f"generation.mock arms: {report['generation']['mock']['arms']}")
    print("generation.real: unknown (not run)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the frozen A2 synthetic evaluation")
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT_PATH)
    parser.add_argument("--output", type=Path, default=ROOT / "evaluation" / "report.json")
    parser.add_argument("--frontend-output", type=Path, default=ROOT / "frontend" / "public" / "eval-report.json")
    parser.add_argument("--check", action="store_true",
                        help="Check both stored reports against a fresh run without writing")
    args = parser.parse_args(argv)
    report = run_evaluation(load_snapshot(args.snapshot))
    if args.check:
        try:
            stored_bytes = args.output.read_bytes()
            if stored_bytes != args.frontend_output.read_bytes():
                raise ValueError("stored reports differ byte-for-byte")
            stored = json.loads(stored_bytes)
            if not isinstance(stored, dict) or not stored.get("generated_at"):
                raise ValueError("stored report has no generated_at")
            stored.pop("generated_at")
            current = {key: value for key, value in report.items() if key != "generated_at"}
            if stored != current:
                raise ValueError("stored report is stale; run python -m app.evaluation_a2")
        except (OSError, ValueError) as exc:
            print(f"A2 report check failed: {exc}")
            return 1
        print("A2 reports are fresh and byte-identical (generated_at excluded from rerun comparison).")
        return 0
    encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    for path in (args.output, args.frontend_output):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(encoded, encoding="utf-8")
    _render_summary(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
