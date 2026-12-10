import pytest
from solution import intersection

@pytest.mark.smarttest_unit
def test_intersection_prime_length():
    # Intersection length = 2 (prime) -> YES
    assert intersection((0, 5), (3, 7)) == "YES"
    # Intersection length = 3 (prime) -> YES
    assert intersection((-5, 5), (-2, 2)) == "YES"

@pytest.mark.smarttest_unit
def test_intersection_nonprime_or_no_intersection():
    # Intersection length = 1 (not prime) -> NO
    assert intersection((1, 3), (2, 4)) == "NO"
    # No overlap -> NO
    assert intersection((0, 2), (3, 5)) == "NO"
    # Intersection length = 0 (edge) -> NO
    assert intersection((0, 2), (2, 4)) == "NO"
