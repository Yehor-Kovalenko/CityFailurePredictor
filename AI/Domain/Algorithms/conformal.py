import math
from bisect import bisect_left, insort
from collections import deque


class ConformalWindow:
    """
    The last `size` non-conformity scores of one stream.

    p_value(s) = (1 + #{s_i >= s}) / (n + 1). If the new score and the n scores
    in the window are exchangeable, P(p <= alpha) <= alpha for every alpha, so
    "flag when p <= alpha" has a false-alarm rate of at most alpha. Forecast
    errors of consecutive hours are not exactly exchangeable, so in practice
    the rate is approximate and has to be measured.
    """

    def __init__(self, size: int):
        self.size = size
        self._by_time = deque()
        self._ordered = []

    def __len__(self) -> int:
        return len(self._ordered)

    def add(self, score: float) -> None:
        if len(self._by_time) == self.size:
            oldest = self._by_time.popleft()
            del self._ordered[bisect_left(self._ordered, oldest)]

        self._by_time.append(score)
        insort(self._ordered, score)

    def largest(self) -> float | None:
        return self._ordered[-1] if self._ordered else None

    def p_value(self, score: float) -> float:
        at_least = len(self._ordered) - bisect_left(self._ordered, score)

        return (1 + at_least) / (len(self._ordered) + 1)

    def quantile(self, level: float, left_out: int = 0) -> float | None:
        """
        Split-conformal quantile: the ceil(level * (n + 1))-th smallest score,
        which covers a new exchangeable score with probability >= level.
        `left_out` scores that were kept out of the window are counted as
        larger than every score in it. None while the level cannot be reached.
        """
        rank = math.ceil(level * (len(self._ordered) + left_out + 1))

        if rank > len(self._ordered):
            return None

        return self._ordered[rank - 1]
