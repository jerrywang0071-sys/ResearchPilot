"""One-to-one task allocation from the team's declared fit scores."""

from fractions import Fraction
from itertools import permutations
from typing import NamedTuple

_Bids = dict[str, dict[str, int]]
_Peers = dict[str, _Bids]
_PEER_WEIGHT = 70


class _Rating(NamedTuple):
    peer_scores: dict[str, Fraction]
    combined_scores: dict[str, Fraction]
    peer_weight: int


def _ratings(
    members: list[str],
    tasks: list[str],
    scores: _Bids,
    peers: _Peers | None,
) -> dict[str, _Rating]:
    """Validate all submitted rows and combine each member's available sources."""
    for ids in (members, tasks):
        if (
            type(ids) is not list
            or not 2 <= len(ids) <= 5
            or any(type(i) is not str or not i.strip() for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Expected 2–5 unique nonblank IDs")
    if len(members) != len(tasks):
        raise ValueError("Each member needs exactly one task")
    member_ids = set(members)
    if type(scores) is not dict or not scores.keys() <= member_ids:
        raise ValueError("Expected bids from known members")
    if peers is None:
        peers = {}
    if type(peers) is not dict or not peers.keys() <= member_ids:
        raise ValueError("Expected peer ratings for known members")
    task_ids = set(tasks)

    def validate(row: dict[str, int]) -> None:
        if type(row) is not dict or row.keys() != task_ids:
            raise ValueError("Each bid must cover exactly the proposed tasks")
        if any(
            type(value) is not int or not 0 <= value <= 100 for value in row.values()
        ):
            raise ValueError("Each score must be an integer from 0 to 100")

    ratings = {}
    for member in members:
        reviews = peers.get(member, {})
        if type(reviews) is not dict or not reviews.keys() <= member_ids - {member}:
            raise ValueError("Peer ratings must come from other team members")
        if member in scores:
            validate(scores[member])
        elif not reviews:
            raise ValueError("Each member needs a self or peer rating")
        for row in reviews.values():
            validate(row)

        means = {}
        if reviews:
            means = {
                t: Fraction(sum(row[t] for row in reviews.values()), len(reviews))
                for t in tasks
            }
        if member not in scores:
            ratings[member] = _Rating(means, means, 100)
        elif not reviews:
            own = {t: Fraction(scores[member][t]) for t in tasks}
            ratings[member] = _Rating({}, own, 0)
        else:
            weight = _PEER_WEIGHT
            combined = {
                t: (weight * means[t] + (100 - weight) * scores[member][t]) / 100
                for t in tasks
            }
            ratings[member] = _Rating(means, combined, weight)
    return ratings


def summaries(
    members: list[str],
    tasks: list[str],
    scores: _Bids,
    peers: _Peers | None,
) -> dict[str, dict]:
    """Return display values only. Assignment uses the unrounded fractions."""

    def display(row: dict[str, Fraction]) -> dict[str, float]:
        return {t: float(round(value, 2)) for t, value in row.items()}

    return {
        m: {
            "peer_scores": display(rating.peer_scores),
            "combined_scores": display(rating.combined_scores),
            "peer_weight": rating.peer_weight,
        }
        for m, rating in _ratings(members, tasks, scores, peers).items()
    }


def assign(
    members: list[str],
    tasks: list[str],
    scores: _Bids,
    *,
    capacities: dict[str, int] | None = None,
    estimates: dict[str, int] | None = None,
    peers: _Peers | None = None,
) -> dict[str, str]:
    """Prefer feasible deliveries, then maximize fit. Keep deterministic ties.

    Peer rows are keyed by rated member, reviewer, then task. Their mean
    carries 70% weight when paired with a self score. A sole source gets 100%.
    """
    ratings = _ratings(members, tasks, scores, peers)

    # Count known deficits even when an older plan omits one estimate.
    # Missing estimates provide no evidence of a conflict.
    capacities = capacities or {}
    estimates = estimates or {}

    def rank(order: tuple[str, ...]) -> tuple[int, int, int, Fraction]:
        over = deficit = worst = 0
        total = Fraction(0)
        for m, t in zip(members, order, strict=True):
            total += ratings[m].combined_scores[t]
            if m in capacities and t in estimates and estimates[t] > capacities[m]:
                over += 1
                gap = estimates[t] - capacities[m]
                deficit += gap
                worst = max(worst, gap)
        # Estimates are advisory. An imperfect estimate must never raise a
        # user's configured output cap, invent a bid, or skip an assignment.
        return -deficit, -worst, -over, total

    # At most 5! = 120 permutations. max keeps the first optimal ordering.
    best = max(permutations(tasks), key=rank)
    return dict(zip(members, best, strict=True))
