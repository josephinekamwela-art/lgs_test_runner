"""Test execution logic."""

import datetime
import inspect
import sys
from pathlib import Path
from typing import Any, TypedDict, Callable, ParamSpec, TypeVar
import time
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import gspread
from functools import wraps

from gspread.worksheet import CellFormat
from jinja2 import Environment, FileSystemLoader

from sheet_runner.repo_manager import PreparedRepo, RepoManager, UnresolvedFunction
from sheet_runner.sheets import GREEN, RED, WHITE, ServiceConfig, normalize_value, parse_input

# Global repo manager instance
repo_manager = RepoManager()


class BadCell(Exception):
    """A test row's cell is invalid; `column` names the tests-worksheet column to colour."""

    def __init__(self, column: str, message: str) -> None:
        super().__init__(message)
        self.column = column


def _check_arguments(func: Any, args: list[Any]) -> None:
    """Raise BadCell("input") if args don't fit func's parameters."""
    try:
        signature = inspect.signature(func)
    except ValueError:
        return  # no introspectable signature (some builtins); let the call decide
    try:
        signature.bind(*args)
    except TypeError as e:
        raise BadCell("input", f"invalid input: {e}") from e


P = ParamSpec("P")
T = TypeVar("T")


def timed(func: Callable[P, T]) -> Callable[P, tuple[T, float]]:
    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> tuple[T, float]:
        start = time.perf_counter()
        result = func(*args, **kwargs)
        duration_ms = (time.perf_counter() - start) * 1000
        return result, duration_ms

    return wrapper


class TestOutcome(TypedDict):
    passed: bool
    message: str
    actual: Any
    status: str
    captured_output: str


def run_test(
    service: ServiceConfig,
    repo: PreparedRepo,
    fixture_name: str | None,
    func_name: str,
    input_str: str,
    expected_str: str,
) -> TestOutcome:
    """Run a single test and return its outcome.
    fixture_name picks one of the service's fixtures to call func_name on; None calls
    func_name on the module. Raises BadCell when the fixture name is unknown, the function
    name doesn't resolve or the input doesn't fit the function's parameters, so the caller
    can colour that cell.
    """
    if fixture_name is not None and fixture_name not in service.fixtures:
        raise BadCell(
            "fixture",
            f"unknown fixture '{fixture_name}', expected one of {list(service.fixtures)}",
        )
    ctx = None
    output = StringIO()
    try:
        try:
            ctx = repo_manager.get_function(service, repo, func_name, fixture_name)
        except UnresolvedFunction as e:
            raise BadCell("function", f"function not found: {e}") from e
        args = parse_input(input_str)
        _check_arguments(ctx.func, args)
        with redirect_stdout(output), redirect_stderr(output):
            result = ctx.func(*args)
        expected = normalize_value(expected_str)
        result_normalized = normalize_value(str(result))

        if result_normalized == expected:
            return {
                "passed": True,
                "message": "PASS",
                "actual": result,
                "status": "PASS",
                "captured_output": output.getvalue(),
            }
        else:
            return {
                "passed": False,
                "message": f"expected {expected}, got {result}",
                "actual": result,
                "status": "FAIL",
                "captured_output": output.getvalue(),
            }
    except BadCell:
        raise
    except Exception as e:
        # A row can expect an error: compare the message the exception was raised with
        # (args[0]), not str(e), which some SDK errors prefix with a badge like "[ERROR 404]".
        error_message = str(e.args[0]) if len(e.args) == 1 else str(e)
        # An empty expected never matches an error, so an unfilled row can't pass on a crash.
        if expected_str.strip() and normalize_value(error_message) == normalize_value(expected_str):
            return {
                "passed": True,
                "message": "PASS",
                "actual": error_message,
                "status": "PASS",
                "captured_output": output.getvalue(),
            }
        return {
            "passed": False,
            "message": f"ERROR: {e}",
            "actual": None,
            "status": "ERROR",
            "captured_output": output.getvalue(),
        }
    finally:
        if ctx:
            ctx.teardown()


@timed
def _run_worksheet_test(
    service: ServiceConfig,
    repo: PreparedRepo,
    fixture_name: str | None,
    func_name: str,
    input_str: str,
    expected_str: str,
) -> tuple[TestOutcome, str | None]:
    try:
        return run_test(service, repo, fixture_name, func_name, input_str, expected_str), None
    except BadCell as e:
        return {
            "passed": False,
            "message": f"ERROR: {e}",
            "actual": None,
            "status": "ERROR",
            "captured_output": "",
        }, e.column


def _background(cells: str, colour: dict[str, float]) -> CellFormat:
    """A batch_format entry setting the background colour of `cells` (A1 notation)."""
    return {"range": cells, "format": {"backgroundColor": colour}}


def process_worksheet(worksheet: gspread.Worksheet, service: ServiceConfig) -> dict[str, Any]:
    """Process all tests in a worksheet against the spreadsheet's service.

    Returns result dict.
    """
    # setup_repo puts the service's repo and venv on sys.path for the run; undo that after.
    original_path = sys.path.copy()
    try:
        return _process_rows(worksheet, service)
    finally:
        sys.path[:] = original_path


def _process_rows(worksheet: gspread.Worksheet, service: ServiceConfig) -> dict[str, Any]:
    records = worksheet.get_all_records()

    if not records:
        return {
            "passed": 0,
            "failed": 0,
            "total": 0,
            "worksheet_name": worksheet.title,
            "details": [],
        }

    headers = list(records[0].keys())
    status_col = headers.index("status") + 1

    # Set up the service once per run (clone/pull, install, import).
    # A setup failure is not a test failure, so it propagates and stops the run.
    repo = repo_manager.setup_repo(service)
    commit_id = repo.get_commit_id()

    passed = 0
    failed = 0
    details = []

    for i, record in enumerate(records):
        row = i + 2
        test_name = record["test_name"]
        fixture = str(record["fixture"]).strip() or None
        function = str(record["function"])
        input_val = str(record["input"])
        expected = str(record["expected"])

        bad_column: str | None = None
        start = time.perf_counter()
        try:
            outcome = run_test(service, repo, fixture, function, input_val, expected)
            success = outcome["passed"]
            message = outcome["message"]
            actual = outcome["actual"]
            status = outcome["status"]
            captured_output = outcome["captured_output"]
        except BadCell as e:
            success, message, actual = False, f"ERROR: {e}", None
            bad_column = e.column
            status = "ERROR"
            captured_output = ""
        duration_ms = (time.perf_counter() - start) * 1000

        # Update sheet. Clear the row's colours from the previous run, colour the
        # status cell, then colour the cell that caused the error, if any.
        worksheet.update_cell(row, status_col, "PASS" if success else "FAIL")
        a1 = gspread.utils.rowcol_to_a1
        formats = [
            _background(f"{a1(row, 1)}:{a1(row, len(headers))}", WHITE),
            _background(a1(row, status_col), GREEN if success else RED),
        ]
        if bad_column is not None:
            formats.append(_background(a1(row, headers.index(bad_column) + 1), RED))
        worksheet.batch_format(formats)

        if success:
            passed += 1
        else:
            failed += 1

        details.append(
            {
                "test_name": test_name,
                "service": service.name,
                "fixture": fixture,
                "function": function,
                "input": input_val,
                "expected": expected,
                "actual": actual,
                "passed": success,
                "status": status,
                "captured_output": captured_output,
                "message": message,
                "duration_ms": duration_ms,
            }
        )

    return {
        "passed": passed,
        "failed": failed,
        "total": len(records),
        "worksheet_name": worksheet.title,
        "commit_id": commit_id,
        "details": details,
    }


def generate_html_report(results: dict) -> str:
    """Generates an HTML report string from the results dictionary."""
    template_dir = Path(__file__).parent / "templates"
    env = Environment(loader=FileSystemLoader(template_dir))
    template = env.get_template("report.html")

    # Return the rendered HTML string
    return template.render(
        results=results, date=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    )


def generate_dashboard_html() -> str:
    """Generates the dashboard HTML string."""
    template_dir = Path(__file__).parent / "templates"
    env = Environment(loader=FileSystemLoader(template_dir))
    template = env.get_template("index.html")

    # For now, pass an empty list until we set up a database
    reports = []
    return template.render(reports=reports)


def test_unexpected_exception_returns_error_status(monkeypatch):
    from types import SimpleNamespace

    def divide():
        return 1 / 0

    context = SimpleNamespace(func=divide, teardown=lambda: None)
    monkeypatch.setattr(executor.repo_manager, "get_function", lambda *_: context)
    monkeypatch.setattr(executor, "parse_input", lambda _: [])

    success, _, actual, status = executor.run_test(SDK, None, None, "divide", "", "5")

    assert success is False
    assert actual is None
    assert status == "ERROR"
