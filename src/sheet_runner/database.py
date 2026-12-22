"""SQLite database handling for test execution history."""

import sqlite3
import os
from pathlib import Path


def get_connection():
    path = os.getenv("TEST_HISTORY_DB_PATH")

    if not path:
        raise RuntimeError("TEST_HISTORY_DB_PATH environment variable is not set")
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS test_run_summaries(
            run_id INTEGER PRIMARY KEY,
            total_tests INTEGER NOT NULL,
            passed_count INTEGER NOT NULL,
            failed_count INTEGER NOT NULL,
            error_count INTEGER NOT NULL,
            executed_time TEXT NOT NULL,
            commit_id TEXT NOT NULL
        );
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS individual_test_results (
            result_id INTEGER PRIMARY KEY,
            test_name TEXT NOT NULL,
            inputs TEXT NOT NULL,
            status TEXT NOT NULL,
            expected_output TEXT NOT NULL,
            actual_output TEXT,
            run_id INTEGER NOT NULL,
            duration_ms REAL NOT NULL,
            error_message TEXT,
            traceback TEXT,
            FOREIGN KEY(run_id) REFERENCES test_run_summaries(run_id)
        );
    """)

    conn.commit()
    conn.close()


def save_run(test_run, timestamp, commit_id):
    conn = get_connection()

    try:
        total_tests = test_run["total"]
        passed_count = test_run["passed"]
        failed_count = sum(1 for detail in test_run["details"] if detail["status"] == "FAIL")
        error_count = sum(1 for detail in test_run["details"] if detail["status"] == "ERROR")

        cursor = conn.execute(
            """
            INSERT INTO test_run_summaries
            (total_tests, passed_count, failed_count,error_count,executed_time, commit_id)
            VALUES (?, ?, ?, ?, ?,?)
            """,
            (total_tests, passed_count, failed_count, error_count, timestamp, commit_id),
        )

        run_id = cursor.lastrowid
        rows = []
        for detail in test_run["details"]:
            test_name = detail["test_name"]
            inputs = detail["input"]
            expected = detail["expected"]
            actual = detail["actual"]
            status = detail["status"]

            if actual is not None:
                actual = str(actual)

            duration_ms = detail["duration_ms"]
            error_message = detail.get("error_message")
            traceback_text = detail.get("traceback")

            rows.append(
                (
                    test_name,
                    inputs,
                    status,
                    expected,
                    actual,
                    run_id,
                    duration_ms,
                    error_message,
                    traceback_text,
                )
            )
        conn.executemany(
            """
            INSERT INTO individual_test_results
            (test_name, inputs, status, expected_output, actual_output,
             run_id, duration_ms, error_message, traceback)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

        conn.commit()
        return run_id

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
