from solution import intersection

def check_initial(candidate):
    assert candidate((-1, 1), (0, 4)) == "NO"
    assert candidate((-2, 2), (-4, 0)) == "YES"
    assert candidate((-11, 2), (-1, -1)) == "NO"
    assert candidate((1, 2), (3, 5)) == "NO"

def test_humaneval_initial():
    check_initial(intersection)
