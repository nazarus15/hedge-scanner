"""Single-elimination bracket: who can meet whom, and how many matches are left.

Slots are listed in bracket order (len = power of 2). Slot 2k plays 2k+1 in round 1,
winners of blocks of size 2^(r-1) meet in round r. "BYE" (or None / "") marks an empty slot.

Known results are passed as a set of eliminated participants. An eliminated participant
behaves exactly like a BYE: if the whole opposing block of round r is eliminated, the
participant has already played (and won) that round, so it no longer counts.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

BYE = "BYE"


def _is_bye(slot: str | None) -> bool:
    return slot is None or slot == "" or slot.upper() == BYE


@dataclass(frozen=True)
class Bracket:
    slots: tuple[str | None, ...]          # None = BYE
    eliminated: frozenset[str] = frozenset()

    @classmethod
    def from_slots(cls, slots: Sequence[str | None], eliminated: Iterable[str] = ()) -> Bracket:
        n = len(slots)
        if n < 2 or n & (n - 1):
            raise ValueError(f"number of slots must be a power of 2 (>= 2), got {n}")
        norm = tuple(None if _is_bye(s) else s for s in slots)
        names = [s for s in norm if s is not None]
        if len(set(names)) != len(names):
            raise ValueError("duplicate participant in bracket")
        elim = frozenset(eliminated)
        unknown = elim - set(names)
        if unknown:
            raise ValueError(f"eliminated participants not in bracket: {sorted(unknown)}")
        return cls(norm, elim)

    # ---- basic views -------------------------------------------------
    @property
    def rounds(self) -> int:
        """Total number of rounds in the draw (log2 of slot count)."""
        return len(self.slots).bit_length() - 1

    @property
    def participants(self) -> list[str]:
        return [s for s in self.slots if s is not None]

    @property
    def alive(self) -> list[str]:
        return [s for s in self.slots if s is not None and s not in self.eliminated]

    def with_eliminated(self, *names: str) -> Bracket:
        return Bracket.from_slots(self.slots, self.eliminated | set(names))

    def index(self, participant: str) -> int:
        try:
            return self.slots.index(participant)
        except ValueError:
            raise KeyError(f"{participant!r} not in bracket") from None

    def alive_in(self, slots: range) -> list[str]:
        return [s for i in slots if (s := self.slots[i]) is not None and s not in self.eliminated]

    def opponent_block(self, participant: str, round_no: int) -> range:
        """Slots of the half that `participant` faces in round `round_no` (1-based)."""
        self._check_round(round_no)
        i = self.index(participant)
        size = 1 << (round_no - 1)
        sib = (i // size) ^ 1
        return range(sib * size, sib * size + size)

    # ---- queries -----------------------------------------------------
    def possible_opponents(self, participant: str, round_no: int) -> list[str]:
        """Alive participants `participant` could face in round `round_no` ([] = bye/played)."""
        return self.alive_in(self.opponent_block(participant, round_no))

    def path_rounds(self, participant: str) -> list[int]:
        """Rounds `participant` still has to play to win the title (byes/played excluded)."""
        self.index(participant)
        if participant in self.eliminated:
            return []
        return [r for r in range(1, self.rounds + 1) if self.possible_opponents(participant, r)]

    def matches_left(self, participant: str) -> int:
        """Matches still to win for the title; 0 if eliminated. Byes don't count."""
        return len(self.path_rounds(participant))

    def next_opponents(self, participant: str) -> list[str]:
        """Possible opponents in the participant's next match ([] if none left)."""
        path = self.path_rounds(participant)
        return self.possible_opponents(participant, path[0]) if path else []

    @property
    def remaining_rounds(self) -> int:
        """Rounds of the draw that still contain at least one unplayed match."""
        return max((self.matches_left(p) for p in self.alive), default=0)

    def _check_round(self, round_no: int) -> None:
        if not 1 <= round_no <= self.rounds:
            raise ValueError(f"round must be in 1..{self.rounds}, got {round_no}")
