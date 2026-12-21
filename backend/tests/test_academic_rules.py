"""B10-2 c2/c4-c9: synthetic strict rules and pure evaluation boundaries."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from itertools import permutations

import pytest
from fastapi.encoders import jsonable_encoder

from app.academics.rules import (
    evaluate_rule,
    select_effective_attempts,
    validate_rule_json,
)
from app.core.errors import AppError


def _credit(**updates):
    requirement = {
        "id": "credit", "title": "Synthetic credits", "kind": "credit_sum",
        "courses": ["Algebra"], "alternatives": [], "min_credit": 3,
        "min_gpa": None, "pass_score": None,
    }
    requirement.update(updates)
    return requirement


def _gpa(**updates):
    requirement = {
        "id": "gpa", "title": "Synthetic GPA", "kind": "gpa_avg",
        "courses": ["Algebra"], "alternatives": [], "min_credit": None,
        "min_gpa": 3, "pass_score": None,
    }
    requirement.update(updates)
    return requirement


def _rule(*requirements):
    return {"requirements": list(requirements) or [_credit()]}


def _attempt(course_name="Algebra", **updates):
    attempt = {
        "id": 1, "term": "2026-2027-1", "course_name": course_name,
        "course_kind": None, "credit": Decimal("3.00"), "score_raw": "80",
        "score_numeric": Decimal("80.00"), "gpa": Decimal("3.00"),
        "attempt_key": "a1", "created_at": "2026-11-20T00:00:00+08:00",
        "source_ref": {
            "source_kind": "academic_batch", "source_id": 1,
            "label": "Synthetic imported grades", "scope": "personal",
            "publisher": None, "source_url": None, "file_name": "synthetic.csv",
            "file_sha256": "a" * 64, "captured_at": "2026-11-20T00:00:00+08:00",
            "effective_at": None, "expires_at": None, "usable": True,
            "availability_status": "usable", "block_reason": None,
        },
    }
    attempt.update(updates)
    return attempt


def _blocked_attempt(course_name="Algebra", *, unlinked=False, **updates):
    attempt = _attempt(course_name, **updates)
    attempt["source_ref"].update(
        usable=False, availability_status="blocked_by_source",
        block_reason="source_unlinked" if unlinked else "source_not_effective",
    )
    if unlinked:
        attempt["source_ref"].update(source_id=0, label="无来源", captured_at=None)
    return attempt


def _assert_item(item, *, status, reason=None, required=3, earned=None, deficit=None):
    assert set(item) == {
        "id", "title", "status", "reason_code", "required", "earned", "deficit",
    }
    assert item["status"] == status
    assert item["reason_code"] == reason
    assert item["required"] == required
    assert item["earned"] == earned
    assert item["deficit"] == deficit


def _assert_invalid(value):
    before = deepcopy(value)
    with pytest.raises(AppError) as caught:
        validate_rule_json(value)
    assert caught.value.status_code == 422
    assert caught.value.code == "VALIDATION_ERROR"
    if not _contains_nan(value):
        assert value == before


def _contains_nan(value):
    if isinstance(value, dict):
        return any(_contains_nan(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_nan(item) for item in value)
    if isinstance(value, float):
        return value != value
    if isinstance(value, Decimal):
        return value.is_nan()
    return False


@pytest.mark.parametrize("requirement", [_credit(), _gpa()])
def test_validation_accepts_minimal_closed_rule_without_mutation(requirement):
    rule = _rule(requirement)
    before = deepcopy(rule)
    assert validate_rule_json(rule) == before
    assert rule == before


@pytest.mark.parametrize("value", [None, True, 1, 1.5, "{}", [], ()])
def test_validation_rejects_non_object_rule(value):
    _assert_invalid(value)


@pytest.mark.parametrize("value", [{}, {"requirements": [_credit()], "extra": 1}])
def test_validation_rejects_missing_or_extra_top_level_keys(value):
    _assert_invalid(value)


@pytest.mark.parametrize("requirements", [None, {}, "credit", (), [], [_credit()] * 65])
def test_validation_rejects_requirements_wrong_type_or_length(requirements):
    _assert_invalid({"requirements": requirements})


def test_validation_accepts_sixty_four_distinct_requirements():
    rule = _rule(*[_credit(id=f"req-{index}") for index in range(64)])
    assert validate_rule_json(rule) == rule


@pytest.mark.parametrize("requirement", [None, True, "credit", [], 1])
def test_validation_rejects_non_object_requirement(requirement):
    _assert_invalid(_rule(requirement))


@pytest.mark.parametrize("field", list(_credit()))
def test_validation_requires_all_eight_requirement_keys(field):
    requirement = _credit()
    del requirement[field]
    _assert_invalid(_rule(requirement))


def test_validation_rejects_undeclared_requirement_key():
    _assert_invalid(_rule(_credit(unexpected=True)))


def test_validation_rejects_duplicate_requirement_id():
    _assert_invalid(_rule(_credit(), _gpa(id="credit")))


@pytest.mark.parametrize("field,limit", [("id", 32), ("title", 64)])
@pytest.mark.parametrize("value", ["", None, True, 5, [], {}])
def test_validation_rejects_non_string_or_empty_labels(field, limit, value):
    _assert_invalid(_rule(_credit(**{field: value})))


@pytest.mark.parametrize("field,limit", [("id", 32), ("title", 64)])
def test_validation_rejects_labels_over_character_limit(field, limit):
    _assert_invalid(_rule(_credit(**{field: "课" * (limit + 1)})))


def test_validation_accepts_exact_label_and_course_character_limits():
    rule = _rule(_credit(
        id="序" * 32, title="课" * 64,
        courses=["主" * 64], alternatives=["替" * 64],
    ))
    assert validate_rule_json(rule) == rule


@pytest.mark.parametrize("kind", ["sum", "CREDIT_SUM", "", None, True, [], {}])
def test_validation_rejects_unknown_or_wrong_type_operator(kind):
    _assert_invalid(_rule(_credit(kind=kind)))


@pytest.mark.parametrize("field", ["courses", "alternatives"])
@pytest.mark.parametrize("value", [None, "Algebra", (), {}, True, 1])
def test_validation_requires_course_arrays(field, value):
    _assert_invalid(_rule(_credit(**{field: value})))


def test_validation_rejects_empty_courses():
    _assert_invalid(_rule(_credit(courses=[])))


@pytest.mark.parametrize("field", ["courses", "alternatives"])
def test_validation_rejects_more_than_sixty_four_courses(field):
    _assert_invalid(_rule(_credit(**{field: ["Algebra"] * 65})))


@pytest.mark.parametrize("field", ["courses", "alternatives"])
def test_validation_accepts_sixty_four_course_names(field):
    rule = _rule(_credit(**{field: [f"Course {index}" for index in range(64)]}))
    assert validate_rule_json(rule) == rule


@pytest.mark.parametrize("field", ["courses", "alternatives"])
@pytest.mark.parametrize("value", ["", "课" * 65, None, True, 1, [], {}])
def test_validation_rejects_invalid_course_name(field, value):
    _assert_invalid(_rule(_credit(**{field: [value]})))


@pytest.mark.parametrize("factory,field", [(_credit, "min_credit"), (_gpa, "min_gpa")])
@pytest.mark.parametrize("value", [None, True, False, "3", [], {}, -1, -0.01])
def test_validation_requires_nonnegative_numeric_threshold(factory, field, value):
    _assert_invalid(_rule(factory(**{field: value})))


@pytest.mark.parametrize("factory,field", [(_credit, "min_credit"), (_gpa, "min_gpa")])
@pytest.mark.parametrize("value", [
    float("nan"), float("inf"), float("-inf"),
    Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"),
])
def test_validation_rejects_nonfinite_threshold(factory, field, value):
    _assert_invalid(_rule(factory(**{field: value})))


@pytest.mark.parametrize("factory,field", [(_credit, "min_credit"), (_gpa, "min_gpa")])
@pytest.mark.parametrize("value", [0, 0.0, 3, 3.25, Decimal("3.25")])
def test_validation_accepts_finite_numeric_threshold(factory, field, value):
    rule = _rule(factory(**{field: value}))
    assert validate_rule_json(rule) == rule


@pytest.mark.parametrize("factory,unused", [(_credit, "min_gpa"), (_gpa, "min_credit")])
@pytest.mark.parametrize("value", [0, 1, False, "", []])
def test_validation_requires_unused_threshold_to_be_null(factory, unused, value):
    _assert_invalid(_rule(factory(**{unused: value})))


@pytest.mark.parametrize("factory", [_credit, _gpa])
@pytest.mark.parametrize("value", [0, 60, False, "", []])
def test_validation_requires_reserved_pass_score_to_be_null(factory, value):
    _assert_invalid(_rule(factory(pass_score=value)))


def test_effective_attempts_select_highest_of_three_and_sort_course_names():
    attempts = [
        _attempt("Zoology", id=4),
        _attempt(id=1, score_numeric=Decimal("60"), credit=Decimal("1")),
        _attempt(id=2, score_numeric=Decimal("95"), credit=Decimal("4")),
        _attempt(id=3, score_numeric=Decimal("80"), credit=Decimal("2")),
    ]
    before = deepcopy(attempts)
    selected = select_effective_attempts(attempts)
    assert [attempt["id"] for attempt in selected] == [2, 4]
    assert [attempt["course_name"] for attempt in selected] == ["Algebra", "Zoology"]
    assert attempts == before


def test_effective_attempts_empty_input_is_empty():
    assert select_effective_attempts([]) == []


def test_effective_attempts_numeric_zero_beats_null_regardless_of_tie_fields():
    attempts = [
        _attempt(id=9, term="9999", attempt_key="zz", score_numeric=None),
        _attempt(id=1, term="0001", attempt_key="aa", score_numeric=Decimal("0")),
    ]
    assert [attempt["id"] for attempt in select_effective_attempts(attempts)] == [1]


@pytest.mark.parametrize("first,second", [
    ({"id": 9, "term": "2026-1"}, {"id": 1, "term": "2026-2"}),
    ({"id": 9, "attempt_key": "a1"}, {"id": 1, "attempt_key": "a2"}),
    ({"id": 1}, {"id": 9}),
    ({"id": 9, "term": "2026-10"}, {"id": 1, "term": "2026-2"}),
])
@pytest.mark.parametrize("score", [None, Decimal("80")])
def test_effective_attempts_break_score_ties_by_term_key_then_id(first, second, score):
    attempts = [_attempt(score_numeric=score, **first), _attempt(score_numeric=score, **second)]
    for ordering in permutations(attempts):
        assert select_effective_attempts(list(ordering))[0]["id"] == second["id"]


def test_effective_attempts_do_not_merge_distinct_course_spellings():
    attempts = [_attempt("algebra", id=2), _attempt("Algebra ", id=3), _attempt(id=1)]
    assert [attempt["id"] for attempt in select_effective_attempts(attempts)] == [1, 3, 2]


@pytest.mark.parametrize("credit,status,deficit", [
    (Decimal("3"), "met", Decimal("0")),
    (Decimal("2.25"), "unmet", Decimal("0.75")),
    (Decimal("4.25"), "met", Decimal("0")),
])
def test_credit_sum_threshold_and_deficit_boundaries(credit, status, deficit):
    result = evaluate_rule(_rule(), [_attempt(credit=credit)])
    assert set(result) == {"status", "reason_code", "items", "totals"}
    assert result["status"] == status
    assert result["reason_code"] is None
    _assert_item(result["items"][0], status=status, earned=credit, deficit=deficit)
    assert result["totals"] == {"required": 3, "earned": credit, "deficit": deficit}


def test_credit_sum_has_no_implicit_pass_score_filter():
    result = evaluate_rule(_rule(), [_attempt(score_numeric=Decimal("20"))])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


@pytest.mark.parametrize("minimum,status", [(0, "met"), (3, "unmet")])
def test_credit_sum_no_matching_courses_has_zero_earned_g8(minimum, status):
    result = evaluate_rule(_rule(_credit(min_credit=minimum)), [_attempt("Unrelated")])
    _assert_item(result["items"][0], status=status, required=minimum, earned=0, deficit=minimum)


def test_credit_sum_missing_named_course_contributes_zero_g10():
    rule = _rule(_credit(courses=["Algebra", "Geometry"], min_credit=4))
    result = evaluate_rule(rule, [_attempt()])
    _assert_item(result["items"][0], status="unmet", required=4, earned=3, deficit=1)


def test_credit_sum_existing_effective_attempt_with_null_credit_is_unknown_g4():
    result = evaluate_rule(_rule(), [_attempt(credit=None)])
    _assert_item(result["items"][0], status="unknown", reason="rule_indeterminate")
    assert result["totals"] == {"required": 3, "earned": None, "deficit": None}


@pytest.mark.parametrize("other_name", ["algebra", "Algebra ", "Algebra II", "PreAlgebra"])
def test_course_matching_is_exact(other_name):
    result = evaluate_rule(_rule(), [_attempt(other_name)])
    _assert_item(result["items"][0], status="unmet", earned=0, deficit=3)


def test_retake_credit_is_counted_once_using_the_selected_attempt():
    attempts = [
        _attempt(id=1, score_numeric=60, credit=Decimal("1")),
        _attempt(id=2, score_numeric=95, credit=Decimal("4")),
        _attempt(id=3, score_numeric=80, credit=Decimal("2")),
    ]
    result = evaluate_rule(_rule(_credit(min_credit=4)), attempts)
    _assert_item(result["items"][0], status="met", required=4, earned=4, deficit=0)


@pytest.mark.parametrize("gpas,minimum,status,earned,deficit", [
    ((2, 4), 3, "met", 3, 0),
    ((2, 3), 3, "unmet", Decimal("2.5"), Decimal("0.5")),
    ((3, 4), 3, "met", Decimal("3.5"), 0),
])
def test_gpa_average_uses_arithmetic_mean_and_threshold(gpas, minimum, status, earned, deficit):
    rule = _rule(_gpa(courses=["Algebra", "Geometry"], min_gpa=minimum))
    attempts = [
        _attempt(gpa=Decimal(gpas[0]), credit=Decimal("1")),
        _attempt("Geometry", id=2, gpa=Decimal(gpas[1]), credit=Decimal("9")),
    ]
    result = evaluate_rule(rule, attempts)
    _assert_item(result["items"][0], status=status, required=minimum, earned=earned, deficit=deficit)
    assert result["totals"] == {"required": None, "earned": None, "deficit": None}


def test_gpa_average_missing_one_matched_gpa_is_unknown_g2():
    rule = _rule(_gpa(courses=["Algebra", "Geometry"]))
    result = evaluate_rule(rule, [_attempt(), _attempt("Geometry", id=2, gpa=None)])
    _assert_item(result["items"][0], status="unknown", reason="rule_indeterminate")


def test_gpa_average_no_matches_is_unknown_even_at_zero_threshold_g2b():
    result = evaluate_rule(_rule(_gpa(min_gpa=0)), [_attempt("Unrelated")])
    _assert_item(result["items"][0], status="unknown", reason="rule_indeterminate", required=0)


def test_gpa_average_missing_named_course_is_unknown_g10():
    rule = _rule(_gpa(courses=["Algebra", "Geometry"]))
    result = evaluate_rule(rule, [_attempt(), _attempt("Unrelated", id=2)])
    _assert_item(result["items"][0], status="unknown", reason="rule_indeterminate")


def test_attempted_alternative_does_not_rescue_missing_named_gpa_course_g10():
    rule = _rule(_gpa(courses=["Algebra", "Geometry"], alternatives=["Analysis"]))
    result = evaluate_rule(rule, [_attempt(), _attempt("Analysis", id=2, gpa=4)])
    _assert_item(result["items"][0], status="unknown", reason="rule_indeterminate")


def test_gpa_average_uses_selected_attempt_gpa_not_highest_gpa():
    result = evaluate_rule(_rule(_gpa()), [
        _attempt(id=1, score_numeric=80, gpa=Decimal("4")),
        _attempt(id=2, score_numeric=90, gpa=Decimal("2")),
    ])
    _assert_item(result["items"][0], status="unmet", earned=2, deficit=1)


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_alternative_course_is_an_additional_match(factory):
    rule = _rule(factory(alternatives=["Analysis"]))
    result = evaluate_rule(rule, [_attempt("Algebra"), _attempt("Analysis", id=2)])
    expected = 6 if factory is _credit else 3
    _assert_item(result["items"][0], status="met", earned=expected, deficit=0)


def test_credit_sum_can_be_satisfied_by_alternative_alone():
    result = evaluate_rule(_rule(_credit(alternatives=["Analysis"])), [_attempt("Analysis")])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_unattempted_alternatives_are_ignored_g11(factory):
    rule = _rule(factory(alternatives=["Unattempted 1", "Unattempted 2"]))
    result = evaluate_rule(rule, [_attempt()])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


def test_alternative_gpa_participates_in_denominator_when_both_courses_attempted():
    rule = _rule(_gpa(alternatives=["Analysis"], min_gpa=3))
    result = evaluate_rule(rule, [_attempt(gpa=2), _attempt("Analysis", id=2, gpa=4)])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


def test_duplicate_course_names_in_union_do_not_duplicate_earned_credit():
    rule = _rule(_credit(courses=["Algebra", "Algebra"], alternatives=["Algebra"]))
    result = evaluate_rule(rule, [_attempt()])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


def test_attempted_alternative_with_missing_gpa_is_unknown_g11():
    rule = _rule(_gpa(alternatives=["Analysis"]))
    result = evaluate_rule(rule, [_attempt(), _attempt("Analysis", id=2, gpa=None)])
    _assert_item(result["items"][0], status="unknown", reason="rule_indeterminate")


@pytest.mark.parametrize("attempts,source_usable", [([], True), ([], False), ([_blocked_attempt()], False)])
def test_missing_rule_precedes_all_other_unknown_causes_g5(attempts, source_usable):
    assert evaluate_rule(None, attempts, rule_source_usable=source_usable) == {
        "status": "unknown", "reason_code": "rule_missing", "items": [],
        "totals": {"required": None, "earned": None, "deficit": None},
    }


@pytest.mark.parametrize("attempts", [[], [_attempt()], [_attempt(credit=None)]])
def test_rule_source_blocked_precedes_missing_or_indeterminate_grades(attempts):
    result = evaluate_rule(_rule(_credit(), _gpa()), attempts, rule_source_usable=False)
    assert result["status"] == "unknown"
    assert result["reason_code"] == "source_blocked"
    assert len(result["items"]) == 2
    for item in result["items"]:
        _assert_item(item, status="unknown", reason="source_blocked")
    assert result["totals"] == {"required": 3, "earned": None, "deficit": None}


def test_no_attempt_rows_expands_each_unknown_item_g9():
    result = evaluate_rule(_rule(_credit(min_credit=7), _gpa(min_gpa=2.5)), [])
    assert result["status"] == "unknown"
    assert result["reason_code"] == "grade_missing"
    assert len(result["items"]) == 2
    _assert_item(result["items"][0], status="unknown", reason="grade_missing", required=7)
    _assert_item(result["items"][1], status="unknown", reason="grade_missing", required=2.5)
    assert result["totals"] == {"required": 7, "earned": None, "deficit": None}


@pytest.mark.parametrize("factory", [_credit, _gpa])
@pytest.mark.parametrize("unlinked", [False, True])
def test_selected_attempt_blocked_or_unlinked_forces_unknown_g3(factory, unlinked):
    result = evaluate_rule(_rule(factory()), [_blocked_attempt(unlinked=unlinked)])
    assert result["status"] == "unknown"
    assert result["reason_code"] == "source_blocked"
    _assert_item(result["items"][0], status="unknown", reason="source_blocked")


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_any_selected_matching_course_blocked_forces_unknown_g3(factory):
    rule = _rule(factory(courses=["Algebra", "Geometry"]))
    result = evaluate_rule(rule, [_attempt(), _blocked_attempt("Geometry", id=2)])
    _assert_item(result["items"][0], status="unknown", reason="source_blocked")


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_blocked_lower_scoring_attempt_does_not_block_effective_attempt(factory):
    result = evaluate_rule(_rule(factory()), [
        _blocked_attempt(id=1, score_numeric=70), _attempt(id=2, score_numeric=90),
    ])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_usable_lower_scoring_attempt_cannot_rescue_blocked_effective_attempt(factory):
    result = evaluate_rule(_rule(factory()), [
        _attempt(id=1, score_numeric=70), _blocked_attempt(id=2, score_numeric=90),
    ])
    _assert_item(result["items"][0], status="unknown", reason="source_blocked")


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_blocked_nonmatching_course_does_not_affect_requirement(factory):
    result = evaluate_rule(_rule(factory()), [_attempt(), _blocked_attempt("Unrelated", id=2)])
    _assert_item(result["items"][0], status="met", earned=3, deficit=0)


@pytest.mark.parametrize("factory", [_credit, _gpa])
def test_blocked_attempted_alternative_forces_source_blocked_g3_g11(factory):
    rule = _rule(factory(alternatives=["Analysis"]))
    result = evaluate_rule(rule, [_attempt(), _blocked_attempt("Analysis", id=2)])
    _assert_item(result["items"][0], status="unknown", reason="source_blocked")


@pytest.mark.parametrize("factory,missing", [(_credit, {"credit": None}), (_gpa, {"gpa": None})])
def test_source_blocked_precedes_indeterminate_attempt_values(factory, missing):
    result = evaluate_rule(_rule(factory()), [_blocked_attempt(**missing)])
    _assert_item(result["items"][0], status="unknown", reason="source_blocked")


def test_totals_sum_credit_items_and_exclude_gpa_g6():
    rule = _rule(
        _credit(id="one", min_credit=4),
        _credit(id="two", courses=["Geometry"], min_credit=1),
        _gpa(min_gpa=100),
    )
    result = evaluate_rule(rule, [_attempt(), _attempt("Geometry", id=2, credit=2)])
    assert result["totals"] == {"required": 5, "earned": 5, "deficit": 0}
    assert result["items"][0]["deficit"] == 1
    assert result["items"][1]["deficit"] == 0
    assert result["status"] == "unmet"


def test_totals_unknown_credit_item_nulls_earned_and_deficit_g6():
    rule = _rule(_credit(id="one", min_credit=4), _credit(id="two", courses=["Geometry"], min_credit=2))
    result = evaluate_rule(rule, [_attempt(), _attempt("Geometry", id=2, credit=None)])
    assert result["totals"] == {"required": 6, "earned": None, "deficit": None}


def test_unknown_gpa_does_not_null_credit_totals_g6():
    result = evaluate_rule(_rule(_credit(), _gpa()), [_attempt(gpa=None)])
    assert result["status"] == "unknown"
    assert result["totals"] == {"required": 3, "earned": 3, "deficit": 0}


@pytest.mark.parametrize("attempts,usable", [([], True), ([_attempt()], False), ([_attempt(gpa=None)], True)])
def test_gpa_only_rule_always_has_null_totals_g6(attempts, usable):
    result = evaluate_rule(_rule(_gpa()), attempts, rule_source_usable=usable)
    assert result["totals"] == {"required": None, "earned": None, "deficit": None}


@pytest.mark.parametrize("requirements,attempts,status,reason", [
    ([_credit(), _gpa()], [_attempt()], "met", None),
    ([_credit(min_credit=4), _gpa()], [_attempt()], "unmet", None),
    ([_credit(min_credit=4), _gpa()], [_attempt(gpa=None)], "unknown", "rule_indeterminate"),
])
def test_overall_status_is_most_conservative(requirements, attempts, status, reason):
    result = evaluate_rule(_rule(*requirements), attempts)
    assert result["status"] == status
    assert result["reason_code"] == reason


@pytest.mark.parametrize("reverse,expected", [(False, "rule_indeterminate"), (True, "source_blocked")])
def test_overall_reason_uses_first_unknown_requirement_not_global_reason_priority(reverse, expected):
    requirements = [_credit(id="missing-credit"), _gpa(id="blocked-gpa", courses=["Geometry"])]
    if reverse:
        requirements.reverse()
    result = evaluate_rule(_rule(*requirements), [_attempt(credit=None), _blocked_attempt("Geometry", id=2)])
    assert result["status"] == "unknown"
    assert result["reason_code"] == expected
    assert [item["id"] for item in result["items"]] == [item["id"] for item in requirements]


def test_evaluation_preserves_input_and_returns_json_numeric_values():
    rule = _rule(_credit(min_credit=0.3), _gpa(min_gpa=3.1))
    rule["requirements"][0]["courses"] = ["Algebra", "Geometry"]
    rule["requirements"][1]["courses"] = ["Algebra", "Geometry"]
    attempts = [
        _attempt(credit=Decimal("0.1"), gpa=Decimal("3.0")),
        _attempt("Geometry", id=2, credit=Decimal("0.2"), gpa=Decimal("3.2")),
    ]
    before_rule, before_attempts = deepcopy(rule), deepcopy(attempts)
    result = evaluate_rule(rule, attempts)
    assert rule == before_rule
    assert attempts == before_attempts
    assert result["status"] == "met"
    assert result["items"][0]["earned"] == Decimal("0.3")
    assert result["items"][1]["earned"] == Decimal("3.1")
    encoded = jsonable_encoder(result)
    for item in encoded["items"]:
        for field in ("required", "earned", "deficit"):
            assert isinstance(item[field], (int, float))
            assert not isinstance(item[field], bool)
