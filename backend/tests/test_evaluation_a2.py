import json
from pathlib import Path

import pytest

from app import evaluation_a2


ROOT = Path(__file__).resolve().parents[2]


def test_positive_gold_keywords_are_substrings_of_the_located_passage():
    snapshot = evaluation_a2.load_snapshot()
    passages = {(passage["version"], passage["locator"]): passage["text"]
                for passage in snapshot["passages"]}
    assert len(passages) == len(snapshot["passages"])
    for question in snapshot["questions"]:
        if question["group"] == "negative":
            continue
        key = (question["expected_version"], question["expected_locator"])
        assert key in passages, question["id"]
        assert question["expected_keywords"], question["id"]
        for keyword in question["expected_keywords"]:
            assert keyword and keyword in passages[key], (question["id"], keyword)


@pytest.mark.parametrize("question_id,fraction", [
    ("F08-D", "三分之一"), ("F08-P", "三分之一"),
    ("C03-23", "三分之一"), ("C03-24", "四分之一"),
])
def test_absence_questions_and_keywords_use_teaching_week_proportions(question_id, fraction):
    snapshot = evaluation_a2.load_snapshot()
    question = next(q for q in snapshot["questions"] if q["id"] == question_id)
    assert "教学周数" in question["question"]
    assert "比例" in question["question"]
    assert "学时" not in question["question"]
    assert {"教学周数", fraction, "缺课"} <= set(question["expected_keywords"])
    passage = next(p for p in snapshot["passages"]
                   if (p["version"], p["locator"]) ==
                   (question["expected_version"], question["expected_locator"]))
    assert "教学周数" + fraction in passage["text"]


def test_checked_in_reports_are_byte_identical_and_fresh():
    checked_in = (ROOT / "evaluation/report.json").read_bytes()
    assert checked_in == (ROOT / "frontend/public/eval-report.json").read_bytes()
    report = json.loads(checked_in)
    fresh = evaluation_a2.run_evaluation(evaluation_a2.load_snapshot())
    assert report.pop("generated_at")
    assert fresh.pop("generated_at")
    assert report == fresh, "Run python -m app.evaluation_a2 to refresh both reports"


def test_gate_production_preset_matches_live_retrieval_constants():
    from app.rag import retrieval

    production = evaluation_a2.load_development()["threshold_presets"]["production"]
    assert production == {
        "coverage_strong": retrieval.COVERAGE_STRONG,
        "coverage_min": retrieval.COVERAGE_MIN,
        "sim_min": retrieval.SIM_MIN,
        "coverage_with_sim": retrieval.COVERAGE_WITH_SIM,
        "sim_with_coverage": retrieval.SIM_WITH_COVERAGE,
        "long_phrase": retrieval.LONG_PHRASE,
    }
    embedder = evaluation_a2.HashEmbeddingProvider(256)
    for pair in evaluation_a2.load_development()["pairs"]:
        evidence = {"text": pair["text"], "vector": embedder.embed([pair["text"]])[0]}
        assert evaluation_a2._gate_passes(pair, evidence, production) == evaluation_a2._gate_passes(pair, evidence)


def test_frozen_snapshot_has_the_required_36_question_groups_and_hash():
    snapshot = evaluation_a2.load_snapshot()
    questions = snapshot["questions"]
    assert len(questions) == 36
    assert sum(q["group"] == "fact" for q in questions) == 24
    assert sum(q["group"] == "conflict" for q in questions) == 6
    assert sum(q["group"] == "negative" for q in questions) == 6
    assert len({q["fact_id"] for q in questions if q["group"] == "fact"}) == 12
    assert all({"id", "question", "fact_id", "profile_grade", "expected_version",
                "expected_locator", "expected_keywords"} <= q.keys() for q in questions)
    assert snapshot["corpus_sha256"] == evaluation_a2.corpus_digest(snapshot)
    assert snapshot["chunking"] == {"parent_target": 1000, "parent_max": 1400,
                                        "child_target": 320, "child_overlap": 50,
                                        "child_hard_limit": 600}
    assert snapshot["cross_ref_enabled"] is False
    assert snapshot["candidate_budget"] == 36
    assert "evaluation/development.json" in snapshot["threshold_calibration_note"]
    assert len({q["fact_id"] for q in questions if q["group"] == "conflict"}) == 3
    assert {document["version"] for document in snapshot["documents"]} >= {
        "academic-2023-v1", "academic-2024-v2", "activities-pending",
        "activities-other-dept", "activities-similar",
    }


def test_each_candidate_returns_36_rows_and_real_generation_is_unknown():
    first = evaluation_a2.run_evaluation(evaluation_a2.load_snapshot())
    assert [candidate["name"] for candidate in first["candidates"]] == ["sparse", "hash256", "rrf"]
    assert all(len(candidate["items"]) == 36 for candidate in first["candidates"])
    assert first["generation"]["mock"]["mode"] == "mock"
    assert first["generation"].get("real") is None
    assert first["schema_version"] == "a2-v1"
    assert first["corpus_sha256"]
    assert {"generated_at", "split_date", "chunking", "candidate_budget",
            "cross_ref_enabled", "profile", "gate_ablation", "generation", "candidates"} <= first.keys()


def test_metrics_keep_wrong_versions_and_refusal_errors_separate():
    questions = [
        {"id": "p1", "group": "fact", "fact_id": "f1", "profile_grade": "2023级",
         "expected_version": "v23", "expected_locator": "p1"},
        {"id": "p2", "group": "fact", "fact_id": "f1", "profile_grade": "2023级",
         "expected_version": "v23", "expected_locator": "p1"},
        {"id": "p3", "group": "conflict", "fact_id": "f2", "profile_grade": "2024级",
         "expected_version": "v24", "expected_locator": "p2"},
        {"id": "n1", "group": "negative", "fact_id": None, "expected_version": None,
         "expected_locator": None},
    ]
    rows = [
        {"id": "p1", "rank": 2, "retrieved_version": "v22", "retrieved_locator": "p1",
         "retrieved_fact_id": "f1", "gate_passed": True},
        {"id": "p2", "rank": None, "retrieved_version": None, "retrieved_locator": None,
         "retrieved_fact_id": None, "gate_passed": False},
        {"id": "p3", "rank": 6, "retrieved_version": "v24", "retrieved_locator": "p2",
         "retrieved_fact_id": "f2", "gate_passed": False},
        {"id": "n1", "rank": 1, "retrieved_version": "vn", "retrieved_locator": "p9",
         "retrieved_fact_id": None, "gate_passed": True},
    ]
    metrics = evaluation_a2.compute_metrics(questions, rows)
    # Two paraphrases for one fact/profile count as one version-error case.
    assert metrics["wrong_version"] == 1
    # q1 has one hit and one refusal; q2 is a full refusal: first average
    # paraphrases within the two fact groups, then average groups equally.
    assert metrics["positive_false_refusal_rate"] == 0.75
    assert metrics["negative_false_answer_rate"] == 1.0
    assert metrics["hit_at_1"] == 0.0
    assert metrics["recall_at_5"] == 0.25


def test_ranking_metrics_keep_correct_rank_separate_from_top_wrong_version():
    questions = [{"id": "q1", "group": "fact", "fact_id": "f1",
                  "profile_grade": "2023级", "expected_version": "v23",
                  "expected_locator": "p1"}]
    rows = [{"id": "q1", "rank": 2, "retrieved_version": "v24",
             "retrieved_locator": "wrong-top", "gate_passed": True}]
    metrics = evaluation_a2.compute_metrics(questions, rows)
    assert metrics["mrr"] == 0.5
    assert metrics["recall_at_5"] == 1.0
    assert metrics["hit_at_1"] == 0.0
    assert metrics["wrong_version"] == 1


def test_wrong_version_counts_fact_groups_not_paraphrase_rows():
    questions = [
        {"id": "q1-direct", "group": "fact", "fact_id": "f1",
         "profile_grade": "2023级", "expected_version": "v23"},
        {"id": "q1-paraphrase", "group": "fact", "fact_id": "f1",
         "profile_grade": "2023级", "expected_version": "v23"},
        {"id": "q2", "group": "fact", "fact_id": "f2",
         "profile_grade": "2023级", "expected_version": "v23"},
    ]
    rows = [
        {"id": "q1-direct", "rank": 1, "retrieved_version": "v24", "gate_passed": True},
        {"id": "q1-paraphrase", "rank": 1, "retrieved_version": "v24", "gate_passed": True},
        {"id": "q2", "rank": 1, "retrieved_version": "v23", "gate_passed": True},
    ]
    assert evaluation_a2.compute_metrics(questions, rows)["wrong_version"] == 1


def test_generation_average_weights_paraphrases_within_fact_group():
    questions = [
        {"id": "p1-direct", "group": "fact", "fact_id": "f1", "profile_grade": "2023级"},
        {"id": "p1-paraphrase", "group": "fact", "fact_id": "f1", "profile_grade": "2023级"},
        {"id": "p2", "group": "conflict", "fact_id": "f2", "profile_grade": "2024级"},
        {"id": "n1", "group": "negative", "fact_id": None},
        {"id": "n2", "group": "negative", "fact_id": None},
    ]
    scores = {"p1-direct": 1.0, "p1-paraphrase": 0.0, "p2": 1.0, "n1": 0.0, "n2": 1.0}
    assert evaluation_a2._grouped_mean(questions, scores) == 0.625


def test_same_frozen_snapshot_reruns_identically_except_timestamp():
    snapshot = evaluation_a2.load_snapshot()
    left = evaluation_a2.run_evaluation(snapshot)
    right = evaluation_a2.run_evaluation(snapshot)
    left.pop("generated_at")
    right.pop("generated_at")
    assert left == right


def test_report_is_compatible_with_frontend_and_has_gate_rows():
    report = evaluation_a2.run_evaluation(evaluation_a2.load_snapshot())
    source = (ROOT / "frontend/src/api/evalReport.ts").read_text(encoding="utf-8")
    for key in ("schema_version", "generated_at", "corpus_sha256", "split_date", "chunking",
                "candidate_budget", "cross_ref_enabled", "profile", "candidates", "gate_ablation", "generation"):
        assert key in report and key in source
    assert isinstance(report["chunking"], str)
    assert "chunking?: string | null" in source
    assert {row["variant"] for row in report["gate_ablation"]["rows"]} == {"with_gate", "without_gate"}
    for candidate in report["candidates"]:
        assert {"hit_at_1", "mrr", "recall_at_5", "wrong_version",
                "negative_false_answer_rate", "positive_false_refusal_rate"} <= candidate["metrics"].keys()
        assert all({"id", "question", "group", "expected_version", "retrieved_version",
                    "expected_locator", "retrieved_locator", "rank", "hit", "status",
                    "failure_reason", "answer_status", "answer_failure_reason"} <= row.keys()
                   for row in candidate["items"])
        assert len(candidate["items"]) == 36
        assert candidate["metrics"]["total_items"] == 36
    assert report["generation"].get("real") is None
    assert report["gate_ablation"]["threshold_calibration_note"]


def test_snapshot_hash_rejects_question_or_gold_changes(tmp_path):
    snapshot = evaluation_a2.load_snapshot()
    snapshot["questions"][0]["expected_keywords"].append("tampered")
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    try:
        evaluation_a2.load_snapshot(path)
    except ValueError as exc:
        assert "SHA-256 mismatch" in str(exc)
    else:
        raise AssertionError("modified question/gold data must invalidate the frozen snapshot")


@pytest.mark.parametrize("field,value,message", [
    ("expected_keywords", ["not present in gold passage"], "Gold keywords"),
    ("expected_version", "missing-version", "Gold passage missing"),
    ("expected_locator", "missing-locator", "Gold passage missing"),
])
def test_snapshot_rejects_inconsistent_gold_even_with_a_matching_hash(tmp_path, field, value, message):
    snapshot = evaluation_a2.load_snapshot()
    snapshot["questions"][0][field] = value
    snapshot["corpus_sha256"] = evaluation_a2.canonical_digest(snapshot)
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        evaluation_a2.load_snapshot(path)


def test_cli_writes_identical_report_to_evaluation_and_frontend(tmp_path, monkeypatch):
    report_path = tmp_path / "report.json"
    frontend_path = tmp_path / "public" / "eval-report.json"
    code = evaluation_a2.main(["--output", str(report_path), "--frontend-output", str(frontend_path)])
    assert code == 0
    assert json.loads(report_path.read_text(encoding="utf-8")) == json.loads(frontend_path.read_text(encoding="utf-8"))
    assert report_path.read_bytes() == frontend_path.read_bytes()


def test_cli_check_detects_missing_divergent_and_stale_reports_without_writing(tmp_path):
    report_path = tmp_path / "report.json"
    frontend_path = tmp_path / "eval-report.json"
    paths = ["--output", str(report_path), "--frontend-output", str(frontend_path)]
    assert evaluation_a2.main([*paths, "--check"]) == 1
    assert not report_path.exists() and not frontend_path.exists()
    assert evaluation_a2.main(paths) == 0
    original = report_path.read_bytes()
    assert evaluation_a2.main([*paths, "--check"]) == 0
    assert report_path.read_bytes() == frontend_path.read_bytes() == original
    frontend_path.write_bytes(original + b" ")
    assert evaluation_a2.main([*paths, "--check"]) == 1
    assert report_path.read_bytes() == original
    assert frontend_path.read_bytes() == original + b" "
    stale = json.loads(original)
    stale["candidates"][0]["metrics"]["hit_at_1"] = -1
    stale_bytes = json.dumps(stale, ensure_ascii=False).encode("utf-8")
    report_path.write_bytes(stale_bytes)
    frontend_path.write_bytes(stale_bytes)
    assert evaluation_a2.main([*paths, "--check"]) == 1
    assert report_path.read_bytes() == frontend_path.read_bytes() == stale_bytes


def test_gate_calibration_uses_hashed_development_pairs_only(tmp_path):
    development = evaluation_a2.load_development()
    assert len(development["pairs"]) == 12
    assert sum(pair["relevant"] for pair in development["pairs"]) == 6
    assert not ({p["id"] for p in development["pairs"]} &
                {q["id"] for q in evaluation_a2.load_snapshot()["questions"]})
    calibration = evaluation_a2.calibrate_gate(development)
    assert calibration == evaluation_a2.calibrate_gate(development)
    assert calibration["development_sha256"] == development["corpus_sha256"]
    assert calibration["sample_count"] == 12
    assert calibration["selected_thresholds"] in development["threshold_presets"].values()
    assert len(calibration["trials"]) == 3
    development["pairs"][0]["relevant"] = False
    path = tmp_path / "dev.json"
    path.write_text(json.dumps(development, ensure_ascii=False), encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        evaluation_a2.load_development(path)


def test_metric_empty_denominators_are_unknown():
    metrics = evaluation_a2.compute_metrics([], [])
    assert all(metrics[key] is None for key in (
        "hit_at_1", "mrr", "recall_at_5", "wrong_version",
        "negative_false_answer_rate", "positive_false_refusal_rate"))


def test_hit_status_requires_the_gold_passage_at_raw_rank_one():
    report = evaluation_a2.run_evaluation(evaluation_a2.load_snapshot())
    hashed = next(candidate for candidate in report["candidates"] if candidate["name"] == "hash256")
    row = next(item for item in hashed["items"] if item["id"] == "F04-P")
    assert row["rank"] == 14
    assert row["hit"] is False
    assert row["status"] == "miss"
    assert "14" in row["failure_reason"]
    for candidate in report["candidates"]:
        for item in candidate["items"]:
            if item["status"] == "hit":
                assert item["rank"] == 1 and item["hit"] is True
            if item["hit"] is False:
                assert item["status"] != "hit"


def test_mock_citation_support_requires_gold_keywords_in_cited_evidence():
    snapshot = evaluation_a2.load_snapshot()
    question = snapshot["questions"][0]
    item = next(passage for passage in evaluation_a2._prepare(snapshot)
                if passage["version"] == question["expected_version"]
                and passage["locator"] == question["expected_locator"])
    for text, expected in (("每学期原则上最多修读99学分。", 0.0),
                           ("每学期原则上最多修读30学分。", 1.0)):
        evidence = {**item, "text": text}
        evidence["vector"] = evaluation_a2.HashEmbeddingProvider(256).embed([text])[0]
        rankings = {name: {question["id"]: [evidence]} for name in ("sparse", "rrf")}
        generation = evaluation_a2._generation_report([question], rankings, snapshot, {})
        arm = next(arm for arm in generation["mock"]["arms"] if arm["arm"] == "basic_retrieval")
        assert arm["citation_support_rate"] == expected


def test_mock_answer_header_uses_the_frozen_document_version():
    snapshot = evaluation_a2.load_snapshot()
    question = next(q for q in snapshot["questions"]
                    if q["group"] == "conflict" and q["expected_version"] == "academic-2024-v2")
    # The actual mock answer must include the v2 source header as well as the answer.
    question["expected_keywords"] = [*question["expected_keywords"], "版本 2"]
    snapshot["questions"] = [question]
    snapshot["corpus_sha256"] = evaluation_a2.corpus_digest(snapshot)
    report = evaluation_a2.run_evaluation(snapshot)
    basic = next(arm for arm in report["generation"]["mock"]["arms"]
                 if arm["arm"] == "basic_retrieval")
    assert basic["correctness_avg"] == 1.0


def test_demo_answers_grade_limits_and_pending_second_class_after_publish(demo_client):
    from sqlalchemy import select
    from app.core.db import SessionLocal
    from app.db.models import DocumentVersion
    from tests.conftest import owner_session

    owner_session(demo_client)

    def ask(question, request_id):
        created = demo_client.post("/api/v1/conversations", json={"scope": "campus"})
        assert created.status_code == 200, created.text
        response = demo_client.post(
            f"/api/v1/conversations/{created.json()['id']}/messages",
            json={"content": question, "client_request_id": request_id})
        assert response.status_code == 200, response.text
        return response.json()["assistant"]

    question = "每学期原则上最多修多少学分"
    first = ask(question, "demo-a2-2023")
    assert first["status"] == "answered" and "30" in first["content"]
    changed = demo_client.patch("/api/v1/settings/profile", json={"grade": "2024级"})
    assert changed.status_code == 200, changed.text
    second = ask(question, "demo-a2-2024")
    assert second["status"] == "answered" and "32" in second["content"]
    warning = ask("学业预警学生每学期最多修多少学分", "demo-a2-warning")
    assert warning["status"] == "answered" and "24" in warning["content"]
    pending_question = "第二课堂学分如何认定"
    assert ask(pending_question, "demo-a2-pending")["status"] == "refused"
    with SessionLocal() as db:
        version_id = db.scalar(select(DocumentVersion.id).where(
            DocumentVersion.file_name == "second-class.txt"))
    published = demo_client.post(f"/api/v1/admin/versions/{version_id}/publish", json={})
    assert published.status_code == 200, published.text
    after = ask(pending_question, "demo-a2-published")
    assert after["status"] == "answered" and "材料审核" in after["content"]
