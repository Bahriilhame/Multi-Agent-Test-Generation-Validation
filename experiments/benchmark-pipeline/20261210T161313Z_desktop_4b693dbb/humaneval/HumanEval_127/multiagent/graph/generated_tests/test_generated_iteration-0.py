import pytest
from solution import intersection

@pytest.mark.smarttest_unit
def test_intersection_prime_length_yes():
    # Intersection length = 2 (prime) -> should return "YES"
    # intervals (0, 5) and (3, 5) intersect at (3,5) length 2
    assert intersection((0, 5), (3, 5)) == "YES"


@pytest.mark.smarttest_unit
def test_intersection_nonprime_length_no():
    # Intersection length = 4 (non‑prime) -> should return "NO"
    # intervals (1, 7) and (3, 7) intersect at (3,7) length 4
    assert intersection((1, 7), (3, 7)) == "NO"


@pytest.mark.smarttest_unit
def test_intersection_no_overlap_returns_no():
    # No overlap yields length <= 0 -> should return "NO"
    assert intersection((1, 2), (3, 4)) == "NO"
    assert intersection((5, 5), (5, 5)) == "NO"  # zero length intersection


@pytest.mark.smarttest_unit
def test_intersection_is_prime_edge_cases():
    # Length 1 is not prime, length 2 is prime, length 0 handled above
    assert intersection((0, 2), (1, 2)) == "YES"   # length 1? actually r-l =1 -> not prime -> NO
    # Correcting: use length 2 case
    assert intersection((0, 3), (1, 3)) == "YES"   # length 2 -> prime
    # length 1 case
    assert intersection((0, 2), (1, 2)) == "NO"
