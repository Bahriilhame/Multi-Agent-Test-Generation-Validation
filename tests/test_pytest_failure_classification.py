from sandbox.generic_runner import _pytest_test_cases


def test_junit_cases_identify_failure_phase_and_likely_cause(tmp_path):
    report = tmp_path / "pytest.xml"
    report.write_text("""<testsuite>
      <testcase classname="suite.test_api" name="test_missing_fixture" file="test_api.py">
        <error message="fixture 'client' not found">fixture 'client' not found</error>
      </testcase>
      <testcase classname="suite.test_api" name="test_missing_dependency" file="test_api.py">
        <error message="ModuleNotFoundError: No module named 'external_pkg'">ModuleNotFoundError: No module named 'external_pkg'</error>
      </testcase>
      <testcase classname="suite.generated" name="test_behavior" file="test_smarttest_generated.py">
        <failure message="assert 2 == 3">AssertionError: assert 2 == 3</failure>
      </testcase>
    </testsuite>""", encoding="utf-8")
    cases = _pytest_test_cases(report, generated_file_name="test_smarttest_generated.py")
    assert [(case["phase"], case["failure_category"]) for case in cases] == [
        ("setup", "fixture_setup"), ("setup_or_call_unresolved", "dependency"), ("call", "test_or_project_behavior")
    ]
    assert [case["generated"] for case in cases] == [False, False, True]
