import pytest
from solution import intersection

@pytest.mark.smarttest_unit
def test_intersection_prime_length_yes():
    # Intersection length = 2 (prime) -> YES
    assert intersection((0, 5), (3, 7)) == "YES"  # overlap (3,5) length 2

@pytest.mark.smarttest_unit
def test_intersection_nonprime_length_no():
    # Intersection length = 4 (non‑prime) -> NO
    assert intersection((-10, 10), (0, 4)) == "NO"  # overlap (0,4) length 4

@pytest.mark.smarttest_unit
def test_intersection_point_overlap_no():
    # Overlap at a single point gives length 0 -> NO
    assert intersection((1, 3), (3, 5)) == "NO"

@pytest.mark.smarttest_unit
def test_intersection_no_overlap_no():
    # Disjoint intervals -> NO
    assert intersection((1, 2), (5, 6)) == "NO"
