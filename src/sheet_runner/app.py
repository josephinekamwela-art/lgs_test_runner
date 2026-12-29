"""
FastAPI application for running tests from Google Sheets.

Run with: uv run uvicorn sheet_runner:app --reload --port 8000
"""

import logging
import os
import time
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
from sheet_runner.repo_manager import RepoSetupError
from sheet_runner.sheets import (
    TESTS_WORKSHEET_INDEX,
    extract_spreadsheet_id,
    get_sheets_client,
    load_service_config,
)

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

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
    logger.info("Run started: spreadsheet=%s", spreadsheet_id)
    started = time.monotonic()

    try:
        client = get_sheets_client()

        try:
            spreadsheet = client.open_by_key(spreadsheet_id)
        except gspread.SpreadsheetNotFound:
            raise HTTPException(404, f"Spreadsheet not found: {spreadsheet_id}")

        try:
            service = load_service_config(spreadsheet)
        except (ValueError, gspread.WorksheetNotFound) as e:
            raise HTTPException(400, f"Invalid config worksheet: {e}")
        logger.info(
            "Config: service=%s repo=%s parent_module=%s fixtures=%s",
            service.name,
            service.repo,
            service.parent_module,
            service.fixtures,
        )
        worksheet = spreadsheet.get_worksheet(TESTS_WORKSHEET_INDEX)
        try:
            result = process_worksheet(worksheet, service)
        except RepoSetupError as e:
            raise HTTPException(502, str(e)) from e
        commit_id = result.get("commit_id")
        if commit_id is not None:
            init_db()
            save_run(result, datetime.now(timezone.utc).isoformat(), commit_id)
        logger.info(
            "Run finished: %d passed, %d failed, %d total in %.1fs",
            result["passed"],
            result["failed"],
            result["total"],
            time.monotonic() - started,
        )

        # Generate the report HTML string
        html_report = generate_html_report(result)

        # Return the result along with the HTML report
        result_dict = dict(result)
        result_dict["html_report"] = html_report
        return RunResult(**result_dict)
    except HTTPException as e:
        logger.warning("Run rejected (%s): %s", e.status_code, e.detail)
        raise
    except Exception:
        logger.exception("Run failed for spreadsheet %s", spreadsheet_id)
        raise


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
