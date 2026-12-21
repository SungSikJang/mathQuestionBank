from __future__ import annotations

import json
from datetime import datetime
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pymupdf
import pypdfium2 as pdfium
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings
from .db import Database
from .pdf_processing import (
    PDFProcessingError,
    QuestionCandidate,
    THEMES,
    extract_candidates,
    extract_text_for_segments,
    suggest_metadata,
    validate_segments,
)
from .storage import StoredPDF, UploadError, store_pdf_upload

_PAPER_NAME = re.compile(r"^P[1-9]\d*$")
_BATCH_FILENAME = re.compile(
    r"^(?P<year>\d{4})_(?P<timezone>TZ[1-3])_(?P<paper>P[1-9]\d*)_"
    r"(?P<month>May|Nov)(?:_(?P<theme>series_and_differential_equations|"
    r"sets_relations_and_groups|statistics_and_probability|discrete_mathematics|"
    r"calculus|[1-5]))?$",
    re.I,
)
_SOLUTION_SUFFIX = re.compile(r"_(?:markscheme|marksheme)$", re.I)


@dataclass(frozen=True)
class _BatchKey:
    year: int
    timezone: str
    paper_name: str
    month: str
    theme: int | None


class Region(BaseModel):
    page: int = Field(ge=1)
    bbox: dict[str, float]


class ReviewUpdate(BaseModel):
    question_number: int | None = Field(default=None, gt=0)
    question_segments: list[Region]
    solution_number: int | None = Field(default=None, gt=0)
    solution_segments: list[Region] | None = None
    solution_state: str | None = None


class ManualQuestion(BaseModel):
    question_number: int = Field(gt=0)
    question_segments: list[Region]
    solution_number: int | None = Field(default=None, gt=0)


class ExportRequest(BaseModel):
    question_ids: list[int] = Field(min_length=1)


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings.from_env()
    config.prepare()
    database = Database(config.database_path)
    database.initialize()

    app = FastAPI(title="Math Question Bank", version="0.1.0")
    app.state.settings = config
    app.state.database = database

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/metadata/suggest")
    def metadata_suggestions(filename: str = Query(min_length=1, max_length=255)) -> dict[str, Any]:
        return suggest_metadata(filename)

    @app.post("/api/exams", status_code=201)
    async def create_exam(
        year: int = Form(..., ge=1900, le=2200),
        timezone: str = Form(...),
        paper_name: str = Form(...),
        month: str = Form(...),
        theme: int | None = Form(default=None),
        title: str | None = Form(default=None, max_length=200),
        questions_pdf: UploadFile = File(...),
        solutions_pdf: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        _validate_metadata(year, timezone, paper_name, month, theme)
        stored: list[StoredPDF] = []
        try:
            question_file = await store_pdf_upload(questions_pdf, config)
            stored.append(question_file)
            solution_file = None
            if solutions_pdf is not None and solutions_pdf.filename:
                solution_file = await store_pdf_upload(solutions_pdf, config)
                stored.append(solution_file)
            _reject_duplicate_uploads(database, stored)
        except UploadError as exc:
            _remove_new_files(stored)
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except HTTPException:
            _remove_new_files(stored)
            raise

        exam_title = (title or "").strip() or f"{year} {month} {paper_name} {timezone}"
        exam_id = None
        try:
            with database.transaction() as connection:
                cursor = connection.execute(
                    """INSERT INTO exams(title, year, timezone, paper_name, month, theme)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (exam_title, year, timezone, paper_name, month, theme),
                )
                exam_id = int(cursor.lastrowid)
                _insert_file(connection, exam_id, "questions", question_file)
                if solution_file is not None:
                    _insert_file(connection, exam_id, "solutions", solution_file)
        except Exception as exc:
            _remove_new_files(stored)
            raise HTTPException(status_code=500, detail=f"Could not register the exam: {exc}") from exc

        process_exam(database, int(exam_id))
        return _exam_detail(database, int(exam_id))

    @app.post("/api/batch-import")
    async def batch_import(files: list[UploadFile] = File(...)) -> dict[str, Any]:
        if not files:
            raise HTTPException(status_code=422, detail="Select one or more PDF files to import.")
        grouped: dict[_BatchKey, dict[str, list[UploadFile]]] = {}
        failed: list[dict[str, str]] = []
        imported: list[dict[str, Any]] = []
        missing_solutions: list[dict[str, Any]] = []
        unmatched_solutions: list[dict[str, str]] = []

        for upload in files:
            try:
                key, role = _parse_batch_filename(upload.filename or "")
            except ValueError as exc:
                failed.append({"filename": upload.filename or "(unnamed)", "reason": str(exc)})
                continue
            grouped.setdefault(key, {"questions": [], "solutions": []})[role].append(upload)

        for key, group in grouped.items():
            questions = group["questions"]
            solutions = group["solutions"]
            if not questions:
                unmatched_solutions.extend(
                    {"filename": item.filename or "(unnamed)", "reason": "No question PDF has matching metadata."}
                    for item in solutions
                )
                continue
            if len(questions) > 1:
                for item in questions:
                    failed.append(
                        {
                            "filename": item.filename or "(unnamed)",
                            "reason": "More than one question PDF has the same metadata; the pair is ambiguous.",
                        }
                    )
                for item in solutions:
                    failed.append(
                        {
                            "filename": item.filename or "(unnamed)",
                            "reason": "The matching question PDF group is ambiguous.",
                        }
                    )
                continue
            if len(solutions) > 1:
                failed.append(
                    {
                        "filename": questions[0].filename or "(unnamed)",
                        "reason": "More than one markscheme PDF has the same metadata; the pair is ambiguous.",
                    }
                )
                for item in solutions:
                    failed.append(
                        {
                            "filename": item.filename or "(unnamed)",
                            "reason": "More than one markscheme PDF has the same metadata; the pair is ambiguous.",
                        }
                    )
                continue

            question = questions[0]
            solution = solutions[0] if solutions else None
            stored: list[StoredPDF] = []
            try:
                question_pdf = await store_pdf_upload(question, config)
                stored.append(question_pdf)
                solution_pdf = None
                if solution:
                    solution_pdf = await store_pdf_upload(solution, config)
                    stored.append(solution_pdf)
                _reject_duplicate_uploads(database, stored)
                with database.transaction() as connection:
                    cursor = connection.execute(
                        """INSERT INTO exams(title, year, timezone, paper_name, month, theme)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            f"{key.year} {key.month} {key.paper_name} {key.timezone}",
                            key.year,
                            key.timezone,
                            key.paper_name,
                            key.month,
                            key.theme,
                        ),
                    )
                    exam_id = int(cursor.lastrowid)
                    _insert_file(connection, exam_id, "questions", question_pdf)
                    if solution_pdf:
                        _insert_file(connection, exam_id, "solutions", solution_pdf)
            except Exception as exc:
                _remove_new_files(stored)
                failed.append(
                    {
                        "filename": question.filename or "(unnamed)",
                        "reason": str(exc.detail) if isinstance(exc, HTTPException) else str(exc),
                    }
                )
                if solution:
                    failed.append(
                        {
                            "filename": solution.filename or "(unnamed)",
                            "reason": "Could not import its matching question PDF.",
                        }
                    )
                continue

            processing_error = None
            try:
                process_exam(database, exam_id)
            except HTTPException as exc:
                processing_error = str(exc.detail)
            except Exception as exc:
                processing_error = f"Question extraction failed: {exc}"
            if processing_error:
                with database.transaction() as connection:
                    connection.execute(
                        "UPDATE exams SET processing_state = 'failed', processing_error = ? WHERE id = ?",
                        (processing_error, exam_id),
                    )

            detail = _exam_detail(database, exam_id)
            matched_count = sum(question["solution_state"] == "matched" for question in detail["questions"])
            imported.append(
                {
                    "exam_id": exam_id,
                    "title": detail["title"],
                    "question_filename": question.filename,
                    "solution_filename": solution.filename if solution else None,
                    "metadata": {
                        "year": key.year,
                        "timezone": key.timezone,
                        "paper_name": key.paper_name,
                        "month": key.month,
                        "theme": key.theme,
                    },
                    "question_count": len(detail["questions"]),
                    "matched_solution_count": matched_count,
                    "processing_state": detail["processing_state"],
                    "processing_error": detail["processing_error"],
                }
            )
            if not solution:
                missing_solutions.append(
                    {
                        "filename": question.filename,
                        "metadata": imported[-1]["metadata"],
                    }
                )

        return {
            "imported": imported,
            "failed": failed,
            "missing_solutions": missing_solutions,
            "unmatched_solutions": unmatched_solutions,
            "summary": {
                "imported_count": len(imported),
                "failed_count": len(failed),
                "processing_failed_count": sum(bool(item["processing_error"]) for item in imported),
                "missing_solution_count": len(missing_solutions),
                "unmatched_solution_count": len(unmatched_solutions),
            },
        }

    @app.post("/api/exams/{exam_id}/solution", status_code=201)
    async def attach_solution(exam_id: int, solutions_pdf: UploadFile = File(...)) -> dict[str, Any]:
        with database.connect() as connection:
            exam = connection.execute("SELECT id FROM exams WHERE id = ?", (exam_id,)).fetchone()
            existing_questions = connection.execute(
                "SELECT COUNT(*) AS count FROM questions WHERE exam_id = ?", (exam_id,)
            ).fetchone()["count"]
        if exam is None:
            raise HTTPException(status_code=404, detail="Exam not found.")
        stored: list[StoredPDF] = []
        try:
            solution_file = await store_pdf_upload(solutions_pdf, config)
            stored.append(solution_file)
            _reject_duplicate_uploads(database, stored)
        except UploadError as exc:
            _remove_new_files(stored)
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except HTTPException:
            _remove_new_files(stored)
            raise

        solution_id = uuid.uuid4().hex
        try:
            with database.transaction() as connection:
                already_attached = connection.execute(
                    "SELECT id FROM files WHERE exam_id = ? AND role = 'solutions'", (exam_id,)
                ).fetchone()
                if already_attached:
                    raise HTTPException(status_code=409, detail="A solutions PDF is already attached.")
                _insert_file(connection, exam_id, "solutions", solution_file, file_id=solution_id)
        except HTTPException:
            _remove_new_files(stored)
            raise
        except Exception as exc:
            _remove_new_files(stored)
            raise HTTPException(status_code=500, detail=f"Could not attach the solutions PDF: {exc}") from exc

        if existing_questions:
            _match_existing_questions(database, exam_id, solution_id, solution_file.path)
        else:
            process_exam(database, exam_id)
        return _exam_detail(database, exam_id)

    @app.post("/api/exams/{exam_id}/process")
    def process_exam_route(exam_id: int) -> dict[str, Any]:
        try:
            process_exam(database, exam_id)
        except HTTPException:
            raise
        return _exam_detail(database, exam_id)

    @app.get("/api/exams")
    def list_exams() -> list[dict[str, Any]]:
        with database.connect() as connection:
            rows = connection.execute(
                """SELECT e.*,
                          (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id) AS question_count,
                          (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id AND q.status = 'approved') AS approved_count
                   FROM exams e ORDER BY e.year DESC, e.month, e.paper_name, e.id DESC"""
            ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/api/exams/{exam_id}")
    def get_exam(exam_id: int) -> dict[str, Any]:
        try:
            return _exam_detail(database, exam_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Exam not found.") from exc

    @app.get("/api/exams/{exam_id}/questions")
    def list_questions(exam_id: int) -> list[dict[str, Any]]:
        with database.connect() as connection:
            if connection.execute("SELECT 1 FROM exams WHERE id = ?", (exam_id,)).fetchone() is None:
                raise HTTPException(status_code=404, detail="Exam not found.")
            rows = connection.execute(
                "SELECT * FROM questions WHERE exam_id = ? ORDER BY question_number, id",
                (exam_id,),
            ).fetchall()
        return [_question_dict(row) for row in rows]

    @app.post("/api/exams/{exam_id}/questions", status_code=201)
    def add_question(exam_id: int, request: ManualQuestion) -> dict[str, Any]:
        with database.connect() as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
            question_file = connection.execute(
                "SELECT * FROM files WHERE exam_id = ? AND role = 'questions'", (exam_id,)
            ).fetchone()
            solution_file = connection.execute(
                "SELECT * FROM files WHERE exam_id = ? AND role = 'solutions'", (exam_id,)
            ).fetchone()
        if exam is None or question_file is None:
            raise HTTPException(status_code=404, detail="Exam or questions PDF not found.")
        try:
            segments = validate_segments(Path(question_file["stored_path"]), _regions(request.question_segments))
            text = extract_text_for_segments(Path(question_file["stored_path"]), segments)
        except (PDFProcessingError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        solution_match = None
        if request.solution_number is not None:
            if solution_file is None:
                raise HTTPException(status_code=422, detail="No solutions PDF is attached to this exam.")
            try:
                candidates = extract_candidates(Path(solution_file["stored_path"]))
            except PDFProcessingError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            matches = [candidate for candidate in candidates if candidate.number == request.solution_number]
            if len(matches) != 1:
                raise HTTPException(status_code=422, detail="The selected solution number was not found uniquely.")
            solution_match = matches[0]

        try:
            with database.transaction() as connection:
                cursor = connection.execute(
                    """INSERT INTO questions(
                           exam_id, question_file_id, question_number, question_text, question_segments,
                           solution_file_id, solution_number, solution_segments, solution_state,
                           extraction_confidence, status
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'needs_review')""",
                    (
                        exam_id,
                        question_file["id"],
                        request.question_number,
                        text,
                        json.dumps(segments),
                        solution_file["id"] if solution_match and solution_file else None,
                        solution_match.number if solution_match else None,
                        json.dumps(solution_match.segments if solution_match else []),
                        "matched" if solution_match else "missing",
                        1.0,
                    ),
                )
                question_id = int(cursor.lastrowid)
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"Could not add question: {exc}") from exc
        return _get_question(database, question_id)

    @app.put("/api/questions/{question_id}/review")
    def review_question(question_id: int, request: ReviewUpdate) -> dict[str, Any]:
        with database.connect() as connection:
            row = connection.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Question not found.")
            question_file = connection.execute(
                "SELECT * FROM files WHERE id = ?", (row["question_file_id"],)
            ).fetchone()
            solution_file = connection.execute(
                "SELECT * FROM files WHERE exam_id = ? AND role = 'solutions'", (row["exam_id"],)
            ).fetchone()
            solution_region = None
            if request.solution_number is not None:
                solution_region = connection.execute(
                    """SELECT solution_segments FROM questions
                       WHERE exam_id = ? AND solution_number = ? AND solution_file_id IS NOT NULL
                       LIMIT 1""",
                    (row["exam_id"], request.solution_number),
                ).fetchone()
        try:
            question_segments = validate_segments(
                Path(question_file["stored_path"]), _regions(request.question_segments)
            )
            text = extract_text_for_segments(Path(question_file["stored_path"]), question_segments)
        except (PDFProcessingError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        solution_segments: list[dict[str, Any]] = []
        solution_state = "missing"
        solution_file_id = None
        solution_number = request.solution_number
        if request.solution_segments:
            if solution_file is None:
                raise HTTPException(status_code=422, detail="No solutions PDF is attached to this exam.")
            try:
                solution_segments = validate_segments(
                    Path(solution_file["stored_path"]), _regions(request.solution_segments)
                )
            except (PDFProcessingError, ValueError, KeyError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            solution_file_id = solution_file["id"]
            solution_state = request.solution_state if request.solution_state in {"matched", "doubtful"} else "matched"
        elif request.solution_number is not None:
            if solution_file is None or solution_region is None:
                raise HTTPException(status_code=422, detail="The selected solution region is not available.")
            solution_segments = json.loads(solution_region["solution_segments"])
            solution_file_id = solution_file["id"]
            solution_state = "matched"
        elif request.solution_state == "doubtful":
            solution_state = "doubtful"

        new_number = request.question_number if request.question_number is not None else row["question_number"]
        try:
            with database.transaction() as connection:
                connection.execute(
                    """UPDATE questions SET question_number = ?, question_text = ?, question_segments = ?,
                              solution_file_id = ?, solution_number = ?, solution_segments = ?,
                              solution_state = ?, status = 'needs_review'
                       WHERE id = ?""",
                    (
                        new_number,
                        text,
                        json.dumps(question_segments),
                        solution_file_id,
                        solution_number if solution_file_id else None,
                        json.dumps(solution_segments),
                        solution_state,
                        question_id,
                    ),
                )
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"Could not save the review: {exc}") from exc
        return _get_question(database, question_id)

    @app.post("/api/questions/{question_id}/approve")
    def approve_question(question_id: int) -> dict[str, Any]:
        with database.transaction() as connection:
            row = connection.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Question not found.")
            if not json.loads(row["question_segments"]):
                raise HTTPException(status_code=409, detail="Question boundaries must be reviewed before approval.")
            if row["solution_state"] == "doubtful":
                raise HTTPException(status_code=409, detail="Resolve the doubtful solution link before approval.")
            connection.execute("UPDATE questions SET status = 'approved' WHERE id = ?", (question_id,))
        return _get_question(database, question_id)

    @app.get("/api/questions/{question_id}/preview")
    def question_preview(
        question_id: int,
        segment: int = Query(default=0, ge=0),
        kind: Literal["question", "solution"] = "question",
    ) -> Response:
        with database.connect() as connection:
            question = connection.execute(
                f"""SELECT q.{kind}_segments AS segments, f.stored_path
                    FROM questions q JOIN files f ON f.id = q.{kind}_file_id
                    WHERE q.id = ?""",
                (question_id,),
            ).fetchone()
        if question is None or not Path(question["stored_path"]).is_file():
            raise HTTPException(status_code=404, detail="Question or source PDF not found.")
        segments = json.loads(question["segments"] or "[]")
        if segment >= len(segments):
            raise HTTPException(status_code=404, detail="Region not found.")
        region = segments[segment]
        try:
            with pymupdf.open(question["stored_path"]) as document:
                page = document[int(region["page"]) - 1]
                bbox = region["bbox"]
                clip = pymupdf.Rect(bbox["x0"], bbox["top"], bbox["x1"], bbox["bottom"]) & page.rect
                if clip.is_empty or clip.is_infinite:
                    raise ValueError("The question region has invalid coordinates.")
                scale = min(2.0, 2000 / clip.width, 3000 / clip.height)
                image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
                return Response(
                    content=image.tobytes("png"),
                    media_type="image/png",
                    headers={"Cache-Control": "no-store"},
                )
        except (RuntimeError, ValueError, IndexError, OSError) as exc:
            raise HTTPException(status_code=422, detail=f"Could not render the question region: {exc}") from exc

    @app.get("/api/search")
    def search_questions(
        q: str = Query(min_length=1, max_length=200),
        year: int | None = None,
        exam_id: int | None = None,
        has_solution: bool | None = None,
        include_unreviewed: bool = False,
        sort: Literal["date_desc", "date_asc", "relevance"] = "date_desc",
    ) -> list[dict[str, Any]]:
        # Every keyword must match; "quoted text" is a phrase and AND/&/+/commas are only separators
        terms: list[str] = []
        for phrase, words in re.findall(r'"([^"]*)"|([^"]+)', q):
            if phrase:
                phrase_tokens = re.findall(r"[A-Za-z0-9_]+", phrase)
                if phrase_tokens:
                    terms.append('"' + " ".join(phrase_tokens) + '"')
                continue
            for token in re.findall(r"[A-Za-z0-9_]+", words):
                if token.upper() != "AND":
                    terms.append(f'"{token}"*')
        if not terms:
            return []
        match = " AND ".join(terms)
        clauses = ["question_fts MATCH ?"]
        if not include_unreviewed:
            clauses.append("q.status = 'approved'")
        params: list[Any] = [match]
        if year is not None:
            clauses.append("e.year = ?")
            params.append(year)
        if exam_id is not None:
            clauses.append("e.id = ?")
            params.append(exam_id)
        if has_solution is not None:
            clauses.append("q.solution_file_id IS " + ("NOT NULL" if has_solution else "NULL"))
        month_order = "CASE e.month WHEN 'May' THEN 5 WHEN 'Nov' THEN 11 END"
        tie_breaker = "e.id, q.question_number, q.id"
        order_by = {
            "date_desc": f"e.year DESC, {month_order} DESC, {tie_breaker}",
            "date_asc": f"e.year ASC, {month_order} ASC, {tie_breaker}",
            "relevance": f"rank, e.year DESC, {month_order} DESC, {tie_breaker}",
        }[sort]
        with database.connect() as connection:
            rows = connection.execute(
                f"""SELECT q.*, e.title AS exam_title, e.year, e.timezone, e.paper_name, e.month,
                           q.solution_file_id IS NOT NULL AS has_solution,
                           bm25(question_fts) AS rank
                    FROM question_fts
                    JOIN questions q ON q.id = question_fts.rowid
                    JOIN exams e ON e.id = q.exam_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY {order_by}
                    LIMIT 200""",
                params,
            ).fetchall()
        return [_question_dict(row) for row in rows]

    @app.post("/api/exports", status_code=201)
    def create_export(request: ExportRequest) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(request.question_ids))
        placeholders = ",".join("?" for _ in unique_ids)
        with database.connect() as connection:
            rows = connection.execute(
                f"""SELECT q.*, e.title AS exam_title, e.year, e.timezone, e.paper_name, e.month,
                           q.solution_file_id IS NOT NULL AS has_solution,
                           qf.stored_path AS question_path, qf.id AS question_source_id,
                           sf.stored_path AS solution_path
                    FROM questions q
                    JOIN exams e ON e.id = q.exam_id
                    JOIN files qf ON qf.id = q.question_file_id
                    LEFT JOIN files sf ON sf.id = q.solution_file_id
                    WHERE q.id IN ({placeholders})""",
                unique_ids,
            ).fetchall()
        by_id = {int(row["id"]): row for row in rows}
        if len(by_id) != len(unique_ids):
            raise HTTPException(status_code=422, detail="Every selected question must exist.")
        selected = [by_id[question_id] for question_id in unique_ids]
        export_id = uuid.uuid4().hex
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        question_name = f"question_{stamp}.pdf"
        solution_name = f"solution_{stamp}.pdf"
        question_path = config.exports_dir / f"{export_id}-{question_name}"
        solution_path = config.exports_dir / f"{export_id}-{solution_name}"
        try:
            _write_export(selected, question_path, "question", config.port)
            has_any_solution = any(row["solution_file_id"] for row in selected)
            if has_any_solution:
                _write_export(selected, solution_path, "solution", config.port)
            else:
                solution_path = None
            with database.transaction() as connection:
                connection.execute(
                    "INSERT INTO exports(id, question_path, solution_path) VALUES (?, ?, ?)",
                    (export_id, str(question_path), str(solution_path) if solution_path else None),
                )
        except Exception as exc:
            question_path.unlink(missing_ok=True)
            if solution_path:
                solution_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail=f"Could not generate the PDFs: {exc}") from exc
        return {
            "id": export_id,
            "questions_url": f"/api/exports/{export_id}/questions",
            "solutions_url": f"/api/exports/{export_id}/solutions" if solution_path else None,
            "questions_filename": question_name,
            "solutions_filename": solution_name if solution_path else None,
        }

    @app.get("/api/exports/{export_id}/{kind}")
    def download_export(export_id: str, kind: str) -> FileResponse:
        if kind not in {"questions", "solutions"}:
            raise HTTPException(status_code=404, detail="Export not found.")
        with database.connect() as connection:
            record = connection.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
        if record is None:
            raise HTTPException(status_code=404, detail="Export not found.")
        path = record["question_path"] if kind == "questions" else record["solution_path"]
        if not path or not Path(path).is_file():
            raise HTTPException(status_code=404, detail="Export file not found.")
        download_name = Path(path).name.split("-", 1)[-1]
        return FileResponse(path, media_type="application/pdf", filename=download_name)

    @app.get("/api/files/{file_id}/pdf")
    def get_original_pdf(file_id: str) -> FileResponse:
        with database.connect() as connection:
            file_record = connection.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        if file_record is None or not Path(file_record["stored_path"]).is_file():
            raise HTTPException(status_code=404, detail="PDF not found.")
        return FileResponse(
            file_record["stored_path"],
            media_type="application/pdf",
            filename=file_record["original_filename"],
            content_disposition_type="inline",
        )

    @app.get("/api/files/{file_id}/thumbnail")
    def get_pdf_thumbnail(file_id: str, page: int = Query(default=1, ge=1)) -> Response:
        with database.connect() as connection:
            file_record = connection.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        if file_record is None:
            raise HTTPException(status_code=404, detail="PDF not found.")
        try:
            document = pdfium.PdfDocument(file_record["stored_path"])
            if page > len(document):
                raise HTTPException(status_code=404, detail="Page not found.")
            bitmap = document[page - 1].render(scale=1.5)
            image = bitmap.to_pil()
            from io import BytesIO

            buffer = BytesIO()
            image.save(buffer, format="PNG")
            return Response(content=buffer.getvalue(), media_type="image/png")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Could not render the PDF page: {exc}") from exc

    static_dir = Path(__file__).with_name("static")
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/", response_class=HTMLResponse)
    def home() -> Response:
        index_file = static_dir / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return HTMLResponse(
            "<html><body><h1>Math Question Bank</h1>"
            "<p>Build the local frontend with <code>npm --prefix frontend run build</code>.</p>"
            "<p><a href='/docs'>Open the local API documentation</a></p></body></html>"
        )

    return app


def process_exam(database: Database, exam_id: int) -> None:
    with database.connect() as connection:
        exam = connection.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        question_file = connection.execute(
            "SELECT * FROM files WHERE exam_id = ? AND role = 'questions'", (exam_id,)
        ).fetchone()
        solution_file = connection.execute(
            "SELECT * FROM files WHERE exam_id = ? AND role = 'solutions'", (exam_id,)
        ).fetchone()
        approved = connection.execute(
            "SELECT COUNT(*) AS count FROM questions WHERE exam_id = ? AND status = 'approved'", (exam_id,)
        ).fetchone()["count"]
    if exam is None or question_file is None:
        raise HTTPException(status_code=404, detail="Exam or questions PDF not found.")
    if approved:
        raise HTTPException(status_code=409, detail="Approved questions cannot be overwritten by reprocessing.")

    try:
        question_candidates = extract_candidates(Path(question_file["stored_path"]))
    except PDFProcessingError as exc:
        with database.transaction() as connection:
            connection.execute(
                "UPDATE exams SET processing_state = 'failed', processing_error = ? WHERE id = ?",
                (str(exc), exam_id),
            )
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    solution_candidates: list[QuestionCandidate] = []
    solution_error = None
    if solution_file:
        try:
            solution_candidates = extract_candidates(Path(solution_file["stored_path"]))
        except PDFProcessingError as exc:
            solution_error = str(exc)
    solution_counts = Counter(candidate.number for candidate in solution_candidates)
    solution_by_number = {
        candidate.number: candidate for candidate in solution_candidates if solution_counts[candidate.number] == 1
    }

    with database.transaction() as connection:
        connection.execute("DELETE FROM questions WHERE exam_id = ? AND status = 'needs_review'", (exam_id,))
        for candidate in question_candidates:
            solution_candidate = solution_by_number.get(candidate.number)
            if solution_candidate:
                solution_state = "matched"
            elif solution_counts.get(candidate.number, 0) > 1:
                solution_state = "doubtful"
            else:
                solution_state = "missing"
            connection.execute(
                """INSERT INTO questions(
                       exam_id, question_file_id, question_number, question_text, question_segments,
                       solution_file_id, solution_number, solution_segments, solution_state,
                       extraction_confidence, status
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'needs_review')""",
                (
                    exam_id,
                    question_file["id"],
                    candidate.number,
                    candidate.text,
                    json.dumps(candidate.segments),
                    solution_file["id"] if solution_candidate and solution_file else None,
                    solution_candidate.number if solution_candidate else None,
                    json.dumps(solution_candidate.segments if solution_candidate else []),
                    solution_state,
                    candidate.confidence,
                ),
            )
        if question_candidates:
            state = "needs_review"
            error = solution_error
        else:
            state = "needs_review"
            error = "No numbered question boundaries were detected; add question regions manually."
        connection.execute(
            "UPDATE exams SET processing_state = ?, processing_error = ? WHERE id = ?",
            (state, error, exam_id),
        )


def _match_existing_questions(database: Database, exam_id: int, solution_file_id: str, path: Path) -> None:
    try:
        candidates = extract_candidates(path)
    except PDFProcessingError as exc:
        with database.transaction() as connection:
            connection.execute(
                "UPDATE exams SET processing_state = 'needs_review', processing_error = ? WHERE id = ?",
                (f"Could not detect solution regions: {exc}", exam_id),
            )
        return
    counts = Counter(candidate.number for candidate in candidates)
    by_number = {candidate.number: candidate for candidate in candidates if counts[candidate.number] == 1}
    with database.transaction() as connection:
        questions = connection.execute("SELECT id, question_number FROM questions WHERE exam_id = ?", (exam_id,)).fetchall()
        for question in questions:
            candidate = by_number.get(question["question_number"])
            state = "matched" if candidate else "doubtful" if counts.get(question["question_number"], 0) > 1 else "missing"
            connection.execute(
                """UPDATE questions SET solution_file_id = ?, solution_number = ?, solution_segments = ?,
                          solution_state = ?, status = 'needs_review' WHERE id = ?""",
                (
                    solution_file_id if candidate else None,
                    candidate.number if candidate else None,
                    json.dumps(candidate.segments if candidate else []),
                    state,
                    question["id"],
                ),
            )
        connection.execute(
            "UPDATE exams SET processing_state = 'needs_review', processing_error = NULL WHERE id = ?",
            (exam_id,),
        )


def _write_export(rows: list[Any], path: Path, kind: str, port: int) -> None:
    output = pymupdf.open()
    try:
        for output_number, row in enumerate(rows, start=1):
            source_path = row["question_path"] if kind == "question" else row["solution_path"]
            segments_text = row["question_segments"] if kind == "question" else row["solution_segments"]
            source_file_id = row["question_source_id"] if kind == "question" else row["solution_file_id"]
            if kind == "solution" and not source_path:
                _add_missing_solution_page(output, output_number, row)
                continue
            segments = json.loads(segments_text or "[]")
            if not segments:
                if kind == "solution":
                    _add_missing_solution_page(output, output_number, row)
                    continue
                raise ValueError(f"Question {row['question_number']} has no reviewed page regions.")
            with pymupdf.open(source_path) as source:
                for segment_index, segment in enumerate(segments):
                    page_index = int(segment["page"]) - 1
                    if page_index < 0 or page_index >= len(source):
                        raise ValueError(f"Source page {page_index + 1} is outside the PDF.")
                    bbox = segment["bbox"]
                    clip = pymupdf.Rect(
                        float(bbox["x0"]),
                        float(bbox["top"]),
                        float(bbox["x1"]),
                        float(bbox["bottom"]),
                    )
                    source_page = source[page_index]
                    clip &= source_page.rect
                    if clip.is_empty or clip.is_infinite:
                        raise ValueError("A source region has invalid coordinates.")
                    margin = 30
                    header_height = 30
                    footer_height = 42
                    width = max(72, clip.width + margin * 2)
                    height = max(120, clip.height + header_height + footer_height)
                    page = output.new_page(width=width, height=height)
                    label = "Question" if kind == "question" else "Solution"
                    page.insert_text(
                        (margin, 19),
                        f"{label} {output_number} | Original {row['paper_name']} question {row['question_number']}",
                        fontsize=9,
                    )
                    target = pymupdf.Rect(margin, header_height, width - margin, header_height + clip.height)
                    page.show_pdf_page(target, source, page_index, clip=clip, keep_proportion=True)
                    source_page_number = int(segment["page"])
                    citation = (
                        f"Source: {row['year']} {row['exam_title']}, {row['paper_name']}, "
                        f"question {row['question_number']}, page {source_page_number}"
                    )
                    footer_y = height - 14
                    page.insert_text((margin, footer_y), citation[:160], fontsize=7)
                    link_rect = pymupdf.Rect(margin, footer_y - 10, min(width - margin, margin + 400), footer_y + 3)
                    file_id = source_file_id
                    page.insert_link(
                        {
                            "kind": pymupdf.LINK_URI,
                            "from": link_rect,
                            "uri": f"http://127.0.0.1:{port}/api/files/{file_id}/pdf#page={source_page_number}",
                        }
                    )
                    if segment_index > 0:
                        page.insert_text((width - 100, 19), f"{label} {output_number} (continued)", fontsize=8)
        output.save(path, garbage=4, deflate=True)
    finally:
        output.close()


def _add_missing_solution_page(output: pymupdf.Document, output_number: int, row: Any) -> None:
    page = output.new_page(width=612, height=792)
    page.insert_text((48, 60), f"Solution {output_number}", fontsize=18)
    page.insert_text((48, 100), "No solution available", fontsize=14)
    page.insert_text(
        (48, 135),
        f"Source: {row['year']} {row['exam_title']}, {row['paper_name']}, question {row['question_number']}",
        fontsize=10,
    )


def _parse_batch_filename(filename: str) -> tuple[_BatchKey, str]:
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    if Path(basename).suffix.lower() != ".pdf":
        raise ValueError("File must have a .pdf extension.")
    stem = Path(basename).stem
    solution_match = _SOLUTION_SUFFIX.search(stem)
    role = "solutions" if solution_match else "questions"
    if solution_match:
        stem = stem[: solution_match.start()]
    match = _BATCH_FILENAME.fullmatch(stem)
    if not match:
        raise ValueError(
            "Filename must follow yyyy_timezone_papername_month[_theme]"
            "[_markscheme].pdf; theme may be a code 1-5 or a supported theme name."
        )
    theme_token = match.group("theme")
    theme = None
    if theme_token:
        if theme_token.isdigit():
            theme = int(theme_token)
        else:
            theme = next(code for code, name in THEMES.items() if name == theme_token.lower())
    key = _BatchKey(
        year=int(match.group("year")),
        timezone=match.group("timezone").upper(),
        paper_name=match.group("paper").upper(),
        month=match.group("month").title(),
        theme=theme,
    )
    if key.year < 1900 or key.year > 2200:
        raise ValueError("Year must be between 1900 and 2200.")
    return key, role


def _validate_metadata(year: int, timezone: str, paper_name: str, month: str, theme: int | None) -> None:
    if timezone not in {"TZ1", "TZ2", "TZ3"}:
        raise HTTPException(status_code=422, detail="Time zone must be TZ1, TZ2, or TZ3.")
    if not _PAPER_NAME.fullmatch(paper_name):
        raise HTTPException(status_code=422, detail="Paper name must look like P1, P2, and so on.")
    if month not in {"May", "Nov"}:
        raise HTTPException(status_code=422, detail="Month must be May or Nov.")
    if theme is not None and theme not in THEMES:
        raise HTTPException(status_code=422, detail=f"Theme must be one of {sorted(THEMES)}.")


def _reject_duplicate_uploads(database: Database, stored: list[StoredPDF]) -> None:
    hashes = [item.sha256 for item in stored]
    if len(hashes) != len(set(hashes)):
        raise HTTPException(status_code=409, detail="The question and solution PDFs have identical content.")
    with database.connect() as connection:
        placeholders = ",".join("?" for _ in hashes)
        duplicate = connection.execute(
            f"SELECT original_filename FROM files WHERE sha256 IN ({placeholders}) LIMIT 1",
            hashes,
        ).fetchone()
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail=f"This PDF is already registered as {duplicate['original_filename']}.",
        )


def _insert_file(
    connection: Any,
    exam_id: int,
    role: str,
    pdf: StoredPDF,
    file_id: str | None = None,
) -> str:
    file_id = file_id or uuid.uuid4().hex
    connection.execute(
        """INSERT INTO files(id, exam_id, role, original_filename, stored_path, sha256, page_count)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (file_id, exam_id, role, pdf.original_filename, str(pdf.path), pdf.sha256, pdf.page_count),
    )
    return file_id


def _remove_new_files(files: list[StoredPDF]) -> None:
    for item in files:
        if item.created:
            item.path.unlink(missing_ok=True)


def _exam_detail(database: Database, exam_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        exam = connection.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if exam is None:
            raise KeyError(exam_id)
        files = connection.execute("SELECT * FROM files WHERE exam_id = ? ORDER BY role", (exam_id,)).fetchall()
        questions = connection.execute(
            "SELECT * FROM questions WHERE exam_id = ? ORDER BY question_number, id", (exam_id,)
        ).fetchall()
    result = dict(exam)
    result["files"] = [
        {
            "id": row["id"],
            "role": row["role"],
            "original_filename": row["original_filename"],
            "page_count": row["page_count"],
            "url": f"/api/files/{row['id']}/pdf",
        }
        for row in files
    ]
    result["questions"] = [_question_dict(row) for row in questions]
    return result


def _get_question(database: Database, question_id: int) -> dict[str, Any]:
    with database.connect() as connection:
        row = connection.execute(
            """SELECT q.*, e.title AS exam_title, e.year, e.timezone, e.paper_name, e.month
               FROM questions q JOIN exams e ON e.id = q.exam_id WHERE q.id = ?""",
            (question_id,),
        ).fetchone()
    if row is None:
        raise KeyError(question_id)
    return _question_dict(row)


def _question_dict(row: Any) -> dict[str, Any]:
    result = dict(row)
    for field in ("question_segments", "solution_segments"):
        value = result.get(field)
        if isinstance(value, str):
            result[field] = json.loads(value)
    return result


def _regions(regions: list[Region]) -> list[dict[str, Any]]:
    return [region.model_dump() for region in regions]
