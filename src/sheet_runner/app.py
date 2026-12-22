"""
FastAPI application for running tests from Google Sheets.

Run with: uv run uvicorn sheet_runner:app --reload --port 8000
"""

import os
from datetime import datetime, timezone
from typing import Any

import gspread
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sheet_runner.database import init_db, save_run

from sheet_runner.executor import (
    generate_dashboard_html,
    generate_html_report,
    process_worksheet,
)
from sheet_runner.sheets import (
    TESTS_WORKSHEET_INDEX,
    extract_spreadsheet_id,
    get_sheets_client,
    load_service_config,
)

load_dotenv()

app = FastAPI(title="Sheet Test Runner")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RunRequest(BaseModel):
    spreadsheet_id: str | None = None


class RunResult(BaseModel):
    passed: int
    failed: int
    total: int
    worksheet_name: str | None = None
    details: list[dict[str, Any]]
    html_report: str | None = None


@app.post("/run", response_model=RunResult)
async def run_tests(request: RunRequest):
    """Run all tests on the tests worksheet against the service on the config worksheet."""
    spreadsheet_id = request.spreadsheet_id or os.getenv("SPREADSHEET_ID")

    if not spreadsheet_id:
        raise HTTPException(400, "No spreadsheet_id provided")

    spreadsheet_id = extract_spreadsheet_id(spreadsheet_id)
    client = get_sheets_client()

    try:
        spreadsheet = client.open_by_key(spreadsheet_id)
    except gspread.SpreadsheetNotFound:
        raise HTTPException(404, f"Spreadsheet not found: {spreadsheet_id}")

    try:
        service = load_service_config(spreadsheet)
    except (ValueError, gspread.WorksheetNotFound) as e:
        raise HTTPException(400, f"Invalid config worksheet: {e}")

    worksheet = spreadsheet.get_worksheet(TESTS_WORKSHEET_INDEX)
    result = process_worksheet(worksheet, service)
    commit_id = result.get("commit_id")
    if commit_id is not None:
        init_db()
        save_run(result, datetime.now(timezone.utc).isoformat(), commit_id)

    # Generate the report HTML string
    html_report = generate_html_report(result)

    # Return the result along with the HTML report
    result_dict = dict(result)
    result_dict["html_report"] = html_report
    return RunResult(**result_dict)


@app.get("/reports", response_class=HTMLResponse)
async def view_reports():
    """Serve the HTML dashboard directly to the browser."""
    html_content = generate_dashboard_html()
    return html_content


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
