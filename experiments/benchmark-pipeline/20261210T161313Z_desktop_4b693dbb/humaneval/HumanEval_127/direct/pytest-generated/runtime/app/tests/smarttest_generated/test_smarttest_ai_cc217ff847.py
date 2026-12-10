import pytest
from solution import intersection

def test_touching_intervals():
    # Intervals meet at a single point, length = 0 → not prime
    assert intersection((5, 10), (10, 15)) == "NO"

def test_prime_length_two():
    # Intersection length = 2 (prime) → YES
    assert intersection((0, 3), (1, 3)) == "YES"

def test_prime_length_three():
    # Intersection length = 3 (prime) → YES
    assert intersection((0, 5), (2, 5)) == "YES"

def test_nonprime_length_four():
    # Intersection length = 4 (composite) → NO
    assert intersection((0, 5), (1, 5)) == "NO"

def test_length_one_not_prime():
    # Intersection length = 1 (not prime) → NO
    assert intersection((0, 2), (1, 2)) == "NO"

def test_disjoint_intervals():
    # No overlap, length negative → NO
    assert intersection((1, 2), (3, 4)) == "NO"
