# Generic mutation testing

- Status: `completed`
- Generated/executed: 3/3
- Killed: 3
- Survived: 0
- Timeouts: 0
- Mutation score: 100.0%

| ID | File | Mutation | Status | Failing generated tests |
|---|---|---|---|---|
| M001 | `solution.py` | `('Eq', 23, 'compare:0')` | killed | test_intersection_is_prime_edge_cases, test_intersection_prime_length_yes |
| M002 | `solution.py` | `('Constant', 24, 'literal')` | killed | test_intersection_is_prime_edge_cases |
| M003 | `solution.py` | `('Mod', 28, 'operator')` | killed | test_intersection_nonprime_length_no |
