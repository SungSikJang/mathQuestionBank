# Math Question Bank

A local-first library for organizing exam question PDFs and markschemes. It extracts question text and page regions, lets you review those boundaries and solution matches, and supports full-text search and ordered PDF exports with source citations.

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- Node.js 20.19+ or 22.12+

## Run locally

```sh
uv sync --group dev
npm --prefix frontend install
npm --prefix frontend run build
uv run mathquestionbank
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The API binds only to loopback. For frontend development, run `npm --prefix frontend run dev` in a second terminal and open [http://127.0.0.1:5173](http://127.0.0.1:5173).

## Use

Upload a questions PDF and optionally its markscheme. Year, time zone (`TZ1`–`TZ3`), paper name (`P1`, `P2`, …), and month (`May` or `Nov`) are required; filename-based suggestions can be changed before upload. Theme is optional: 1 series and differential equations, 2 sets/relations/groups, 3 statistics and probability, 4 discrete mathematics, or 5 calculus.

For multiple papers, expand **Batch import named PDFs** and select the question PDFs and markschemes together. Name them `yyyy_timezone_papername_month[_theme].pdf` and `yyyy_timezone_papername_month[_theme]_markscheme.pdf`; theme may be a code (`1`–`5`) or its mapped name from the list above. The alternate `_marksheme` suffix is accepted as well. Files pair only when all metadata, including optional theme, matches. Missing markschemes are allowed and listed in the import report; unmatched markschemes, invalid names, duplicate pairs, and processing failures are reported without blocking other valid pairs.

The app proposes question boundaries and matches solutions by question number. Review the extracted page regions, correct them by drawing on the source PDF, resolve doubtful solution matches, and approve each question. Search shows approved questions by default. To search newly imported questions too, enable **Include unreviewed questions** in the search filters and click **Apply filters**; results display their review status. Unreviewed questions can be exported too, so check their regions first. Select search results to create an ordered questions PDF and a corresponding solutions PDF; missing solutions are marked, and exported pages link back to the original local PDF.

Search results default to **Exam date: newest first**, ordered by year and then month (November after May). Use **Sort by** to switch immediately to oldest first or relevance.

Question content in search results is rendered from the original PDF regions, preserving fractions, subscripts, special symbols, and diagrams across all pages. Previews load as you scroll and also work for existing imports without reprocessing. Extracted plain text remains the keyword-search index, not a reconstruction of mathematical notation; it is available under **Extracted search text** during review. PDF exports continue to preserve vector content.

Digital PDFs with selectable text are supported; scanned/image-only PDFs and OCR are not. Original files are stored unchanged in the operating system's application-data directory:

- macOS: `~/Library/Application Support/MathQuestionBank`
- Windows: `%LOCALAPPDATA%/MathQuestionBank`
- Linux: `$XDG_DATA_HOME/mathquestionbank`, or `~/.local/share/mathquestionbank`

Set `MATHQUESTIONBANK_DATA_DIR` to use another local directory. The default upload limit is 100 MiB per PDF; set `MATHQUESTIONBANK_MAX_UPLOAD_BYTES` to change it.

## Tests

```sh
uv run pytest
npm --prefix frontend run build
```
