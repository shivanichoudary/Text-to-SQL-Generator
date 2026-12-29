"""Run the deterministic offline evaluation dataset against the application."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

if __package__:
    from scripts._bootstrap import ensure_project_root_on_path
else:
    from _bootstrap import ensure_project_root_on_path

ensure_project_root_on_path()

from text_to_sql.evaluation.dataset import get_evaluation_cases
from text_to_sql.evaluation.framework import run_evaluation


def _print_report(report) -> None:
    print("Text-to-SQL Evaluation Report")
    print(f"Mode: {report.mode} (deterministic mocked provider; no LLM calls)")
    print(
        f"Total cases: {report.total_cases} | Passed: {report.passed_cases} | "
        f"Failed: {report.failed_cases}"
    )

    print("\nCategory results")
    for category, result in report.category_results.items():
        print(
            f"  {category}: {result['passed']}/{result['total']} passed, "
            f"{result['failed']} failed"
        )

    print("\nMetric results")
    for metric, result in report.metric_results.items():
        print(
            f"  {metric}: {result['passed']} passed, {result['failed']} failed, "
            f"{result['not_applicable']} not applicable"
        )

    print("\nCase results")
    for case in report.cases:
        print(f"  {'PASS' if case.passed else 'FAIL'} {case.case_id} [{case.category}]")
        for failure in case.failures:
            print(f"    - {failure}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-output",
        type=Path,
        help="optionally write the same mocked results to a JSON file",
    )
    args = parser.parse_args()

    report = run_evaluation(get_evaluation_cases())
    _print_report(report)
    if args.json_output:
        args.json_output.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"\nJSON report written to: {args.json_output}")
    return 1 if report.failed_cases else 0


if __name__ == "__main__":
    raise SystemExit(main())
