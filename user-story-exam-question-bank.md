# Create question and solution PDFs from my math exam papers

## User story

As the owner of a collection of high school math exams,
I want to search all exam questions by keyword and export the ones I select,
so that I can create a new practice paper and its solutions without copying questions by hand.

## Acceptance criteria

### Register exams
- [ ] I can upload a questions PDF and its separate solutions PDF together, or attach the solutions later.
- [ ] Year and exam title are required. The app suggests them and I confirm them.
- [ ] The app rejects a PDF that is already registered.
- [ ] Originals are stored unchanged.

### Split and review
- [ ] The app splits each questions PDF into individual questions.
- [ ] Each solution is linked to the question with the same number in the same exam.
- [ ] I can correct question boundaries and solution links before approving them.
- [ ] Missing or doubtful solution links are clearly marked.

### Search and open the original
- [ ] A keyword search covers all approved questions and recognises English word forms, for example "derivative" and "derivatives".
- [ ] I can filter by year, exam and "has solution".
- [ ] "Open original" opens the exam PDF at the right page with the question highlighted.

### Export
- [ ] I can select questions from several exams and change their order.
- [ ] The export creates a questions PDF and, if at least one solution exists, a solutions PDF with the same numbering.
- [ ] A question without a solution shows "No solution available" in the solutions PDF.
- [ ] Every question and solution shows its source: year, exam title, paper, original question number and page.
- [ ] The source line links to the original PDF while the app is running.
- [ ] Formulas and diagrams look the same as in the original.

### Local use
- [ ] The app runs on my computer, makes no outside connections and is not reachable from other devices.

## Out of scope
- Scanned and handwritten papers
- Topic tags and search by meaning
- Searching for formulas
- User accounts and sharing

## Technical notes
- Python, FastAPI, SQLite FTS5, pdfplumber, pypdfium2, pikepdf; React and PDF.js in the browser
- Test splitting and solution matching on about 20 real papers first
- Design: https://claude.ai/artifact/NkGdU6dWaN8myugdegxNqX (private)
