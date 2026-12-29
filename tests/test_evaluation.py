"""Offline tests for the deterministic evaluation framework and its dataset."""

import unittest
from dataclasses import replace

from text_to_sql.evaluation.dataset import EVALUATION_CASES
from text_to_sql.evaluation.framework import run_evaluation


class EvaluationFrameworkTests(unittest.TestCase):
    def test_dataset_has_at_least_30_cases_and_all_required_categories(self) -> None:
        self.assertGreaterEqual(len(EVALUATION_CASES), 30)
        self.assertEqual(
            len({case.case_id for case in EVALUATION_CASES}),
            len(EVALUATION_CASES),
        )
        self.assertTrue(
            {
                "simple_select",
                "where_conditions",
                "multiple_conditions",
                "aggregates",
                "group_order",
                "declared_join",
                "missing_schema",
                "ambiguous",
                "invalid_unsupported",
                "input_guardrail",
                "output_guardrail",
                "valid_cte",
            }.issubset({case.category for case in EVALUATION_CASES})
        )

    def test_full_mocked_dataset_runs_through_application_pipeline(self) -> None:
        report = run_evaluation(EVALUATION_CASES)

        self.assertEqual(report.mode, "mocked_provider")
        self.assertEqual(report.total_cases, len(EVALUATION_CASES))
        self.assertEqual(report.passed_cases, len(EVALUATION_CASES))
        self.assertEqual(report.failed_cases, 0)
        self.assertEqual(report.category_results["declared_join"]["passed"], 4)
        self.assertEqual(report.category_results["ambiguous"]["passed"], 3)
        self.assertEqual(report.metric_results["sql_syntax_validity"]["passed"], 26)
        self.assertEqual(report.metric_results["schema_reference_correctness"]["passed"], 26)
        self.assertEqual(report.metric_results["safe_failure_handling"]["passed"], 47)
        self.assertEqual(report.to_dict()["failed_cases"], 0)

    def test_invalid_sql_and_schema_references_are_reported_as_safe_failures(self) -> None:
        report = run_evaluation(
            tuple(
                case
                for case in EVALUATION_CASES
                if case.case_id
                in {
                    "invalid_01_sql_syntax",
                    "invalid_02_missing_column",
                    "invalid_04_undeclared_join",
                }
            )
        )
        cases = {case.case_id: case for case in report.cases}

        self.assertEqual(report.failed_cases, 0)
        self.assertIn("syntax validation failed", cases["invalid_01_sql_syntax"].application_response["explanation"].lower())
        self.assertIn("email", cases["invalid_02_missing_column"].application_response["explanation"].lower())
        self.assertIn("declared foreign key", cases["invalid_04_undeclared_join"].application_response["explanation"].lower())
        for case in cases.values():
            self.assertEqual(case.application_response["sql_query"], "")
            self.assertEqual(case.application_response["tables_used"], [])
            self.assertEqual(case.application_response["conditions_applied"], [])

    def test_incorrect_table_or_condition_metadata_fails_the_rubric(self) -> None:
        original = next(case for case in EVALUATION_CASES if case.case_id == "where_01_age_gt")
        wrong_response = original.provider_response.model_copy(
            update={"tables_used": ["orders"], "conditions_applied": ["age < 25"]}
        )
        report = run_evaluation((replace(original, provider_response=wrong_response),))

        result = report.cases[0]
        self.assertFalse(result.passed)
        self.assertFalse(result.checks["tables_used_correctness"])
        self.assertFalse(result.checks["conditions_correctness"])

    def test_malformed_schema_case_does_not_call_provider(self) -> None:
        case = next(case for case in EVALUATION_CASES if case.case_id == "invalid_06_malformed_schema")

        report = run_evaluation((case,))

        self.assertTrue(report.cases[0].checks["provider_invocation"])
        self.assertTrue(report.cases[0].passed)

    def test_empty_dataset_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least one case"):
            run_evaluation(())


if __name__ == "__main__":
    unittest.main()
