# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

**Setup and run:**
```sh
uv sync --group dev
npm --prefix frontend install
npm --prefix frontend run build   # copies output to src/mathquestionbank/static/
uv run mathquestionbank           # serves at http://127.0.0.1:8000
```

**Frontend dev (hot reload at :5173, API at :8000):**
```sh
npm --prefix frontend run dev
```

**Tests:**
```sh
uv run pytest                     # all tests
uv run pytest tests/test_app.py::test_metadata_suggestions_parse_expected_filename_fields  # single test
```

The test suite requires a built frontend (`src/mathquestionbank/static/index.html` must exist) for the root-page assertion in the integration test.

## Architecture

This is a local-first fullstack app: a **FastAPI** backend (Python) with a **React + TypeScript** frontend (Vite). The compiled frontend is embedded inside the Python package at `src/mathquestionbank/static/` and served as static files by FastAPI.

### Backend layers

| Module | Responsibility |
|---|---|
| `config.py` | `Settings` dataclass; reads `MATHQUESTIONBANK_DATA_DIR` and `MATHQUESTIONBANK_MAX_UPLOAD_BYTES` from env |
| `db.py` | Thin `Database` wrapper around `sqlite3`; holds the full schema as a SQL string; provides `connect()` and `transaction()` context managers |
| `storage.py` | Streams upload to a temp file, validates the PDF, computes sha256, moves to `originals/<hash[:2]>/<hash>.pdf` |
| `pdf_processing.py` | Uses `pdfplumber` to detect numbered question boundaries by regex; returns `QuestionCandidate` dataclasses with `segments` (page + bbox dicts) |
| `api.py` | `create_app(settings)` factory; all routes are closures that close over `config` and `database`; also contains `process_exam()` orchestration logic |

### Data model

```
exams ──< files (role: 'questions' | 'solutions')
exams ──< questions
questions.question_segments / solution_segments  → JSON-encoded list of {page, bbox}
question_fts   → FTS5 virtual table backed by questions.question_text, kept in sync via triggers
exports        → generated PDF file paths (not linked back to questions)
```

**Question lifecycle:** `needs_review` → `approved`. Reprocessing (re-running extraction) is blocked once any question is approved. Solution match states: `matched` / `missing` / `doubtful`.

### PDF tooling

- `pdfplumber` — text extraction and question boundary detection
- `pymupdf` — PDF rendering and composing export PDFs
- `pikepdf` — PDF validation on upload
- `pypdfium2` — page thumbnail rendering

### Key design details

- PDFs are deduplicated by sha256 at upload time; a file already in `originals/` is reused without copying.
- Segments (page regions) are stored as JSON strings in SQLite and parsed in Python at read time.
- The export endpoint clips source PDF regions into new pages with citation footers and URI links back to `http://127.0.0.1:{port}/api/files/{file_id}/pdf`.
- Batch import pairs files by parsing `yyyy_timezone_papername_month[_theme][_markscheme].pdf` filenames; `_marksheme` (typo) is also accepted.
- Tests instantiate the app with `Settings(data_dir=tmp_path)` and use `fastapi.testclient.TestClient`; the `_pdf()` helper builds minimal in-memory PDFs with `pymupdf`.
