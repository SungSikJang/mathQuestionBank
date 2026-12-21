from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdfplumber
import pymupdf

THEMES: dict[int, str] = {
    1: "series_and_differential_equations",
    2: "sets_relations_and_groups",
    3: "statistics_and_probability",
    4: "discrete_mathematics",
    5: "calculus",
}
_QUESTION_LINE = re.compile(r"^\s*(?:(?:question|q)\s+)?(?P<number>\d{1,2})[.)]?\s+(?=\S)", re.I)
_QUESTION_WORD = re.compile(r"^\s*(?:question|q)\s+", re.I)


class PDFProcessingError(ValueError):
    pass


@dataclass(frozen=True)
class QuestionCandidate:
    number: int
    text: str
    segments: list[dict[str, Any]]
    confidence: float


def suggest_metadata(filename: str) -> dict[str, Any]:
    stem = Path(filename).stem
    lower = stem.lower()
    year_match = re.search(r"(?:19|20)\d{2}", stem)
    if not year_match:
        short_year = re.search(r"(?<!\d)(\d{2})(?:05|11)(?!\d)", stem)
        session_year = re.search(r"(?:^|[^A-Za-z])(?:M|N)(\d{2})(?:$|[^0-9])", stem, re.I)
        if short_year:
            year_number = int(short_year.group(1))
            year_match_value = 1900 + year_number if year_number >= 90 else 2000 + year_number
        elif session_year:
            year_number = int(session_year.group(1))
            year_match_value = 1900 + year_number if year_number >= 90 else 2000 + year_number
        else:
            year_match_value = None
    else:
        year_match_value = int(year_match.group())

    timezone_match = re.search(r"(?:^|[^A-Za-z0-9])TZ\s*([1-3])(?:$|[^0-9])", stem, re.I)
    paper_match = re.search(r"paper[_ -]*([1-9]\d*)|(?:^|[-_])P([1-9]\d*)(?:[-_]|$)", stem, re.I)
    paper_number = (paper_match.group(1) or paper_match.group(2)) if paper_match else None
    month = None
    if re.search(r"(?:^|[^A-Za-z])(?:Nov(?:ember)?|N(?:\d{2})?)(?:$|[^A-Za-z0-9])|2025N$", stem, re.I):
        month = "Nov"
    elif re.search(r"(?:^|[^A-Za-z])May(?:$|[^A-Za-z])|(?:^|[^A-Za-z])M(?:\d{2})?(?:$|[^A-Za-z0-9])", stem, re.I):
        month = "May"
    else:
        date_code = re.search(r"(?<!\d)\d{2}(05|11)(?:\D|$)", stem)
        if date_code:
            month = "May" if date_code.group(1) == "05" else "Nov"

    theme = None
    for code, slug in THEMES.items():
        if slug in lower:
            theme = code
            break
    if theme is None:
        theme_match = re.search(r"_([1-5])(?:_markscheme)?$", stem, re.I)
        if theme_match:
            theme = int(theme_match.group(1))
    return {
        "year": year_match_value,
        "timezone": f"TZ{timezone_match.group(1)}" if timezone_match else None,
        "paper_name": f"P{paper_number}" if paper_number else None,
        "month": month,
        "theme": theme,
    }


def extract_candidates(pdf_path: Path) -> list[QuestionCandidate]:
    try:
        document = pdfplumber.open(pdf_path)
    except Exception as exc:
        raise PDFProcessingError(f"Could not open PDF: {exc}") from exc

    with document:
        pages = document.pages
        if not pages:
            raise PDFProcessingError("The PDF contains no pages.")
        if not any((page.extract_text() or "").strip() for page in pages):
            return _extract_ocr_candidates(pdf_path)

        markers: list[tuple[int, float, int, bool]] = []
        seen_numbers: set[tuple[int, int]] = set()
        for page_index, page in enumerate(pages):
            try:
                lines = page.extract_text_lines()
            except AttributeError:
                lines = _lines_from_words(page.extract_words())
            for line in lines:
                text = str(line.get("text", "")).strip()
                match = _QUESTION_LINE.match(text)
                if not match:
                    continue
                x0 = float(line.get("x0", 0))
                top = float(line.get("top", 0))
                if x0 > page.width * 0.28 or top < page.height * 0.035:
                    continue
                number = int(match.group("number"))
                key = (page_index, number)
                if key in seen_numbers:
                    continue
                seen_numbers.add(key)
                markers.append((page_index, top, number, bool(_QUESTION_WORD.match(text))))

        markers.sort(key=lambda marker: (marker[0], marker[1]))
        accepted = _sequential_markers(markers)
        if not accepted:
            return []

        candidates: list[QuestionCandidate] = []
        for index, (start_page, start_top, number, explicit) in enumerate(accepted):
            if index + 1 < len(accepted):
                end_page, end_top, _, _ = accepted[index + 1]
            else:
                end_page, end_top = len(pages) - 1, pages[-1].height

            segments: list[dict[str, Any]] = []
            text_parts: list[str] = []
            for page_index in range(start_page, end_page + 1):
                page = pages[page_index]
                top = start_top if page_index == start_page else 0.0
                bottom = end_top if page_index == end_page else page.height
                if page_index == end_page and page_index != start_page or (
                    page_index == end_page and index + 1 < len(accepted)
                ):
                    bottom -= 1.0
                if page_index == start_page:
                    top -= 2.0
                tight = _tight_bbox(page, top, bottom)
                if tight is None:
                    continue
                x0, top, x1, bottom = tight
                segment = {
                    "page": page_index + 1,
                    "bbox": {"x0": x0, "top": top, "x1": x1, "bottom": bottom},
                }
                segments.append(segment)
                cropped = page.crop((x0, top, x1, bottom), strict=False).extract_text()
                if cropped:
                    text_parts.append(cropped)

            next_number = accepted[index + 1][2] if index + 1 < len(accepted) else number + 1
            confidence = 0.9 if explicit or next_number == number + 1 else 0.65
            candidates.append(
                QuestionCandidate(
                    number=number,
                    text="\n".join(text_parts).strip(),
                    segments=segments,
                    confidence=confidence,
                )
            )
        return candidates


_PAD = 4.0
_OCR_DPI = 200


def _tessdata() -> str:
    exe = shutil.which("tesseract")
    if not exe:
        raise PDFProcessingError(
            "Scanned or image-only PDFs need OCR, but Tesseract is not installed "
            "(macOS: brew install tesseract)."
        )
    candidates = [
        os.environ.get("TESSDATA_PREFIX", ""),
        str(Path(exe).resolve().parents[1] / "share" / "tessdata"),
        "/opt/homebrew/share/tessdata",
        "/usr/local/share/tessdata",
        "/usr/share/tesseract-ocr/5/tessdata",
        "/usr/share/tessdata",
    ]
    for candidate in candidates:
        if candidate and (Path(candidate) / "eng.traineddata").exists():
            return candidate
    raise PDFProcessingError("Tesseract is installed but its 'eng' language data was not found.")


def _ocr_page_words(page: Any, clip: tuple[float, float, float, float] | None = None) -> list[tuple]:
    textpage = page.get_textpage_ocr(
        language="eng", dpi=_OCR_DPI, full=True, tessdata=_tessdata()
    )
    rect = pymupdf.Rect(*clip) if clip else None
    return page.get_text("words", clip=rect, textpage=textpage, sort=True)


def _words_to_text(words: list[tuple]) -> str:
    lines: dict[tuple[int, int], list[tuple]] = {}
    for word in words:
        lines.setdefault((word[5], word[6]), []).append(word)
    ordered = sorted(lines.values(), key=lambda row: (min(w[1] for w in row), min(w[0] for w in row)))
    return "\n".join(" ".join(w[4] for w in sorted(row, key=lambda w: w[0])) for row in ordered)


def _ocr_text(pdf_path: Path, page_index: int, clip: tuple[float, float, float, float]) -> str:
    with pymupdf.open(pdf_path) as doc:
        return _words_to_text(_ocr_page_words(doc[page_index], clip))


def _extract_ocr_candidates(pdf_path: Path) -> list[QuestionCandidate]:
    _tessdata()
    with pymupdf.open(pdf_path) as doc:
        pages = [(float(p.rect.width), float(p.rect.height), _ocr_page_words(p)) for p in doc]

    markers: list[tuple[int, float, int, bool]] = []
    seen: set[tuple[int, int]] = set()
    for page_index, (width, height, words) in enumerate(pages):
        rows: dict[tuple[int, int], list[tuple]] = {}
        for word in words:
            rows.setdefault((word[5], word[6]), []).append(word)
        for row in rows.values():
            row.sort(key=lambda w: w[0])
            text = " ".join(w[4] for w in row)
            match = _QUESTION_LINE.match(text)
            if not match:
                continue
            x0, top = float(row[0][0]), float(min(w[1] for w in row))
            if x0 > width * 0.28 or top < height * 0.035:
                continue
            number = int(match.group("number"))
            if (page_index, number) in seen:
                continue
            seen.add((page_index, number))
            markers.append((page_index, top, number, bool(_QUESTION_WORD.match(text))))
    markers.sort(key=lambda m: (m[0], m[1]))
    accepted = _sequential_markers(markers)

    candidates: list[QuestionCandidate] = []
    for index, (start_page, start_top, number, explicit) in enumerate(accepted):
        if index + 1 < len(accepted):
            end_page, end_top = accepted[index + 1][0], accepted[index + 1][1] - 1.0
        else:
            end_page, end_top = len(pages) - 1, pages[-1][1]
        segments: list[dict[str, Any]] = []
        text_parts: list[str] = []
        for page_index in range(start_page, end_page + 1):
            width, height, words = pages[page_index]
            top = start_top - 2.0 if page_index == start_page else height * 0.04
            bottom = end_top if page_index == end_page else height * 0.94
            bottom = min(bottom, height * 0.94) if page_index == end_page and index + 1 == len(accepted) else bottom
            inside = [w for w in words if top <= (w[1] + w[3]) / 2 <= bottom]
            if not inside:
                continue
            x0 = max(0.0, min(w[0] for w in inside) - _PAD)
            x1 = min(width, max(w[2] for w in inside) + _PAD)
            # Keep the full vertical band so diagrams without OCR text stay inside
            t = max(0.0, top)
            b = min(height, bottom)
            segments.append({"page": page_index + 1, "bbox": {"x0": x0, "top": t, "x1": x1, "bottom": b}})
            text_parts.append(_words_to_text(inside))
        next_number = accepted[index + 1][2] if index + 1 < len(accepted) else number + 1
        # OCR is less reliable, so cap confidence below native-text extraction
        confidence = 0.75 if explicit or next_number == number + 1 else 0.5
        candidates.append(
            QuestionCandidate(number=number, text="\n".join(text_parts).strip(), segments=segments, confidence=confidence)
        )
    return candidates


def _tight_bbox(page: Any, top: float, bottom: float) -> tuple[float, float, float, float] | None:
    """Shrink a vertical band to the content it contains, ignoring headers/footers."""
    width, height = float(page.width), float(page.height)
    top = max(top, height * 0.04)
    bottom = min(bottom, height * 0.94)
    top = max(0.0, top)
    if bottom - top < 2:
        return None
    region = page.crop((0, top, width, bottom), strict=False)
    boxes = [(float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])) for w in region.extract_words()]
    for kind in ("rects", "lines", "curves", "images"):
        for obj in getattr(region, kind, []):
            try:
                boxes.append((float(obj["x0"]), float(obj["top"]), float(obj["x1"]), float(obj["bottom"])))
            except (KeyError, TypeError, ValueError):
                continue
    boxes = [
        b
        for b in boxes
        if not (b[2] - b[0] >= width * 0.97 and b[3] - b[1] >= (bottom - top) * 0.97)
    ]
    if not boxes:
        return None
    x0 = max(0.0, min(b[0] for b in boxes) - _PAD)
    x1 = min(width, max(b[2] for b in boxes) + _PAD)
    t = max(top, min(b[1] for b in boxes) - _PAD)
    b_ = min(bottom, max(b[3] for b in boxes) + _PAD)
    if x1 <= x0 or b_ - t < 2:
        return None
    return x0, t, x1, b_


def extract_text_for_segments(pdf_path: Path, segments: list[dict[str, Any]]) -> str:
    text_parts: list[str] = []
    with pdfplumber.open(pdf_path) as document:
        for segment in segments:
            page_number = int(segment["page"])
            if page_number < 1 or page_number > len(document.pages):
                raise PDFProcessingError(f"Page {page_number} is outside the source PDF.")
            bbox = segment["bbox"]
            x0, top, x1, bottom = (float(bbox[key]) for key in ("x0", "top", "x1", "bottom"))
            page = document.pages[page_number - 1]
            _validate_bbox(page.width, page.height, x0, top, x1, bottom)
            text = page.crop((x0, top, x1, bottom), strict=False).extract_text()
            if not text and not (page.extract_text() or "").strip():
                text = _ocr_text(pdf_path, page_number - 1, (x0, top, x1, bottom))
            if text:
                text_parts.append(text)
    return "\n".join(text_parts).strip()


def validate_segments(pdf_path: Path, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not segments:
        raise PDFProcessingError("At least one page region is required.")
    normalized: list[dict[str, Any]] = []
    with pdfplumber.open(pdf_path) as document:
        for segment in segments:
            page_number = int(segment["page"])
            if page_number < 1 or page_number > len(document.pages):
                raise PDFProcessingError(f"Page {page_number} is outside the source PDF.")
            bbox = segment["bbox"]
            values = {key: float(bbox[key]) for key in ("x0", "top", "x1", "bottom")}
            page = document.pages[page_number - 1]
            _validate_bbox(page.width, page.height, **values)
            normalized.append({"page": page_number, "bbox": values})
    return normalized


def _validate_bbox(
    width: float,
    height: float,
    x0: float,
    top: float,
    x1: float,
    bottom: float,
) -> None:
    if x0 < 0 or top < 0 or x1 > width or bottom > height or x1 <= x0 or bottom <= top:
        raise PDFProcessingError("A page region has invalid or out-of-page coordinates.")


def _sequential_markers(
    markers: list[tuple[int, float, int, bool]],
) -> list[tuple[int, float, int, bool]]:
    if not markers:
        return []
    accepted: list[tuple[int, float, int, bool]] = []
    for marker in markers:
        if not accepted:
            if marker[2] == 1 or marker[3]:
                accepted.append(marker)
            continue
        previous = accepted[-1][2]
        if marker[2] == previous + 1:
            accepted.append(marker)
        elif marker[3] and marker[2] > previous:
            accepted.append(marker)
    return accepted


def _lines_from_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[float, list[dict[str, Any]]] = {}
    for word in words:
        key = round(float(word["top"]), 1)
        grouped.setdefault(key, []).append(word)
    lines = []
    for top, row in grouped.items():
        row.sort(key=lambda word: float(word["x0"]))
        lines.append(
            {
                "text": " ".join(str(word["text"]) for word in row),
                "x0": min(float(word["x0"]) for word in row),
                "top": top,
            }
        )
    return sorted(lines, key=lambda line: line["top"])
