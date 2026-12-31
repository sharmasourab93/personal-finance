"""Pair two sets of records, but only when there is no doubt."""

from collections import Counter
from collections.abc import Hashable, Iterable, Mapping


def unique_pairs[Left: Hashable, Right: Hashable](
    candidates: Mapping[Left, Iterable[tuple[Right, int]]],
) -> dict[Left, tuple[Right, int]]:
    """Return each left side with its right side and the rank of the match.

    Each candidate has a rank, and the lowest is the best evidence. A pair is
    made only when both sides have no other candidate of that rank or better.
    Each side is used once. A new pair can leave another record with a single
    candidate, so the search repeats until nothing changes.
    """
    options = {left: list(found) for left, found in candidates.items()}
    pairs: dict[Left, tuple[Right, int]] = {}
    taken: set[Right] = set()
    for limit in sorted(
        {rank for found in options.values() for _, rank in found}
    ):
        while True:
            free = {
                left: [
                    (right, rank)
                    for right, rank in found
                    if rank <= limit and right not in taken
                ]
                for left, found in options.items()
                if left not in pairs
            }
            wanted = Counter(
                right for found in free.values() for right, _ in found
            )
            new = {
                left: found[0]
                for left, found in free.items()
                if len(found) == 1 and wanted[found[0][0]] == 1
            }
            if not new:
                break
            pairs.update(new)
            taken.update(right for right, _ in new.values())
    return pairs
