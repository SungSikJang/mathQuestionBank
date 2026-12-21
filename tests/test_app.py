from __future__ import annotations

import re

from io import BytesIO
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from mathquestionbank.api import create_app
from mathquestionbank.config import Settings
from mathquestionbank.pdf_processing import suggest_metadata


def _pdf(text: str) -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    for index, line in enumerate(text.splitlines()):
        page.insert_text((72, 90 + index * 55), line, fontsize=12)
    content = document.tobytes()
    document.close()
    return content


def test_metadata_suggestions_parse_expected_filename_fields() -> None:
    result = suggest_metadata("2024_TZ2_P3_May_statistics_and_probability_questions.pdf")

    assert result == {
        "year": 2024,
        "timezone": "TZ2",
        "paper_name": "P3",
        "month": "May",
        "theme": 3,
    }
    session_result = suggest_metadata("M24_TZ1_P1_questions.pdf")
    assert session_result["year"] == 2024
    assert session_result["month"] == "May"
    theme_result = suggest_metadata("2014_TZ1_P3_May_5.pdf")
    assert theme_result["theme"] == 5


def test_upload_review_search_and_vector_pdf_export(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    root = client.get("/")
    assert root.status_code == 200
    asset_path = root.text.split('src="', 1)[1].split('"', 1)[0]
    assert client.get(asset_path).status_code == 200

    questions = _pdf("1. Integrate the function f(x) = x squared.\n2. Solve the equation x + 1 = 5.")
    solutions = _pdf("1. The antiderivative is x cubed over three.")

    response = client.post(
        "/api/exams",
        data={"year": "2024", "timezone": "TZ1", "paper_name": "P1", "month": "May"},
        files={
            "questions_pdf": ("questions.pdf", questions, "application/pdf"),
            "solutions_pdf": ("markscheme.pdf", solutions, "application/pdf"),
        },
    )
    assert response.status_code == 201, response.text
    exam = response.json()
    assert len(exam["questions"]) == 2
    first, second = exam["questions"]
    assert first["solution_state"] == "matched"
    assert second["solution_state"] == "missing"
    for candidate in (first, second):
        reviewed = client.put(
            f"/api/questions/{candidate['id']}/review",
            json={
                "question_number": candidate["question_number"],
                "question_segments": candidate["question_segments"],
                "solution_number": candidate["solution_number"],
                "solution_segments": candidate["solution_segments"],
                "solution_state": candidate["solution_state"],
            },
        )
        assert reviewed.status_code == 200, reviewed.text
        assert client.post(f"/api/questions/{candidate['id']}/approve").status_code == 200

    solution_preview = client.get(f"/api/questions/{first['id']}/preview", params={"kind": "solution"})
    assert solution_preview.status_code == 200
    assert solution_preview.headers["content-type"] == "image/png"
    assert client.get(f"/api/questions/{second['id']}/preview", params={"kind": "solution"}).status_code == 404

    search = client.get("/api/search", params={"q": "integrate"})
    assert search.status_code == 200
    assert [item["id"] for item in search.json()] == [first["id"]]
    filtered_search = client.get(
        "/api/search",
        params={"q": "solve", "year": 2024, "exam_id": exam["id"], "has_solution": False},
    )
    assert [item["id"] for item in filtered_search.json()] == [second["id"]]

    exported = client.post("/api/exports", json={"question_ids": [first["id"], second["id"]]})
    names = exported.json()
    assert re.fullmatch(r"question_\d{8}_\d{6}\.pdf", names["questions_filename"])
    assert names["solutions_filename"] == names["questions_filename"].replace("question_", "solution_")
    disposition = client.get(names["questions_url"]).headers["content-disposition"]
    assert names["questions_filename"] in disposition
    assert exported.status_code == 201, exported.text
    questions_pdf = client.get(exported.json()["questions_url"])
    solutions_pdf = client.get(exported.json()["solutions_url"])
    assert questions_pdf.status_code == 200
    assert solutions_pdf.status_code == 200
    with pymupdf.open(stream=BytesIO(questions_pdf.content), filetype="pdf") as document:
        assert len(document) == 2
        assert "Integrate" in document[0].get_text()
        assert document[0].get_links()
    with pymupdf.open(stream=BytesIO(solutions_pdf.content), filetype="pdf") as document:
        assert len(document) == 2
        assert "antiderivative" in document[0].get_text()
        assert "No solution available" in document[1].get_text()


def test_question_previews_preserve_pdf_graphics_and_crop_each_page(tmp_path: Path) -> None:
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    with pymupdf.open() as document:
        for color in ((1, 0, 0), (0, 0, 1)):
            page = document.new_page(width=300, height=400)
            page.insert_text((40, 60), "1. Investigate the fraction." if len(document) == 1 else "Continued")
            page.insert_text((80, 95), "1", fontsize=12)
            page.draw_rect((75, 107, 100, 109), color=(0, 0, 0), fill=(0, 0, 0))
            page.insert_text((80, 130), "4", fontsize=12)
            page.insert_text((130, 110), "R", fontsize=12)
            page.insert_text((140, 115), "n", fontsize=7)
            page.draw_rect((60, 140, 100, 180), color=color, fill=color)
            page.draw_rect((10, 250, 290, 350), color=(0, 1, 0), fill=(0, 1, 0))
        original = document.tobytes()
    uploaded = client.post(
        "/api/exams",
        data={"year": "2024", "timezone": "TZ1", "paper_name": "P1", "month": "May"},
        files={"questions_pdf": ("questions.pdf", original, "application/pdf")},
    )
    assert uploaded.status_code == 201, uploaded.text
    question = uploaded.json()["questions"][0]
    regions = [
        {"page": number, "bbox": {"x0": 40, "top": 70, "x1": 200, "bottom": 200}}
        for number in (1, 2)
    ]
    reviewed = client.put(
        f"/api/questions/{question['id']}/review",
        json={"question_segments": regions},
    )
    assert reviewed.status_code == 200, reviewed.text
    for index, expected_color in enumerate(((255, 0, 0), (0, 0, 255))):
        response = client.get(f"/api/questions/{question['id']}/preview", params={"segment": index})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "no-store"
        image = pymupdf.Pixmap(response.content)
        assert (image.width, image.height) == (320, 260)
        assert image.pixel(80, 180) == expected_color
        assert image.pixel(100, 76) == (0, 0, 0)
    assert client.get(f"/api/questions/{question['id']}/preview?segment=2").status_code == 404
    assert client.get(f"/api/questions/{question['id']}/preview?segment=-1").status_code == 422
    assert client.get("/api/questions/99999/preview").status_code == 404
    assert client.get(f"/api/files/{question['question_file_id']}/pdf").content == original


def test_search_can_include_unreviewed_without_allowing_export(tmp_path: Path) -> None:
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    response = client.post(
        "/api/exams",
        data={"year": "2024", "timezone": "TZ1", "paper_name": "P1", "month": "May"},
        files={"questions_pdf": ("questions.pdf", _pdf("1. Investigate this function."), "application/pdf")},
    )
    assert response.status_code == 201, response.text
    exam = response.json()
    question = exam["questions"][0]
    assert client.get("/api/search", params={"q": "investigate"}).json() == []
    params = {"q": "investigate", "include_unreviewed": True, "exam_id": exam["id"], "year": 2024}
    results = client.get("/api/search", params=params)
    assert results.status_code == 200
    assert [(item["id"], item["status"]) for item in results.json()] == [(question["id"], "needs_review")]
    assert client.get("/api/search", params={**params, "year": 2025}).json() == []
    assert client.post("/api/exports", json={"question_ids": [question["id"]]}).status_code == 201
    assert client.post("/api/exports", json={"question_ids": [99999]}).status_code == 422
    assert client.post(f"/api/questions/{question['id']}/approve").status_code == 200
    assert client.get("/api/search", params={"q": "investigate"}).json()[0]["status"] == "approved"
    assert len(client.get("/api/search", params=params).json()) == 1


def test_search_sorts_by_exam_date_or_relevance(tmp_path: Path) -> None:
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    # Import out of date order so insertion order cannot satisfy the date sort.
    for year, month, text in [
        (2024, "May", "1. Investigate this function."),
        (2023, "Nov", "1. Investigate investigate investigate."),
        (2024, "Nov", "1. Investigate the sequence.\n2. Investigate its limit."),
    ]:
        response = client.post(
            "/api/exams",
            data={"year": year, "timezone": "TZ1", "paper_name": "P1", "month": month},
            files={"questions_pdf": ("questions.pdf", _pdf(text), "application/pdf")},
        )
        assert response.status_code == 201, response.text

    params = {"q": "investigate", "include_unreviewed": True}
    expected = [(2024, "Nov", 1), (2024, "Nov", 2), (2024, "May", 1), (2023, "Nov", 1)]
    for sort in (None, "date_desc", "date_asc"):
        response = client.get("/api/search", params={**params, **({"sort": sort} if sort else {})})
        assert response.status_code == 200
        actual = [(row["year"], row["month"], row["question_number"]) for row in response.json()]
        assert actual == (expected if sort != "date_asc" else [expected[3], expected[2], *expected[:2]])

    relevance = client.get("/api/search", params={**params, "sort": "relevance"}).json()
    assert len(relevance) == 4
    assert [row["rank"] for row in relevance] == sorted(row["rank"] for row in relevance)
    assert relevance[0]["year"] == 2023
    assert client.get("/api/search", params={**params, "sort": "invalid"}).status_code == 422


def test_batch_import_pairs_themes_and_reports_unmatched_files(tmp_path: Path) -> None:
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    files = [
        ("files", ("2024_TZ1_P1_May.pdf", _pdf("1. Integrate x squared."), "application/pdf")),
        ("files", ("2024_TZ1_P1_May_markscheme.pdf", _pdf("1. The answer is x cubed."), "application/pdf")),
        ("files", ("2024_TZ1_P3_May_3.pdf", _pdf("1. Find the probability."), "application/pdf")),
        (
            "files",
            (
                "2024_TZ1_P3_May_statistics_and_probability_markscheme.pdf",
                _pdf("1. The probability is one half."),
                "application/pdf",
            ),
        ),
        ("files", ("2025_TZ2_P2_Nov_calculus.pdf", _pdf("1. Solve the equation."), "application/pdf")),
        ("files", ("2025_TZ3_P1_May_marksheme.pdf", _pdf("1. Unmatched solution."), "application/pdf")),
        ("files", ("not_an_exam.pdf", _pdf("1. Invalid filename."), "application/pdf")),
    ]

    response = client.post("/api/batch-import", files=files)

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["summary"] == {
        "imported_count": 3,
        "failed_count": 1,
        "processing_failed_count": 0,
        "missing_solution_count": 1,
        "unmatched_solution_count": 1,
    }
    theme_exam = next(item for item in result["imported"] if item["metadata"]["paper_name"] == "P3")
    assert theme_exam["metadata"]["theme"] == 3
    assert theme_exam["matched_solution_count"] == 1
    assert result["missing_solutions"][0]["filename"] == "2025_TZ2_P2_Nov_calculus.pdf"
    assert result["unmatched_solutions"][0]["filename"] == "2025_TZ3_P1_May_marksheme.pdf"
    assert result["failed"][0]["filename"] == "not_an_exam.pdf"


def test_search_requires_all_keywords(tmp_path: Path) -> None:
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    response = client.post(
        "/api/exams",
        data={"year": "2024", "timezone": "TZ1", "paper_name": "P1", "month": "May"},
        files={"questions_pdf": ("questions.pdf", _pdf("1. Investigate this function."), "application/pdf")},
    )
    assert response.status_code == 201, response.text
    base = {"include_unreviewed": True}

    def count(q: str) -> int:
        return len(client.get("/api/search", params={**base, "q": q}).json())

    assert count("investigate function") == 1
    assert count("investigate AND function") == 1
    assert count("investigate, function") == 1
    assert count('"this function"') == 1
    assert count('"function this"') == 0
    assert count("investigate integral") == 0
