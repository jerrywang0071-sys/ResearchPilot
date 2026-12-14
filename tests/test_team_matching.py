from copy import deepcopy

import pytest

from researchpilot.team.matching import assign


def test_yield_contested_task_to_maximize_total_fit():
    scores = {
        "builder": {"ui": 100, "logic": 95},
        "designer": {"ui": 99, "logic": 0},
    }
    # Giving UI to its highest bidder would yield only 100 instead of 194.
    assert assign(["builder", "designer"], ["ui", "logic"], scores) == {
        "builder": "logic",
        "designer": "ui",
    }


@pytest.mark.parametrize("size", [2, 3, 4, 5])
def test_equal_bids_use_declared_order_not_score_arrival(size):
    members = ["z", "a", "c", "e", "b"][:size]
    tasks = ["内容", "测验", "交互", "布局", "存储"][:size]
    scores = {m: dict.fromkeys(reversed(tasks), 0) for m in reversed(members)}
    before = deepcopy((members, tasks, scores))
    assert assign(members, tasks, scores) == dict(zip(members, tasks, strict=True))
    assert (members, tasks, scores) == before


def test_tie_break_applies_only_among_maximizers():
    scores = {
        "a": {"x": 4, "y": 1, "z": 3},
        "b": {"x": 4, "y": 1, "z": 3},
        "c": {"x": 100, "y": 0, "z": 0},
    }
    assert assign(["a", "b", "c"], ["x", "y", "z"], scores) == {
        "a": "y",
        "b": "z",
        "c": "x",
    }


@pytest.mark.parametrize("size", [0, 1, 6])
def test_invalid_group_size_with_otherwise_valid_bids(size):
    ids = list(map(str, range(size)))
    with pytest.raises(ValueError):
        assign(ids, ids, {m: dict.fromkeys(ids, 50) for m in ids})


@pytest.mark.parametrize(
    "ids",
    [
        None,
        "ab",
        ("a", "b"),
        ["a", "a"],
        ["a", []],
        ["a", 1],
        ["a", "  "],
        ["a", "b", "c"],
    ],
)
def test_invalid_members_or_tasks(ids):
    valid = ["a", "b"]
    scores = {m: dict.fromkeys(valid, 50) for m in valid}
    with pytest.raises(ValueError):
        assign(ids, valid, scores)
    with pytest.raises(ValueError):
        assign(valid, ids, scores)


@pytest.mark.parametrize("value", [-1, 101, 1.0, "100", False, True, None, {}])
def test_reject_malformed_score_even_if_other_member_would_win(value):
    scores = {"a": {"x": value, "y": 100}, "b": {"x": 100, "y": 0}}
    with pytest.raises(ValueError):
        assign(["a", "b"], ["x", "y"], scores)


_ROW = {"x": 1, "y": 2}


@pytest.mark.parametrize(
    "scores",
    [
        None,
        [],
        {"a": _ROW},
        {"a": _ROW, "b": _ROW, "c": _ROW},
        {"a": _ROW, "B": _ROW},
        {"a": _ROW, "b": [1, 2]},
        {"a": _ROW, "b": {"x": 2}},
        {"a": _ROW, "b": {"x": 2, "y": 1, "z": 0}},
        {"a": _ROW, "b": {"X": 2, "y": 1}},
    ],
)
def test_require_exact_complete_matrix(scores):
    with pytest.raises(ValueError):
        assign(["a", "b"], ["x", "y"], scores)
