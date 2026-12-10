import pytest
from solution import intersection

@pytest.mark.smarttest_unit
def test_intersection_prime_length_yes():
    assert intersection((0, 5), (3, 5)) == 'YES'

@pytest.mark.smarttest_unit
def test_intersection_nonprime_length_no():
    assert intersection((1, 7), (3, 7)) == 'NO'

@pytest.mark.smarttest_unit
def test_intersection_no_overlap_returns_no():
    assert intersection((1, 2), (3, 4)) == 'NO'
    assert intersection((5, 5), (5, 5)) == 'NO'

@pytest.mark.smarttest_unit
def test_intersection_is_prime_edge_cases():
    """
    Verify behavior for edge‑case intersection lengths:
    - Length 0 (no overlap) should return "NO".
    - Length 1 (not prime) should return "NO".
    - Length 2 (prime) should return "YES".
    """
    assert intersection((0, 1), (2, 3)) == 'NO'
    assert intersection((0, 2), (1, 2)) == 'NO'
    assert intersection((0, 3), (1, 3)) == 'YES'
