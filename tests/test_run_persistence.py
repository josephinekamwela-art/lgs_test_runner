import sqlite3
from importlib import import_module
from types import SimpleNamespace

from fastapi.testclient import TestClient


def test_run_endpoint_saves_summary_and_result(monkeypatch, tmp_path):
    app_module = import_module("sheet_runner.app")
    db_path = tmp_path / "history.db"
    monkeypatch.setenv("TEST_HISTORY_DB_PATH", str(db_path))

    spreadsheet = SimpleNamespace(get_worksheet=lambda _: object())
    sheets_client = SimpleNamespace(open_by_key=lambda _: spreadsheet)
    monkeypatch.setattr(app_module, "get_sheets_client", lambda: sheets_client)
    service = SimpleNamespace(
        name="Sample SDK",
        repo="sample-repo",
        parent_module="sdk",
        fixtures={},
    )
    monkeypatch.setattr(app_module, "load_service_config", lambda _: service)

    result = {
        "worksheet_name": "Sample",
        "total": 1,
        "passed": 1,
        "failed": 0,
        "commit_id": "test-commit",
        "details": [
            {
                "test_name": "Add numbers",
                "input": "2,2",
                "expected": "4",
                "actual": 4,
                "status": "PASS",
                "duration_ms": 10,
                "captured_output": "hello from stdout\nnote from stderr\n",
            }
        ],
    }
    monkeypatch.setattr(app_module, "process_worksheet", lambda *_: result)
    monkeypatch.setattr(app_module, "generate_html_report", lambda _: "<p>Report</p>")

    with TestClient(app_module.app) as client:
        response = client.post("/run", json={"spreadsheet_id": "sample-sheet"})
    assert response.status_code == 200, response.text

    conn = sqlite3.connect(db_path)
    try:
        summary = conn.execute(
            "SELECT run_id, total_tests, passed_count, commit_id FROM test_run_summaries"
        ).fetchone()
        detail = conn.execute(
            "SELECT run_id, test_name, status, captured_output FROM individual_test_results"
        ).fetchone()
    finally:
        conn.close()

    assert summary == (1, 1, 1, "test-commit")
    assert detail == (1, "Add numbers", "PASS", "hello from stdout\nnote from stderr\n")


def test_init_db_adds_captured_output_to_existing_results(monkeypatch, tmp_path):
    database = import_module("sheet_runner.database")
    db_path = tmp_path / "old_history.db"
    monkeypatch.setenv("TEST_HISTORY_DB_PATH", str(db_path))

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE individual_test_results "
            "(result_id INTEGER PRIMARY KEY, test_name TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO individual_test_results (test_name) VALUES (?)",
            ("Existing result",),
        )
        conn.commit()

        database.init_db()
        database.init_db()

        row = conn.execute(
            "SELECT test_name, captured_output FROM individual_test_results"
        ).fetchone()
        assert row == ("Existing result", "")
    finally:
        conn.close()
