import pytest

from hedge_scanner.model.bracket import Bracket

# 12-team CFP: 16 slots, seeds 1-4 have first-round byes.
CFP = ["S1", "BYE", "S8", "S9", "S4", "BYE", "S5", "S12",
       "S3", "BYE", "S6", "S11", "S2", "BYE", "S7", "S10"]


def test_cfp_byes_do_not_count():
    b = Bracket.from_slots(CFP)
    assert b.rounds == 4
    for s in ("S1", "S2", "S3", "S4"):
        assert b.matches_left(s) == 3
    for s in ("S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12"):
        assert b.matches_left(s) == 4
    assert b.remaining_rounds == 4
    assert b.possible_opponents("S1", 1) == []
    assert b.possible_opponents("S1", 2) == ["S8", "S9"]
    assert b.possible_opponents("S1", 3) == ["S4", "S5", "S12"]
    assert b.next_opponents("S1") == ["S8", "S9"]


def test_128_draw_has_seven_matches():
    b = Bracket.from_slots([f"P{i}" for i in range(128)])
    assert b.matches_left("P0") == 7
    assert b.matches_left("P127") == 7


def test_eight_teams():
    b = Bracket.from_slots(list("ABCDEFGH"))
    assert all(b.matches_left(t) == 3 for t in "ABCDEFGH")
    assert b.possible_opponents("A", 2) == ["C", "D"]
    assert b.possible_opponents("A", 3) == list("EFGH")


def test_eliminations_reduce_n():
    b = Bracket.from_slots(list("ABCDEFGH"), eliminated={"B", "D"})
    assert b.matches_left("A") == 2           # beat B
    assert b.matches_left("C") == 2           # beat D
    assert b.matches_left("B") == 0
    assert b.next_opponents("A") == ["C"]
    assert b.remaining_rounds == 3            # E-H not played yet
    b2 = b.with_eliminated("C", "F", "G", "H")
    assert b2.matches_left("A") == 1          # final vs E
    assert b2.remaining_rounds == 1


def test_cfp_after_first_round():
    b = Bracket.from_slots(CFP, eliminated={"S9", "S12", "S11", "S10"})
    assert b.matches_left("S1") == 3
    assert b.matches_left("S8") == 3
    assert b.next_opponents("S1") == ["S8"]


def test_validation():
    with pytest.raises(ValueError):
        Bracket.from_slots(["A", "B", "C"])
    with pytest.raises(ValueError):
        Bracket.from_slots(["A", "A"])
    with pytest.raises(ValueError):
        Bracket.from_slots(["A", "B"], eliminated={"Z"})
    with pytest.raises(KeyError):
        Bracket.from_slots(["A", "B"]).matches_left("Z")
