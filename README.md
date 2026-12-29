# Sheet Test Runner (STR)

STR is a spreadsheet-based, table-driven test harness. It lets teams write
functional tests for Python SDKs and services as rows in a Google Sheet (target
function, inputs, expected output or expected error).

On each run, a FastAPI service clones the project under test into an isolated
virtualenv, sets up per-test fixtures that the project provides, runs every
case, and writes pass/fail status and cell-level failure highlighting back to
the sheet. Secrets are injected from the server environment, never stored in the
sheet.

## Sheets

1. [Agronomist SDK Spreadsheet Link](https://docs.google.com/spreadsheets/d/1kZuKg0KHtIkCM1o7iJk0AMCoPPv2sKD-N5NHA21_LNE/edit?usp=sharing)

## How to use

Enter tests on the first worksheet and then hit the button that says "Test
Runner".

## Spreadsheet Format

The spreadsheet has two worksheets, identified by position (names don't matter):

1. **Tests** (first worksheet): one row per test.
2. **Config** (second worksheet): the one service every test runs against, and
   where its code lives.

### Tests worksheet

| test_name   | fixture | function                | input                    | expected              | status |
| ----------- | ------- | ----------------------- | ------------------------ | --------------------- | ------ |
| get_product | client  | assembly.get_product_by | "TEST-001"               |                       |        |
| with_port   |         | client._with_port       | "http://127.0.0.1", 3000 | http://127.0.0.1:3000 |        |

- **test_name**: descriptive name for the test case
- **fixture**: name of a fixture from the config worksheet to call the function
  on, or empty to call it on the service's module (no fixture is created)
- **function**: function to call on the module or fixture (dotted paths like
  `assembly.get_product_by` work)
- **input**: comma-separated arguments (see format below)
- **expected**: expected return value, or the expected error message if the
  function should raise
- **status**: leave blank — coloured green (pass) or red (fail) automatically

### Config worksheet

Labels in column A, values in column B, no header row:

|                |                                                      |
| -------------- | ---------------------------------------------------- |
| service        | Agronomist SDK                                       |
| repo           | git@github.com:Local-Grown-Salads/agronomist-sdk.git |
| parent_module  | lgs_agronomist_sdk                                   |
| fixture.client | lgs_agronomist_sdk.testing:create                    |

- **service**: name of the service, shown in the report
- **repo**: git URL to clone
- **parent_module**: Python module to import from the repo
- **`fixture.<name>`**: optional, any number of rows. A
  `package.module:function` in the service's repo that returns a fresh object
  for each test that names it in its `fixture` column. The test calls a method
  on it, and its `close()` is called after the test if it has one

The config is re-read on every run, so edits take effect immediately.

To test a local checkout without editing the shared sheet, set `LOCAL_REPOS` in
your `.env` (see `.env.example`). The sheet's `repo` is then cloned from that
local path instead.

**Examples:**

```
1, 2                    → [1, 2]           (integers)
"hello", " world"       → ["hello", " world"] (strings)
3.14, 2                 → [3.14, 2]        (float + int)
"prefix", 100, "suffix" → ["prefix", 100, "suffix"]
```

## Adding a fixture to your project

A fixture is the object a test calls its function on, such as an SDK client.
**Fixtures live in your project's repo, not in this runner.** The runner clones
your repo, imports the factory you name on the config sheet, and calls it.

1. **Add a factory to your project**, e.g. `your_package/testing.py`:

   ```python
   from your_package.client import Client


   def create() -> Client:
       """Return a ready-to-use client for one test."""
       return Client()
   ```

   - It takes **no arguments**. Read settings from environment variables, the
     same way any other caller of your project would.
   - It returns a **fresh object** each call. The runner calls it once per test
     row that uses it, so tests don't share state.
   - If the object has a `close()` method, the runner calls it after the test,
     including when the test fails. Put teardown there (close connections, stop
     subprocesses).
   - Merge it to your repo's **default branch**; the runner clones that branch.

2. **Register it on the config worksheet**, one row per fixture:

   |                |                             |
   | -------------- | --------------------------- |
   | fixture.client | your_package.testing:create |

   The name after `fixture.` is what test rows refer to. Add more rows for more
   fixtures (e.g. `fixture.async_client`).

3. **Name it in each test row that needs it**, in the `fixture` column:

   | test_name   | fixture | function                | input            |
   | ----------- | ------- | ----------------------- | ---------------- |
   | get_product | client  | assembly.get_product_by | "TEST-001"       |
   | with_port   |         | client._with_port       | "http://…", 3000 |

   The first row calls `create().assembly.get_product_by("TEST-001")`. The
   second has no fixture, so it calls `your_package.client._with_port(...)` on
   the module and creates nothing.

4. **Secrets your fixture needs** (database URLs, API keys) go in the runner's
   server environment, never on the sheet. Ask the runner's maintainers to add
   them as GitHub secrets (see `.env.example` for the current ones).

Example: the Agronomist SDK's fixture is
[`lgs_agronomist_sdk/testing.py`](https://github.com/Local-Grown-Salads/agronomist-sdk/blob/main/lgs_agronomist_sdk/testing.py).

## Quick Start

```bash
# Install dependencies
uv sync

# Create .env with your spreadsheet ID
cp .env.example .env

# Run tests
uv run python runner.py
```

First run opens browser for Google auth. Token is saved for future runs.

## Running the Server

For Sheets integration via webhook:

```bash
uv run python server.py
```

Then add `apps_script.js` to your sheet (Extensions → Apps Script) to get a "Run
Tests" button.

### Endpoints

- `POST /run` — Run all tests on the tests worksheet
- `GET /health` — Health check

## Contributing

Contributions are welcome via pull requests. See
[CONTRIBUTING.md](CONTRIBUTING.md) for local development setup.

Deployment is manual. After a PR is merged to `master`, a maintainer runs the
**Deploy to Server** workflow; see
[CONTRIBUTING.md](CONTRIBUTING.md#deployment).
