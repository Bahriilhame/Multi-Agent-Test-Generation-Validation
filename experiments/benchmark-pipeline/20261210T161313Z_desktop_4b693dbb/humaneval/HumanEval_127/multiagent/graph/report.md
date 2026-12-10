# SmartTest-AI run

```json
{
  "run_id": "graph",
  "project": {
    "root": "C:\\Users\\m\\Desktop\\Master IA ben msik\\S3\\IA Agentique\\projet\\experiments\\benchmark-pipeline\\20261210T161313Z_desktop_4b693dbb\\humaneval\\HumanEval_127\\multiagent\\project",
    "name": "project",
    "languages": [
      "Python"
    ],
    "frameworks": [],
    "package_managers": [],
    "source_files": [
      "solution.py"
    ],
    "test_files": [
      "tests/test_reference.py"
    ],
    "config_files": [
      "pytest.ini"
    ],
    "entry_points": [],
    "supported": true,
    "adapter": "python",
    "unsupported_reason": null,
    "primary_language": "Python",
    "detected_test_tools": []
  },
  "adapter": "python",
  "status": "UNCERTAIN",
  "outcome": "critic_uncertainty_review_required",
  "candidate_evaluated": true,
  "error": null,
  "coverage_before": 75.0,
  "provider_suspension": null,
  "combined_coverage_before": null,
  "coverage_metric_version": "2.0",
  "error_attribution": {},
  "coverage_after": 93.75,
  "combined_coverage_after": null,
  "branch_coverage_before": 50.0,
  "branch_coverage_after": 80.0,
  "coverage_delta_percentage_points": 18.75,
  "coverage_goal": {
    "status": "improved",
    "already_complete_at_baseline": false,
    "improved": true,
    "target_met": true,
    "best_iteration": 1
  },
  "best_generated_tests_file": "C:\\Users\\m\\Desktop\\Master IA ben msik\\S3\\IA Agentique\\projet\\experiments\\benchmark-pipeline\\20261210T161313Z_desktop_4b693dbb\\humaneval\\HumanEval_127\\multiagent\\graph\\generated_tests\\test_generated_best.py",
  "final_test_suite": "C:\\Users\\m\\Desktop\\Master IA ben msik\\S3\\IA Agentique\\projet\\experiments\\benchmark-pipeline\\20261210T161313Z_desktop_4b693dbb\\humaneval\\HumanEval_127\\multiagent\\graph\\generated_tests\\test_generated_final.py",
  "generated_test_types": {
    "test_intersection_prime_length_yes": "unit",
    "test_intersection_nonprime_length_no": "unit",
    "test_intersection_no_overlap_returns_no": "unit",
    "test_intersection_is_prime_edge_cases": "unit"
  },
  "generated_tests_by_type": {
    "unit": 4,
    "integration": 0
  },
  "generation_duration_seconds": 57.49,
  "llm_usage": {
    "total": 4,
    "calls": [
      {
        "agent": "generator",
        "iteration": 0,
        "timestamp": "2026-12-10T16:16:29.903953+00:00",
        "duration_seconds": 2.374,
        "outcome": "completed",
        "attempt": 1,
        "prompt_chars": 11510,
        "response_chars": 1230,
        "max_output_tokens": 2048,
        "output_tokens": 436,
        "error_type": null,
        "error_detail": null,
        "requested_output_tokens": 2048,
        "effective_output_tokens": 2048,
        "structured_output": false,
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "reasoning_effort": "low",
        "estimated_prompt_tokens": 2902,
        "estimated_total_tokens": 3917,
        "provider_attempts": 1,
        "prompt_tokens": 2800,
        "finish_reason": "stop"
      },
      {
        "agent": "critic",
        "iteration": 0,
        "timestamp": "2026-12-10T16:16:47.483893+00:00",
        "duration_seconds": 8.646,
        "outcome": "completed",
        "attempt": 1,
        "prompt_chars": 9000,
        "response_chars": 1277,
        "max_output_tokens": 2048,
        "output_tokens": 1447,
        "error_type": null,
        "error_detail": null,
        "requested_output_tokens": 2048,
        "effective_output_tokens": 2048,
        "structured_output": true,
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "reasoning_effort": "medium",
        "estimated_prompt_tokens": 2274,
        "estimated_total_tokens": 3069,
        "provider_quota_waits": 1,
        "provider_quota_wait_seconds": 3.829,
        "provider_quota_wait_reasons": {
          "proactive": 1
        },
        "provider_attempts": 1,
        "prompt_tokens": 2680,
        "finish_reason": "stop"
      },
      {
        "agent": "generator_repair",
        "iteration": 0,
        "timestamp": "2026-12-10T16:16:56.208607+00:00",
        "duration_seconds": 57.405,
        "outcome": "completed",
        "attempt": 1,
        "prompt_chars": 12000,
        "response_chars": 593,
        "max_output_tokens": 2048,
        "output_tokens": 283,
        "error_type": null,
        "error_detail": null,
        "requested_output_tokens": 2048,
        "effective_output_tokens": 2048,
        "structured_output": false,
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "reasoning_effort": "low",
        "estimated_prompt_tokens": 3024,
        "estimated_total_tokens": 4082,
        "provider_quota_waits": 2,
        "provider_quota_wait_seconds": 54.968,
        "provider_quota_wait_reasons": {
          "proactive": 2
        },
        "provider_attempts": 1,
        "prompt_tokens": 2910,
        "finish_reason": "stop"
      },
      {
        "agent": "critic",
        "iteration": 0,
        "timestamp": "2026-12-10T16:19:43.793283+00:00",
        "duration_seconds": 4.449,
        "outcome": "completed",
        "attempt": 1,
        "prompt_chars": 9000,
        "response_chars": 1389,
        "max_output_tokens": 2048,
        "output_tokens": 1174,
        "error_type": null,
        "error_detail": null,
        "requested_output_tokens": 2048,
        "effective_output_tokens": 2048,
        "structured_output": true,
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "reasoning_effort": "medium",
        "estimated_prompt_tokens": 2274,
        "estimated_total_tokens": 3069,
        "provider_attempts": 1,
        "prompt_tokens": 2720,
        "finish_reason": "stop"
      }
    ]
  },
  "critic": {
    "score": 85.0,
    "heuristic_score": 100.0,
    "semantic_score": 40.0,
    "accepted": false,
    "test_functions": 4,
    "assertions": 7,
    "generated_tests_passed": 4,
    "generated_tests_failed": 0,
    "feedback": [
      "Ignored free-form Analyst follow-up because no validated high-severity contract issue supported it.",
      "Semantic Critic score 40.0 is below the minimum 70.0; a high execution/heuristic score cannot override this quality gate.",
      "Critic score conflicts with verified tests: one or more critical/major claims about passing tests were refuted, or the below-threshold score has no grounded issue explaining it. The candidate is not accepted or rejected automatically; human review is required."
    ],
    "issues": [],
    "assessment_status": "uncertain",
    "raw_heuristic_score": 100.0,
    "semantic_minimum_score": 70.0,
    "critic_reported_score": null,
    "semantic_score_consistent": true,
    "semantic_score_rationale_consistent": true,
    "semantic_score_rationale_conflicts": [],
    "semantic_dimensions": {
      "contract": 4.0,
      "assertions": 6.0,
      "edge_cases": 5.0,
      "independence": 25
    },
    "semantic_dimension_justifications": {
      "contract": "Generated tests miss the closed‑interval length definition, leaving contract partially unchecked.",
      "assertions": "Tests assert correct outputs for several scenarios but omit the off‑by‑one case.",
      "edge_cases": "Edge‑case test covers negative bounds but not the minimal overlapping interval where start equals end.",
      "independence": "Python AST checks found no cross-test calls, mutable module globals, or non-function-scoped shared fixtures."
    },
    "semantic_independence_validation": {
      "reported": 20.0,
      "deterministic": 25,
      "adjusted_semantic_score": 40.0,
      "method": "AST cross-test dependency/global-state scan and pytest fixture-scope inspection"
    },
    "semantic_unsupported_issues": [
      {
        "test_name": "source",
        "severity": "major",
        "category": "source_defect",
        "evidence": "length = r - l",
        "reason": "Off‑by‑one error for closed intervals, length should be r - l + 1.",
        "suggestion": "Change to length = r - l + 1 and adjust the length > 0 check accordingly."
      }
    ],
    "semantic_refuted_issues": [],
    "regression_confirmed_critic_conflicts": [],
    "semantic_uncertain_issues": [],
    "critic_evidence_conflict": {
      "requires_human_review": true,
      "unresolved_claims": [
        {
          "test_name": "semantic score",
          "severity": "major",
          "category": "contract_uncertainty",
          "evidence": "Passing generated tests have no grounded Critic issue explaining the below-threshold semantic score.",
          "reason": "The score is not auditable from a concrete finding.",
          "suggestion": "Request a grounded human review or a new evidence-backed assessment."
        }
      ],
      "score_rationale_conflicts": []
    },
    "critic_schema_error": null,
    "critic_retry_error": null,
    "assertion_count": 7,
    "weak_assertion_count": 0,
    "strong_assertion_count": 7,
    "assertion_strength_score": 100,
    "generated_passed_tests": [
      "test_intersection_is_prime_edge_cases",
      "test_intersection_no_overlap_returns_no",
      "test_intersection_nonprime_length_no",
      "test_intersection_prime_length_yes"
    ],
    "generated_failed_tests": [],
    "execution_pass_rate": 100.0,
    "generated_execution_pass_rate": 100.0,
    "line_coverage": 93.75,
    "combined_coverage": 88.46153846153847,
    "branch_coverage": 80.0,
    "mutation_status": "completed",
    "mutation_score": 100.0,
    "mutation_killed": 3,
    "mutation_survived": 0,
    "coverage_status": "improved",
    "coverage_goal_met": true,
    "coverage_improved": true,
    "coverage_comparison_interpretable": true,
    "regression_target_met": false,
    "feedback_for_generator": [],
    "feedback_for_analyst": [],
    "next_iteration_strategy": "No targeted repair is supported by the current evidence.",
    "method": "LLM review of test code and execution evidence plus deterministic pytest/AST findings",
    "duration_seconds": 4.497,
    "stagnated": false
  },
  "execution": {
    "execution_status": "passed",
    "exit_code": 0,
    "timed_out": false,
    "collected_tests": 5,
    "passed_tests": 5,
    "failed_tests": 0,
    "skipped_tests": 0,
    "collection_errors": [],
    "environment_errors": [],
    "detailed_failure_reports": [],
    "repair_recommendations": [],
    "coverage": {
      "meta": {
        "format": 3,
        "version": "7.17.3",
        "timestamp": "2026-12-10T16:18:03.653512",
        "branch_coverage": true,
        "show_contexts": false
      },
      "files": {
        "solution.py": {
          "executed_lines": [
            2,
            22,
            23,
            24,
            25,
            26,
            27,
            28,
            29,
            32,
            33,
            34,
            35,
            36,
            37
          ],
          "summary": {
            "covered_lines": 15,
            "num_statements": 16,
            "percent_covered": 88.46153846153847,
            "percent_covered_display": "88",
            "missing_lines": 1,
            "excluded_lines": 0,
            "percent_statements_covered": 93.75,
            "percent_statements_covered_display": "94",
            "num_branches": 10,
            "num_partial_branches": 2,
            "covered_branches": 8,
            "missing_branches": 2,
            "percent_branches_covered": 80.0,
            "percent_branches_covered_display": "80"
          },
          "missing_lines": [
            30
          ],
          "excluded_lines": [],
          "executed_branches": [
            [
              23,
              24
            ],
            [
              23,
              25
            ],
            [
              25,
              26
            ],
            [
              25,
              27
            ],
            [
              27,
              28
            ],
            [
              28,
              29
            ],
            [
              35,
              36
            ],
            [
              35,
              37
            ]
          ],
          "missing_branches": [
            [
              27,
              30
            ],
            [
              28,
              27
            ]
          ],
          "functions": {
            "intersection": {
              "executed_lines": [
                22,
                32,
                33,
                34,
                35,
                36,
                37
              ],
              "summary": {
                "covered_lines": 7,
                "num_statements": 7,
                "percent_covered": 100.0,
                "percent_covered_display": "100",
                "missing_lines": 0,
                "excluded_lines": 0,
                "percent_statements_covered": 100.0,
                "percent_statements_covered_display": "100",
                "num_branches": 2,
                "num_partial_branches": 0,
                "covered_branches": 2,
                "missing_branches": 0,
                "percent_branches_covered": 100.0,
                "percent_branches_covered_display": "100"
              },
              "missing_lines": [],
              "excluded_lines": [],
              "start_line": 2,
              "executed_branches": [
                [
                  35,
                  36
                ],
                [
                  35,
                  37
                ]
              ],
              "missing_branches": []
            },
            "intersection.is_prime": {
              "executed_lines": [
                23,
                24,
                25,
                26,
                27,
                28,
                29
              ],
              "summary": {
                "covered_lines": 7,
                "num_statements": 8,
                "percent_covered": 81.25,
                "percent_covered_display": "81",
                "missing_lines": 1,
                "excluded_lines": 0,
                "percent_statements_covered": 87.5,
                "percent_statements_covered_display": "88",
                "num_branches": 8,
                "num_partial_branches": 2,
                "covered_branches": 6,
                "missing_branches": 2,
                "percent_branches_covered": 75.0,
                "percent_branches_covered_display": "75"
              },
              "missing_lines": [
                30
              ],
              "excluded_lines": [],
              "start_line": 22,
              "executed_branches": [
                [
                  23,
                  24
                ],
                [
                  23,
                  25
                ],
                [
                  25,
                  26
                ],
                [
                  25,
                  27
                ],
                [
                  27,
                  28
                ],
                [
                  28,
                  29
                ]
              ],
              "missing_branches": [
                [
                  27,
                  30
                ],
                [
                  28,
                  27
                ]
              ]
            },
            "": {
              "executed_lines": [
                2
              ],
              "summary": {
                "covered_lines": 1,
                "num_statements": 1,
                "percent_covered": 100.0,
                "percent_covered_display": "100",
                "missing_lines": 0,
                "excluded_lines": 0,
                "percent_statements_covered": 100.0,
                "percent_statements_covered_display": "100",
                "num_branches": 0,
                "num_partial_branches": 0,
                "covered_branches": 0,
                "missing_branches": 0,
                "percent_branches_covered": 100.0,
                "percent_branches_covered_display": "100"
              },
              "missing_lines": [],
              "excluded_lines": [],
              "start_line": 1,
              "executed_branches": [],
              "missing_branches": []
            }
          },
          "classes": {
            "": {
              "executed_lines": [
                2,
                22,
                23,
                24,
                25,
                26,
                27,
                28,
                29,
                32,
                33,
                34,
                35,
                36,
                37
              ],
              "summary": {
                "covered_lines": 15,
                "num_statements": 16,
                "percent_covered": 88.46153846153847,
                "percent_covered_display": "88",
                "missing_lines": 1,
                "excluded_lines": 0,
                "percent_statements_covered": 93.75,
                "percent_statements_covered_display": "94",
                "num_branches": 10,
                "num_partial_branches": 2,
                "covered_branches": 8,
                "missing_branches": 2,
                "percent_branches_covered": 80.0,
                "percent_branches_covered_display": "80"
              },
              "missing_lines": [
                30
              ],
              "excluded_lines": [],
              "start_line": 1,
              "executed_branches": [
                [
                  23,
                  24
                ],
                [
                  23,
                  25
                ],
                [
                  25,
                  26
                ],
                [
                  25,
                  27
                ],
                [
                  27,
                  28
                ],
                [
                  28,
                  29
                ],
                [
                  35,
                  36
                ],
                [
                  35,
                  37
                ]
              ],
              "missing_branches": [
                [
                  27,
                  30
                ],
                [
                  28,
                  27
                ]
              ]
            }
          }
        }
      },
      "totals": {
        "covered_lines": 15,
        "num_statements": 16,
        "percent_covered": 88.46153846153847,
        "percent_covered_display": "88",
        "missing_lines": 1,
        "excluded_lines": 0,
        "percent_statements_covered": 93.75,
        "percent_statements_covered_display": "94",
        "num_branches": 10,
        "num_partial_branches": 2,
        "covered_branches": 8,
        "missing_branches": 2,
        "percent_branches_covered": 80.0,
        "percent_branches_covered_display": "80"
      }
    },
    "collected": 5,
    "passed": 5,
    "failed": 0,
    "errors": 0,
    "skipped": 0,
    "generated_skipped": 0,
    "generated_passed": 4,
    "generated_failed": 0,
    "generated_passed_tests": [
      "test_intersection_is_prime_edge_cases",
      "test_intersection_no_overlap_returns_no",
      "test_intersection_nonprime_length_no",
      "test_intersection_prime_length_yes"
    ],
    "generated_failed_tests": [],
    "failure_details": "",
    "test_failures": [],
    "test_cases": [
      {
        "name": "test_intersection_prime_length_yes",
        "classname": "tests.smarttest_generated.test_smarttest_ai_9830e4ae1a",
        "file": "",
        "status": "passed",
        "phase": "call",
        "failure_category": null,
        "duration_seconds": 0.003,
        "generated": true,
        "test_type": "unit",
        "message": ""
      },
      {
        "name": "test_intersection_nonprime_length_no",
        "classname": "tests.smarttest_generated.test_smarttest_ai_9830e4ae1a",
        "file": "",
        "status": "passed",
        "phase": "call",
        "failure_category": null,
        "duration_seconds": 0.002,
        "generated": true,
        "test_type": "unit",
        "message": ""
      },
      {
        "name": "test_intersection_no_overlap_returns_no",
        "classname": "tests.smarttest_generated.test_smarttest_ai_9830e4ae1a",
        "file": "",
        "status": "passed",
        "phase": "call",
        "failure_category": null,
        "duration_seconds": 0.002,
        "generated": true,
        "test_type": "unit",
        "message": ""
      },
      {
        "name": "test_intersection_is_prime_edge_cases",
        "classname": "tests.smarttest_generated.test_smarttest_ai_9830e4ae1a",
        "file": "",
        "status": "passed",
        "phase": "call",
        "failure_category": null,
        "duration_seconds": 0.002,
        "generated": true,
        "test_type": "unit",
        "message": ""
      },
      {
        "name": "test_humaneval_initial",
        "classname": "tests.test_reference",
        "file": "",
        "status": "passed",
        "phase": "call",
        "failure_category": null,
        "duration_seconds": 0.002,
        "generated": false,
        "test_type": "unclassified",
        "message": ""
      }
    ],
    "generated_test_types": {
      "test_intersection_prime_length_yes": "unit",
      "test_intersection_nonprime_length_no": "unit",
      "test_intersection_no_overlap_returns_no": "unit",
      "test_intersection_is_prime_edge_cases": "unit"
    },
    "generated_test_file_name": "test_smarttest_ai_9830e4ae1a.py",
    "generated_test_files": [
      "test_smarttest_ai_9830e4ae1a.py"
    ],
    "duplicate_generated_tests_skipped": [],
    "duplicate_check_scope": "project_and_preexisting_generated",
    "existing_project_test_files": [
      "tests/test_reference.py"
    ],
    "preexisting_generated_test_files": [],
    "empty_generated_test_files": [],
    "pytest_config_source": "pytest.ini",
    "pytest_config_container_path": "/tmp/test-results/pytest-config/pytest.ini",
    "docker_staging": "short_temporary_copy",
    "docker_staging_root": "E:\\Temp\\smarttest-docker",
    "project_test_files_detected": 1,
    "missing_dependencies": [],
    "duration_seconds": 14.684,
    "container_policy": {
      "network": "none",
      "root_filesystem": "read-only",
      "capabilities": "all dropped except SETUID/SETGID for tester privilege drop",
      "no_new_privileges": true,
      "memory": "1g",
      "cpus": 1,
      "pids": 64,
      "user": "tester (root supervisor, capabilities dropped)",
      "project_mount": "read-only except isolated tmpfs at /app/instance and /app/src/instance",
      "results_mount": "256 MiB noexec tmpfs exported with docker cp"
    },
    "full_suite_repair": false,
    "repairable_generated_collection": false,
    "unimplemented_functions": [],
    "unrepairable_generated_tests": [],
    "execution_logs": "C:\\Users\\m\\Desktop\\Master IA ben msik\\S3\\IA Agentique\\projet\\experiments\\benchmark-pipeline\\20261210T161313Z_desktop_4b693dbb\\humaneval\\HumanEval_127\\multiagent\\graph\\iteration-0\\logs\\pytest-docker.txt"
  },
  "iterations": 2,
  "iteration_history": [
    {
      "iteration": 1,
      "repair_attempt": 0,
      "candidate_evaluated": true,
      "generation_mode": "INITIAL_GENERATION",
      "test_count": 4,
      "execution_status": "completed_with_failures",
      "collected_tests": 5,
      "passed": 4,
      "failed": 1,
      "generated_passed": 3,
      "generated_failed": 1,
      "coverage_after": 93.75,
      "branch_coverage_after": 80.0,
      "critic_score": 52.0,
      "semantic_score": 61.0,
      "semantic_independence_validation": {
        "reported": 22.0,
        "deterministic": 25,
        "adjusted_semantic_score": 61.0,
        "method": "AST cross-test dependency/global-state scan and pytest fixture-scope inspection"
      },
      "repair_targets": [
        "test_intersection_is_prime_edge_cases"
      ],
      "feedback_for_generator": [
        "Test execution reported 1 failures/errors (1 generated, 0 existing or setup); inspect the classified evidence below.",
        "pytest failure [call / test_or_project_behavior]: tests.smarttest_generated.test_smarttest_ai_1acb12c2b9::test_intersection_is_prime_edge_cases\nAssertionError: assert 'NO' == 'YES'\n  \n  - YES\n  + NO\n@pytest.mark.smarttest_unit\n    def test_intersection_is_prime_edge_cases():\n        # Length 1 is not prime, length 2 is prime, length 0 handled above\n>       assert intersection((0, 2), (1, 2)) == \"YES\"   # length 1? actually r-l =1 -> not prime -> NO\n        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\nE       AssertionError: assert 'NO' == 'YES'\nE         \nE         - YES\nE         + NO\n\ntests/smarttest_generated/test_smarttest_ai_1acb12c2b9.py:28: AssertionError",
        "Failure diagnosis for test_intersection_is_prime_edge_cases: category=assertion_or_behavior_mismatch; error=AssertionError; recommendation=Compare the asserted expected value with the source contract and observed value; correct the test oracle only when contradicted by evidence.\nAssertionError: assert 'NO' == 'YES'\n  \n  - YES\n  + NO\n@pytest.mark.smarttest_unit\n    def test_intersection_is_prime_edge_cases():\n        # Length 1 is not prime, length 2 is prime, length 0 handled above\n>       assert intersection((0, 2), (1, 2)) == \"YES\"   # length 1? actually r-l =1 -> not prime -> NO\n        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\nE       AssertionError: assert 'NO' == 'YES'\nE         \nE         - YES\nE         + NO\n\ntests/smarttest_generated/test_smarttest_ai_1acb12c2b9.py:28: AssertionError",
        "Concise pytest failure summary:\n- test_intersection_is_prime_edge_cases: AssertionError: assert 'NO' == 'YES'; assert intersection((0, 2), (1, 2)) == \"YES\"   # length 1? actually r-l =1 -> not prime -> NO",
        "These generated tests failed and must be replaced or corrected. Do not copy them unchanged. Use the observed exception as evidence of actual behavior; avoid repeating a side effect unless the test explicitly expects that exception.\nFailing test test_intersection_is_prime_edge_cases:\ndef test_intersection_is_prime_edge_cases():\n    # Length 1 is not prime, length 2 is prime, length 0 handled above\n    assert intersection((0, 2), (1, 2)) == \"YES\"   # length 1? actually r-l =1 -> not prime -> NO\n    # Correcting: use length 2 case\n    assert intersection((0, 3), (1, 3)) == \"YES\"   # length 2 -> prime\n    # length 1 case\n    assert intersection((0, 2), (1, 2)) == \"NO\"",
        "Replace only these failed generated tests: test_intersection_is_prime_edge_cases",
        "Keep these passing generated tests unchanged: test_intersection_no_overlap_returns_no, test_intersection_nonprime_length_no, test_intersection_prime_length_yes",
        "Ignored free-form Analyst follow-up because no validated high-severity contract issue supported it.",
        "Combined quality score 52.0 is below the required 70.0.",
        "Semantic Critic score 61.0 is below the minimum 70.0; a high execution/heuristic score cannot override this quality gate."
      ],
      "next_iteration_strategy": "Repair the failed generated tests identified by pytest evidence.",
      "accepted": false,
      "candidate_fingerprint": "3fea419ddb09d73a7fc4188b47e5b2dc867e9e646ebdb0cb178d56d1398d4cf0",
      "test_file": null
    },
    {
      "iteration": 1,
      "repair_attempt": 1,
      "candidate_evaluated": true,
      "generation_mode": "FAILURE_REPAIR",
      "test_count": 4,
      "execution_status": "passed",
      "collected_tests": 5,
      "passed": 5,
      "failed": 0,
      "generated_passed": 4,
      "generated_failed": 0,
      "coverage_after": 93.75,
      "branch_coverage_after": 80.0,
      "critic_score": 85.0,
      "semantic_score": 40.0,
      "semantic_independence_validation": {
        "reported": 20.0,
        "deterministic": 25,
        "adjusted_semantic_score": 40.0,
        "method": "AST cross-test dependency/global-state scan and pytest fixture-scope inspection"
      },
      "repair_targets": [],
      "feedback_for_generator": [
        "Ignored free-form Analyst follow-up because no validated high-severity contract issue supported it.",
        "Semantic Critic score 40.0 is below the minimum 70.0; a high execution/heuristic score cannot override this quality gate.",
        "Critic score conflicts with verified tests: one or more critical/major claims about passing tests were refuted, or the below-threshold score has no grounded issue explaining it. The candidate is not accepted or rejected automatically; human review is required."
      ],
      "next_iteration_strategy": "No targeted repair is supported by the current evidence.",
      "accepted": false,
      "candidate_fingerprint": "8eb2c390e497b3a456d0e2bdf6ff8e678ecb0d5c77fc25ca3eb9e4de13a3f950",
      "test_file": null
    }
  ],
  "agent_traces_file": "C:\\Users\\m\\Desktop\\Master IA ben msik\\S3\\IA Agentique\\projet\\experiments\\benchmark-pipeline\\20261210T161313Z_desktop_4b693dbb\\humaneval\\HumanEval_127\\multiagent\\graph\\agent_traces.jsonl",
  "prompts_directory": "C:\\Users\\m\\Desktop\\Master IA ben msik\\S3\\IA Agentique\\projet\\experiments\\benchmark-pipeline\\20261210T161313Z_desktop_4b693dbb\\humaneval\\HumanEval_127\\multiagent\\graph\\prompts",
  "analysis_plan": {
    "project_summary": "project: static AST and pytest/coverage evidence; no behavioral guarantee beyond supplied source.",
    "modules_analysis": [
      {
        "path": "solution.py",
        "imports": [],
        "classes": [],
        "public_functions": [
          {
            "name": "intersection",
            "line": 2,
            "args": [
              "interval1",
              "interval2"
            ],
            "docstring": "You are given two intervals,\nwhere each interval is a pair of integers. For example, interval = (start, end) = (1, 2).\nThe given intervals are closed which means that the interval (start, end)\nincludes both start and end.\nFor each given interval, it is assumed that its start is less or equal its end"
          },
          {
            "name": "is_prime",
            "line": 22,
            "args": [
              "num"
            ],
            "docstring": ""
          }
        ]
      }
    ],
    "functions_analysis": [
      {
        "module": "solution.py",
        "name": "intersection",
        "line": 2,
        "args": [
          "interval1",
          "interval2"
        ],
        "docstring": "You are given two intervals,\nwhere each interval is a pair of integers. For example, interval = (start, end) = (1, 2).\nThe given intervals are closed which means that the interval (start, end)\nincludes both start and end.\nFor each given interval, it is assumed that its start is less or equal its end"
      },
      {
        "module": "solution.py",
        "name": "is_prime",
        "line": 22,
        "args": [
          "num"
        ],
        "docstring": ""
      }
    ],
    "existing_test_analysis": "1 existing test file(s); baseline collected 1 test(s).",
    "uncovered_lines": [
      {
        "file": "solution.py",
        "lines": [
          27,
          28,
          29,
          30
        ]
      }
    ],
    "uncovered_branches": [
      {
        "file": "solution.py",
        "branches": [
          [
            25,
            27
          ],
          [
            27,
            28
          ],
          [
            27,
            30
          ],
          [
            28,
            27
          ],
          [
            28,
            29
          ]
        ]
      }
    ],
    "edge_cases": [
      "Boundary and invalid inputs only when guarded or described by source."
    ],
    "exception_scenarios": [
      "Check exceptions only where the source raises or documents them."
    ],
    "testing_priorities": [
      "solution.py::intersection: Couvrir via la fonction publique `solution.py::intersection` la branche true du helper imbriqué `is_prime` de la condition `num % i == 0`."
    ],
    "test_plan": [
      {
        "scenario_id": "branch-1",
        "description": "Couvrir via la fonction publique `solution.py::intersection` la branche true du helper imbriqué `is_prime` de la condition `num % i == 0`.",
        "target": "solution.py::intersection",
        "inputs": "À dériver dans l'API publique depuis le code source; échantillon de paramètres internes: {}",
        "expected_behavior": "Reach the nested helper condition `num % i == 0` (true) through the public callable `solution.py::intersection`. Its local sample {} is not an argument to that callable; derive public inputs from the visible source and assert the outer contract, not the helper's local return alone.",
        "priority": "high",
        "evidence": "num % i == 0",
        "category": "branch",
        "test_type": "unit",
        "component": "solution.py::intersection",
        "dependencies": [],
        "mocking_strategy": "Aucun mock; le helper est imbriqué et doit être atteint via la fonction publique ciblée.",
        "coverage_evidence": {
          "file": "solution.py",
          "line": 28,
          "uncovered_lines": [
            29
          ]
        },
        "oracle_confidence": "uncertain"
      }
    ],
    "recommended_test_cases": [
      {
        "scenario_id": "branch-1",
        "description": "Couvrir via la fonction publique `solution.py::intersection` la branche true du helper imbriqué `is_prime` de la condition `num % i == 0`.",
        "target": "solution.py::intersection",
        "inputs": "À dériver dans l'API publique depuis le code source; échantillon de paramètres internes: {}",
        "expected_behavior": "Reach the nested helper condition `num % i == 0` (true) through the public callable `solution.py::intersection`. Its local sample {} is not an argument to that callable; derive public inputs from the visible source and assert the outer contract, not the helper's local return alone.",
        "priority": "high",
        "evidence": "num % i == 0",
        "category": "branch",
        "test_type": "unit",
        "component": "solution.py::intersection",
        "dependencies": [],
        "mocking_strategy": "Aucun mock; le helper est imbriqué et doit être atteint via la fonction publique ciblée.",
        "coverage_evidence": {
          "file": "solution.py",
          "line": 28,
          "uncovered_lines": [
            29
          ]
        },
        "oracle_confidence": "uncertain"
      }
    ],
    "dependencies_and_constraints": [
      "baseline_collected=1",
      "coverage_available=True"
    ],
    "validation_warnings": [],
    "unimplemented_functions": []
  },
  "agent_roles": {
    "analyst": "Build and refresh a source-backed prioritized scenario plan.",
    "generator": "Create, repair, and extend only generated pytest files.",
    "validation": "Run pytest and coverage in isolated Docker; classify failures and retain logs/JUnit.",
    "critic": "Review execution plus assertion relevance; route grounded feedback to generator and analyst."
  },
  "agent_tools": {
    "analyst": [
      "Python AST/source reader",
      "pytest/JUnit baseline reader",
      "line and branch coverage reader",
      "structured LLM planner with deterministic fallback"
    ],
    "generator": [
      "LLM test generator",
      "project module/export index",
      "pytest fixture and existing-test context",
      "AST/symtable syntax, import, duplicate and name validation"
    ],
    "validation": [
      "dependency manifest/import scanner",
      "isolated Docker runner",
      "pytest collection/JUnit parser",
      "coverage.py",
      "timeout and runner diagnostics"
    ],
    "critic": [
      "deterministic execution and baseline-signature classifier",
      "AST assertion analysis",
      "structured LLM review with schema repair",
      "persistent problem ledger and targeted routing"
    ]
  },
  "unresolved_issues": [],
  "problem_ledger": [
    {
      "id": "a2a040b9ac01818a",
      "category": "ASSERTION_ERROR",
      "priority": "high",
      "owner": "generator",
      "file": "tests.smarttest_generated.test_smarttest_ai_1acb12c2b9",
      "test": "test_intersection_is_prime_edge_cases",
      "diagnosis": "AssertionError: assert 'NO' == 'YES'",
      "context": "AssertionError: assert 'NO' == 'YES'\n  \n  - YES\n  + NO\n@pytest.mark.smarttest_unit\n    def test_intersection_is_prime_edge_cases():\n        # Length 1 is not prime, length 2 is prime, length 0 handled above\n>       assert intersection((0, 2), (1, 2)) == \"YES\"   # length 1? actually r-l =1 -> not prime -> NO\n        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\nE       AssertionError: assert 'NO' == 'YES'\nE         \nE         - YES\nE         + NO\n\ntests/smarttest_generated/test_smarttest_ai_1acb12c2b9.py:28: AssertionError",
      "tools": [
        "pytest/JUnit evidence",
        "source and test inspection"
      ],
      "expected_action": "Repair only this generated test using the exact traceback and project test conventions, then rerun it.",
      "action_result": "repair verified by pytest",
      "status": "VERIFIED",
      "attempts": 1,
      "first_iteration": 0,
      "last_iteration": 0,
      "verification": "the previously failing generated test passed in the current execution",
      "source": "execution"
    }
  ],
  "problem_summary": {
    "total": 1,
    "verified": 1,
    "open": 0,
    "blocked_or_unresolved": 0
  },
  "mutation_results": {
    "status": "completed",
    "mutants_generated": 3,
    "mutants_executed": 3,
    "killed": 3,
    "survived": 0,
    "timeouts": 0,
    "mutation_score": 100.0,
    "mutants": [
      {
        "id": "M001",
        "file": "solution.py",
        "mutation": [
          "Eq",
          23,
          "compare:0"
        ],
        "status": "killed",
        "failed_tests": [
          "test_intersection_is_prime_edge_cases",
          "test_intersection_prime_length_yes"
        ],
        "baseline_status": "killed",
        "incremental_status": "baseline_already_killed",
        "failure_details": "================ FAILURES ================\n______________________ test_intersection_prime_length_yes ______________________\n\n    @pytest.mark.smarttest_unit\n    def test_intersection_prime_length_yes():\n>       assert intersection((0, 5), (3, 5)) == 'YES'\nE       AssertionError: assert 'NO' == 'YES'\nE         \nE         - YES\nE         + NO\n\ntests/smarttest_generated/test_smarttest_ai_56f01690e5.py:6: AssertionError\n____________________ test_intersection_is_prime_edge_cases _____________________\n\n    @pytest.mark.smarttest_unit\n    def test_intersection_is_prime_edge_cases():\n        \"\"\"\n        Verify behavior for edge‑case intersection lengths:\n        - Length 0 (no overlap) should return \"NO\".\n        - Length 1 (not prime) should return \"NO\".\n        - Length 2 (prime) should return \"YES\".\n        \"\"\"\n        assert intersection((0, 1), (2, 3)) == 'NO'\n>       assert intersection((0, 2), (1, 2)) == 'NO'\nE       AssertionError: assert 'YES' == 'NO'\nE         \nE         - NO\nE         + YES\n\ntests/smarttest_generated/test_smarttest_ai_56f01690e5.py:26: AssertionError\n____________________________ test_humaneval_initial ____________________________\n\n    def test_humaneval_initial(",
        "execution_status": "completed_with_failures",
        "collected": 5
      },
      {
        "id": "M002",
        "file": "solution.py",
        "mutation": [
          "Constant",
          24,
          "literal"
        ],
        "status": "killed",
        "failed_tests": [
          "test_intersection_is_prime_edge_cases"
        ],
        "baseline_status": "killed",
        "incremental_status": "baseline_already_killed",
        "failure_details": "================ FAILURES ================\n____________________ test_intersection_is_prime_edge_cases _____________________\n\n    @pytest.mark.smarttest_unit\n    def test_intersection_is_prime_edge_cases():\n        \"\"\"\n        Verify behavior for edge‑case intersection lengths:\n        - Length 0 (no overlap) should return \"NO\".\n        - Length 1 (not prime) should return \"NO\".\n        - Length 2 (prime) should return \"YES\".\n        \"\"\"\n        assert intersection((0, 1), (2, 3)) == 'NO'\n>       assert intersection((0, 2), (1, 2)) == 'NO'\nE       AssertionError: assert 'YES' == 'NO'\nE         \nE         - NO\nE         + YES\n\ntests/smarttest_generated/test_smarttest_ai_3f185a9179.py:26: AssertionError\n____________________________ test_humaneval_initial ____________________________\n\n    def test_humaneval_initial():\n>       check_initial(intersection)\n\ntests/test_reference.py:10: \n_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ \n\ncandidate = <function intersection at 0x7c140ac9e160>\n\n    def check_initial(candidate):\n>       assert candidate((-1, 1), (0, 4)) == \"NO\"\nE       AssertionError: assert 'YES' == 'NO'\nE         \nE         - NO\nE         + YES\n",
        "execution_status": "completed_with_failures",
        "collected": 5
      },
      {
        "id": "M003",
        "file": "solution.py",
        "mutation": [
          "Mod",
          28,
          "operator"
        ],
        "status": "killed",
        "failed_tests": [
          "test_intersection_nonprime_length_no"
        ],
        "baseline_status": "survived",
        "incremental_status": "killed",
        "failure_details": "================ FAILURES ================\n_____________________ test_intersection_nonprime_length_no _____________________\n\n    @pytest.mark.smarttest_unit\n    def test_intersection_nonprime_length_no():\n>       assert intersection((1, 7), (3, 7)) == 'NO'\nE       AssertionError: assert 'YES' == 'NO'\nE         \nE         - NO\nE         + YES\n\ntests/smarttest_generated/test_smarttest_ai_bfbeff6045.py:10: AssertionError\n--------------- generated xml file: /tmp/test-results/pytest.xml ---------------",
        "execution_status": "completed_with_failures",
        "collected": 5
      }
    ],
    "baseline_comparison": "same mutated source, reference suite alone vs reference plus generated suite",
    "incremental_mutants_executed": 1,
    "incremental_killed": 1,
    "incremental_survived": 0,
    "baseline_already_killed": 2,
    "incremental_mutation_score": 100.0,
    "duration_seconds": 94.809
  },
  "final_test_suite_code": "import pytest\nfrom solution import intersection\n\n@pytest.mark.smarttest_unit\ndef test_intersection_prime_length_yes():\n    assert intersection((0, 5), (3, 5)) == 'YES'\n\n@pytest.mark.smarttest_unit\ndef test_intersection_nonprime_length_no():\n    assert intersection((1, 7), (3, 7)) == 'NO'\n\n@pytest.mark.smarttest_unit\ndef test_intersection_no_overlap_returns_no():\n    assert intersection((1, 2), (3, 4)) == 'NO'\n    assert intersection((5, 5), (5, 5)) == 'NO'\n\n@pytest.mark.smarttest_unit\ndef test_intersection_is_prime_edge_cases():\n    \"\"\"\n    Verify behavior for edge‑case intersection lengths:\n    - Length 0 (no overlap) should return \"NO\".\n    - Length 1 (not prime) should return \"NO\".\n    - Length 2 (prime) should return \"YES\".\n    \"\"\"\n    assert intersection((0, 1), (2, 3)) == 'NO'\n    assert intersection((0, 2), (1, 2)) == 'NO'\n    assert intersection((0, 3), (1, 3)) == 'YES'",
  "baseline_status": "completed",
  "llm_calls": 4,
  "max_llm_calls": 6,
  "workflow_timeout_seconds": null,
  "stop_reason": "semantic_uncertainty_review_required",
  "stopped_early_no_progress": false,
  "last_iteration_critic": {
    "score": 85.0,
    "heuristic_score": 100.0,
    "semantic_score": 40.0,
    "accepted": false,
    "test_functions": 4,
    "assertions": 7,
    "generated_tests_passed": 4,
    "generated_tests_failed": 0,
    "feedback": [
      "Ignored free-form Analyst follow-up because no validated high-severity contract issue supported it.",
      "Semantic Critic score 40.0 is below the minimum 70.0; a high execution/heuristic score cannot override this quality gate.",
      "Critic score conflicts with verified tests: one or more critical/major claims about passing tests were refuted, or the below-threshold score has no grounded issue explaining it. The candidate is not accepted or rejected automatically; human review is required."
    ],
    "issues": [],
    "assessment_status": "uncertain",
    "raw_heuristic_score": 100.0,
    "semantic_minimum_score": 70.0,
    "critic_reported_score": null,
    "semantic_score_consistent": true,
    "semantic_score_rationale_consistent": true,
    "semantic_score_rationale_conflicts": [],
    "semantic_dimensions": {
      "contract": 4.0,
      "assertions": 6.0,
      "edge_cases": 5.0,
      "independence": 25
    },
    "semantic_dimension_justifications": {
      "contract": "Generated tests miss the closed‑interval length definition, leaving contract partially unchecked.",
      "assertions": "Tests assert correct outputs for several scenarios but omit the off‑by‑one case.",
      "edge_cases": "Edge‑case test covers negative bounds but not the minimal overlapping interval where start equals end.",
      "independence": "Python AST checks found no cross-test calls, mutable module globals, or non-function-scoped shared fixtures."
    },
    "semantic_independence_validation": {
      "reported": 20.0,
      "deterministic": 25,
      "adjusted_semantic_score": 40.0,
      "method": "AST cross-test dependency/global-state scan and pytest fixture-scope inspection"
    },
    "semantic_unsupported_issues": [
      {
        "test_name": "source",
        "severity": "major",
        "category": "source_defect",
        "evidence": "length = r - l",
        "reason": "Off‑by‑one error for closed intervals, length should be r - l + 1.",
        "suggestion": "Change to length = r - l + 1 and adjust the length > 0 check accordingly."
      }
    ],
    "semantic_refuted_issues": [],
    "regression_confirmed_critic_conflicts": [],
    "semantic_uncertain_issues": [],
    "critic_evidence_conflict": {
      "requires_human_review": true,
      "unresolved_claims": [
        {
          "test_name": "semantic score",
          "severity": "major",
          "category": "contract_uncertainty",
          "evidence": "Passing generated tests have no grounded Critic issue explaining the below-threshold semantic score.",
          "reason": "The score is not auditable from a concrete finding.",
          "suggestion": "Request a grounded human review or a new evidence-backed assessment."
        }
      ],
      "score_rationale_conflicts": []
    },
    "critic_schema_error": null,
    "critic_retry_error": null,
    "assertion_count": 7,
    "weak_assertion_count": 0,
    "strong_assertion_count": 7,
    "assertion_strength_score": 100,
    "generated_passed_tests": [
      "test_intersection_is_prime_edge_cases",
      "test_intersection_no_overlap_returns_no",
      "test_intersection_nonprime_length_no",
      "test_intersection_prime_length_yes"
    ],
    "generated_failed_tests": [],
    "execution_pass_rate": 100.0,
    "generated_execution_pass_rate": 100.0,
    "line_coverage": 93.75,
    "combined_coverage": 88.46153846153847,
    "branch_coverage": 80.0,
    "mutation_status": "completed",
    "mutation_score": 100.0,
    "mutation_killed": 3,
    "mutation_survived": 0,
    "coverage_status": "improved",
    "coverage_goal_met": true,
    "coverage_improved": true,
    "coverage_comparison_interpretable": true,
    "regression_target_met": false,
    "feedback_for_generator": [],
    "feedback_for_analyst": [],
    "next_iteration_strategy": "No targeted repair is supported by the current evidence.",
    "method": "LLM review of test code and execution evidence plus deterministic pytest/AST findings",
    "duration_seconds": 4.497,
    "stagnated": false
  },
  "model": "openai/gpt-oss-120b",
  "configuration": {
    "llm_provider": "openai-compatible",
    "llm_base_url": "https://api.groq.com/openai/v1",
    "llm_api_key_env": "OPENAI_API_KEY",
    "llm_api_key_ref": null,
    "llm_temperature": 0.0,
    "llm_top_p": null,
    "llm_model": "openai/gpt-oss-120b",
    "max_iterations": 2,
    "timeout_seconds": 180,
    "llm_timeout_seconds": null,
    "max_llm_calls": 6,
    "workflow_timeout_seconds": null,
    "min_quality_score": 70.0,
    "docker_image": "smarttest-runner:latest",
    "agent_profiles": {
      "analyst": {
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0,
        "timeout_seconds": 180,
        "max_output_tokens": 2048,
        "reasoning_effort": "low"
      },
      "analyst_repair": {
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0,
        "timeout_seconds": 180,
        "max_output_tokens": 250
      },
      "generator": {
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0,
        "timeout_seconds": 300,
        "max_output_tokens": 2048,
        "reasoning_effort": "low"
      },
      "generator_repair": {
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0,
        "timeout_seconds": 240,
        "max_output_tokens": 2048,
        "reasoning_effort": "low"
      },
      "critic": {
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0,
        "timeout_seconds": 240,
        "max_output_tokens": 2048,
        "reasoning_effort": "medium"
      },
      "critic_json_repair": {
        "provider": "openai-compatible",
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0,
        "timeout_seconds": 180,
        "max_output_tokens": 250
      }
    },
    "effective_agent_profiles": {
      "analyst": {
        "provider": "openai-compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0.0,
        "top_p": null,
        "model": "openai/gpt-oss-120b",
        "timeout_seconds": 180,
        "num_ctx": 4096,
        "num_thread": 4,
        "keep_alive": "30m",
        "reasoning_effort": "low",
        "max_output_tokens": 2048,
        "max_prompt_chars": 12000,
        "source_chars": 2200,
        "task_chars": 1200,
        "tests_chars": 3000,
        "execution_chars": 2500,
        "intelligence_chars": 1000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": null
      },
      "analyst_repair": {
        "provider": "openai-compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0.0,
        "top_p": null,
        "model": "openai/gpt-oss-120b",
        "timeout_seconds": 180,
        "num_ctx": 4096,
        "num_thread": 4,
        "keep_alive": "30m",
        "reasoning_effort": null,
        "max_output_tokens": 250,
        "max_prompt_chars": 12000,
        "source_chars": 2200,
        "task_chars": 1200,
        "tests_chars": 3000,
        "execution_chars": 2500,
        "intelligence_chars": 1000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": null
      },
      "generator": {
        "provider": "openai-compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0.0,
        "top_p": null,
        "model": "openai/gpt-oss-120b",
        "timeout_seconds": 300,
        "num_ctx": 4096,
        "num_thread": 4,
        "keep_alive": "30m",
        "reasoning_effort": "low",
        "max_output_tokens": 2048,
        "max_prompt_chars": 12000,
        "source_chars": 2200,
        "task_chars": 1200,
        "tests_chars": 3000,
        "execution_chars": 2500,
        "intelligence_chars": 1000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": null
      },
      "generator_repair": {
        "provider": "openai-compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0.0,
        "top_p": null,
        "model": "openai/gpt-oss-120b",
        "timeout_seconds": 240,
        "num_ctx": 4096,
        "num_thread": 4,
        "keep_alive": "30m",
        "reasoning_effort": "low",
        "max_output_tokens": 2048,
        "max_prompt_chars": 12000,
        "source_chars": 2200,
        "task_chars": 1200,
        "tests_chars": 3000,
        "execution_chars": 2500,
        "intelligence_chars": 1000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": null
      },
      "critic": {
        "provider": "openai-compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0.0,
        "top_p": null,
        "model": "openai/gpt-oss-120b",
        "timeout_seconds": 240,
        "num_ctx": 4096,
        "num_thread": 4,
        "keep_alive": "30m",
        "reasoning_effort": "medium",
        "max_output_tokens": 2048,
        "max_prompt_chars": 12000,
        "source_chars": 2200,
        "task_chars": 1200,
        "tests_chars": 3000,
        "execution_chars": 2500,
        "intelligence_chars": 1000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": null
      },
      "critic_json_repair": {
        "provider": "openai-compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
        "api_key_ref": "desktop-default",
        "temperature": 0.0,
        "top_p": null,
        "model": "openai/gpt-oss-120b",
        "timeout_seconds": 180,
        "num_ctx": 4096,
        "num_thread": 4,
        "keep_alive": "30m",
        "reasoning_effort": null,
        "max_output_tokens": 250,
        "max_prompt_chars": 12000,
        "source_chars": 2200,
        "task_chars": 1200,
        "tests_chars": 3000,
        "execution_chars": 2500,
        "intelligence_chars": 1000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": null
      }
    }
  },
  "timings": {
    "generation_seconds": 57.49,
    "execution_seconds": 14.684,
    "critic_seconds": 4.497
  },
  "errors": [],
  "limitations": [
    "Only registered generic-workflow adapters are executable; active adapters: python.",
    "Language/framework detection does not imply execution support; unsupported ecosystems are rejected before generation.",
    "LLM critique is evidence-grounded but is not a proof of functional correctness.",
    "Mutation testing is not run in the generic path unless explicitly requested.",
    "Container isolation depends on Docker daemon/kernel security."
  ]
}
```
