"""Peer assessments affect fit only after accounting for delivery budgets."""

from copy import deepcopy

import pytest

from researchpilot.team.matching import assign, summaries


@pytest.mark.parametrize("size", [2, 3, 4, 5])
def test_peers_change_the_assignment_with_fixed_self_scores(size):
    members = list("zabcd"[:size])
    tasks = list("uvxyz"[:size])
    original = dict(zip(members, tasks, strict=True))
    rotated = dict(zip(members, tasks[1:] + tasks[:1], strict=True))
    scores = {
        m: {t: 100 if original[m] == t else 0 for t in tasks} for m in members
    }
    peers = {
        m: {
            r: {t: 100 if rotated[m] == t else 0 for t in tasks}
            for r in reversed(members)
            if r != m
        }
        for m in reversed(members)
    }
    before = deepcopy((scores, peers))
    assert assign(members, tasks, scores) == original
    assert assign(members, tasks, scores, peers=peers) == rotated
    report = summaries(members, tasks, scores, peers)
    for m in members:
        assert report[m]["peer_weight"] == 70
        assert report[m]["combined_scores"][original[m]] == 30
        assert report[m]["combined_scores"][rotated[m]] == 70
    assert (scores, peers) == before


def test_missing_source_uses_the_other_source_in_full_even_for_zero_scores():
    members, tasks = list("abc"), list("xyz")
    scores = {"a": dict(x=100, y=0, z=0), "b": dict.fromkeys(tasks, 0)}
    peers = {
        "a": {},
        "b": {"a": dict(x=50, y=80, z=70), "c": dict(x=20, y=100, z=0)},
        "c": {"b": dict(x=0, y=0, z=90)},
    }
    assert summaries(members, tasks, scores, peers) == {
        "a": dict(peer_scores={}, combined_scores=scores["a"], peer_weight=0),
        "b": dict(
            peer_scores=dict(x=35, y=90, z=35),
            combined_scores=dict(x=24.5, y=63, z=24.5),
            peer_weight=70,
        ),
        "c": dict(
            peer_scores=peers["c"]["b"],
            combined_scores=peers["c"]["b"],
            peer_weight=100,
        ),
    }
    assert assign(members, tasks, scores, peers=peers) == dict(a="x", b="y", c="z")


def test_partial_budget_overrides_even_unanimous_peer_preference():
    members, tasks = ["small", "large"], ["page", "card"]
    peers = {
        "small": {"large": dict(page=100, card=0)},
        "large": {"small": dict(page=0, card=100)},
    }
    assert assign(members, tasks, {}, peers=peers)["small"] == "page"
    assert assign(
        members,
        tasks,
        {},
        peers=peers,
        capacities={"small": 100, "large": 800},
        estimates={"page": 1000},
    ) == {"small": "card", "large": "page"}


def test_exact_tie_keeps_declared_order_despite_binary_roundoff():
    # 0 + 2.8 == 0.6 + 2.2 exactly, but 0.6 + 2.2 rounds to 2.8000000000000003.
    scores = {"a": dict(x=0, y=2), "b": dict(x=5, y=0)}
    peers = {"b": {"a": dict(x=1, y=4)}, "a": {"b": dict(x=0, y=0)}}
    assert assign(["a", "b"], ["x", "y"], scores, peers=peers) == dict(a="x", b="y")


def test_rounding_the_display_cannot_decide_a_close_assignment():
    members, tasks = list("abcde"), list("uvwxy")
    scores = {m: dict.fromkeys(tasks, 0) for m in members}
    for m, t in zip("cde", "wxy", strict=True):
        scores[m][t] = 100
    scores["a"]["v"] = 1
    peers = {
        "a": {r: dict.fromkeys(tasks, 0) for r in "bcd"},
        "b": {r: dict.fromkeys(tasks, 0) for r in "acde"},
    }
    peers["a"]["b"]["v"] = 1
    peers["b"]["a"].update(u=3, v=6)
    # A gains 8/15 by taking v. B gains 21/40. Both display as a 0.53 gain.
    report = summaries(members, tasks, scores, peers)
    assert report["a"]["peer_scores"]["v"] == 0.33
    assert report["a"]["combined_scores"]["v"] == 0.53
    assert report["b"]["combined_scores"]["u"] == 0.52
    assert report["b"]["combined_scores"]["v"] == 1.05
    assert assign(members, tasks, scores, peers=peers)["a"] == "v"


_ROW = dict(x=10, y=20)
_SCORES = {"a": _ROW, "b": _ROW}


@pytest.mark.parametrize("operation", [assign, summaries])
@pytest.mark.parametrize(
    "scores,peers",
    [
        ({"a": _ROW}, None),
        ({"a": _ROW}, {}),
        ({"a": _ROW}, {"b": {}}),
        ({"c": _ROW, **_SCORES}, {}),
        ({"a": None, "b": _ROW}, {"a": {"b": _ROW}}),
        (_SCORES, []),
        (_SCORES, {"c": {}}),
        (_SCORES, {"b": []}),
        (_SCORES, {"b": {"c": _ROW}}),
        (_SCORES, {"b": {"b": _ROW}}),
        (_SCORES, {"b": {"a": None}}),
        (_SCORES, {"b": {"a": {"x": 0}}}),
        (_SCORES, {"b": {"a": {**_ROW, "z": 0}}}),
        *[
            (_SCORES, {"b": {"a": dict(x=v, y=1)}})
            for v in [-1, 101, True, False, 1.0, "42", None]
        ],
    ],
)
def test_reject_missing_member_evidence_and_invalid_ratings(operation, scores, peers):
    with pytest.raises(ValueError):
        operation(["a", "b"], ["x", "y"], scores, peers=peers)
