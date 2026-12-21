import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent, PointerEvent as ReactPointerEvent } from "react";
import { getDocument, GlobalWorkerOptions } from "pdfjs-dist";
import pdfWorker from "pdfjs-dist/build/pdf.worker.min.mjs?url";

GlobalWorkerOptions.workerSrc = pdfWorker;

type Region = { page: number; bbox: { x0: number; top: number; x1: number; bottom: number } };
type ExamFile = { id: string; role: "questions" | "solutions"; original_filename: string; page_count: number; url: string };
type Question = {
  id: number;
  exam_id: number;
  question_file_id: string;
  question_number: number;
  question_text: string;
  question_segments: Region[];
  solution_file_id: string | null;
  solution_number: number | null;
  solution_segments: Region[];
  solution_state: "matched" | "missing" | "doubtful";
  extraction_confidence: number;
  status: "needs_review" | "approved";
  exam_title?: string;
  year?: number;
  timezone?: string;
  paper_name?: string;
  month?: string;
  has_solution?: boolean;
};
type Exam = {
  id: number;
  title: string;
  year: number;
  timezone: string;
  paper_name: string;
  month: string;
  theme: number | null;
  processing_state: string;
  processing_error: string | null;
  files: ExamFile[];
  questions: Question[];
  question_count?: number;
  approved_count?: number;
};
type MetadataSuggestion = { year: number | null; timezone: string | null; paper_name: string | null; month: string | null; theme: number | null };
type BatchImportReport = {
  imported: { exam_id: number; title: string; question_filename: string; solution_filename: string | null; question_count: number; matched_solution_count: number; processing_error: string | null }[];
  failed: { filename: string; reason: string }[];
  missing_solutions: { filename: string }[];
  unmatched_solutions: { filename: string; reason: string }[];
  summary: { imported_count: number; failed_count: number; processing_failed_count: number; missing_solution_count: number; unmatched_solution_count: number };
};
const themes: Record<number, string> = {
  1: "Series and differential equations",
  2: "Sets, relations and groups",
  3: "Statistics and probability",
  4: "Discrete mathematics",
  5: "Calculus",
};

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

function App() {
  const [exams, setExams] = useState<Exam[]>([]);
  const [activeExam, setActiveExam] = useState<Exam | null>(null);
  const [activeQuestion, setActiveQuestion] = useState<Question | null>(null);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Question[]>([]);
  const [hasSearched, setHasSearched] = useState(false);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [yearFilter, setYearFilter] = useState("");
  const [examFilter, setExamFilter] = useState("");
  const [solutionFilter, setSolutionFilter] = useState("");
  const [includeUnreviewed, setIncludeUnreviewed] = useState(false);
  const [sortOrder, setSortOrder] = useState("date_desc");
  const [sourceQuestion, setSourceQuestion] = useState<Question | null>(null);
  const [notice, setNotice] = useState("");
  const [fromSearch, setFromSearch] = useState(false);
  const [initialDocument, setInitialDocument] = useState<"question" | "solution">("question");
  const [busy, setBusy] = useState(false);

  const refreshExams = useCallback(async () => {
    const listed = await request<Exam[]>("/api/exams");
    setExams(listed);
  }, []);

  useEffect(() => {
    void refreshExams().catch((error: Error) => setNotice(error.message));
  }, [refreshExams]);

  const updateResult = (saved: Question) => setResults((items) => items.map((item) => item.id === saved.id ? { ...item, ...saved } : item));

  const editFromSearch = async (question: Question, document: "question" | "solution" = "question") => {
    try {
      const exam = await request<Exam>(`/api/exams/${question.exam_id}`);
      const full = exam.questions.find((item) => item.id === question.id);
      if (!full) throw new Error("Question not found.");
      setActiveExam(exam);
      setActiveQuestion(full);
      setInitialDocument(document);
      setFromSearch(true);
    } catch (error) {
      setNotice((error as Error).message);
    }
  };

  const approveFromSearch = async (question: Question) => {
    try {
      const saved = await request<Question>(`/api/questions/${question.id}/approve`, { method: "POST" });
      updateResult(saved);
      setNotice(`Question ${saved.question_number} approved. You can now select it for export.`);
    } catch (error) {
      setNotice((error as Error).message);
    }
  };

  const closeReview = () => {
    setActiveQuestion(null);
    if (fromSearch) { setActiveExam(null); setFromSearch(false); }
  };

  const loadExam = async (id: number) => {
    setFromSearch(false);
    try {
      const exam = await request<Exam>(`/api/exams/${id}`);
      setActiveExam(exam);
      setActiveQuestion(null);
      setResults([]);
      setHasSearched(false);
    } catch (error) {
      setNotice((error as Error).message);
    }
  };

  const completeReview = async (updated: Question) => {
    try {
      const saved = await request<Question>(`/api/questions/${updated.id}/approve`, { method: "POST" });
      setActiveExam((exam) => exam ? { ...exam, questions: exam.questions.map((question) => question.id === saved.id ? saved : question) } : exam);
      updateResult(saved);
      closeReview();
      setNotice(`Question ${saved.question_number} approved.`);
      await refreshExams();
    } catch (error) {
      setNotice((error as Error).message);
    }
  };

  const runSearch = async (sort = sortOrder) => {
    if (!query.trim()) return;
    try {
      const params = new URLSearchParams({ q: query.trim(), sort });
      if (yearFilter) params.set("year", yearFilter);
      if (examFilter) params.set("exam_id", examFilter);
      if (solutionFilter) params.set("has_solution", solutionFilter);
      if (includeUnreviewed) params.set("include_unreviewed", "true");
      setResults(await request<Question[]>(`/api/search?${params}`));
      setHasSearched(true);
      setSelectedIds([]);
      setActiveExam(null);
    } catch (error) {
      setNotice((error as Error).message);
    }
  };

  const search = (event: FormEvent) => {
    event.preventDefault();
    void runSearch();
  };

  const createExport = async () => {
    try {
      const result = await request<{ questions_url: string; solutions_url: string | null; questions_filename: string; solutions_filename: string | null }>("/api/exports", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question_ids: selectedIds }),
      });
      downloadPdf(result.questions_url, result.questions_filename);
      if (result.solutions_url) downloadPdf(result.solutions_url, result.solutions_filename ?? "solution.pdf");
      setNotice("Export PDFs generated.");
    } catch (error) {
      setNotice((error as Error).message);
    }
  };

  const updateResultsSelection = (id: number) => {
    setSelectedIds((ids) => ids.includes(id) ? ids.filter((value) => value !== id) : [...ids, id]);
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" onClick={(event) => { event.preventDefault(); setActiveExam(null); setActiveQuestion(null); setResults([]); setHasSearched(false); }}>
          <span className="brand-mark">∑</span>
          <span>Math Question Bank<small>LOCAL LIBRARY</small></span>
        </a>
        <form className="search" onSubmit={search}>
          <span aria-hidden="true">⌕</span>
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search approved question text…" aria-label="Search question text" />
          <button type="submit" className="search-button">Search</button>
        </form>
        <div className="local-badge"><span /> Stored on this device</div>
      </header>

      <main className="workspace">
        <aside className="sidebar">
          <UploadPanel
            onCreated={async (exam) => { await refreshExams(); setActiveExam(exam); setActiveQuestion(exam.questions.find((item) => item.status === "needs_review") ?? null); setResults([]); setHasSearched(false); }}
            onBatchImported={refreshExams}
            notify={setNotice}
            busy={busy}
            setBusy={setBusy}
          />
          <div className="library-heading">
            <div><p className="eyebrow">YOUR COLLECTION</p><h2>Exam papers</h2></div>
            <span className="count-pill">{exams.length}</span>
          </div>
          <div className="exam-list">
            {exams.length === 0 && <p className="empty-note">Your library is ready for its first paper.</p>}
            {exams.map((exam) => (
              <button key={exam.id} className={`exam-item ${activeExam?.id === exam.id ? "active" : ""}`} onClick={() => void loadExam(exam.id)}>
                <span className="exam-icon">PDF</span>
                <span className="exam-info"><strong>{exam.year} · {exam.month} {exam.paper_name}</strong><small>{exam.timezone} · {exam.question_count ?? exam.questions?.length ?? 0} questions</small></span>
                <span className="item-chevron">›</span>
              </button>
            ))}
          </div>
          <div className="privacy-note"><span>◉</span><p><strong>Private by design</strong><br />Original PDFs stay on this computer.</p></div>
        </aside>

        <section className="content">
          {notice && <div className="notice" role="status"><span>{notice}</span><button aria-label="Dismiss message" onClick={() => setNotice("")}>×</button></div>}
          {activeQuestion && activeExam
            ? <ReviewPanel
                exam={activeExam}
                question={activeQuestion}
                onClose={closeReview}
                initialDocument={fromSearch ? initialDocument : "question"}
                backLabel={fromSearch ? "search results" : exam_label(activeExam)}
                onSaved={(saved) => { updateResult(saved); setActiveExam((exam) => exam ? { ...exam, questions: exam.questions.map((item) => item.id === saved.id ? saved : item) } : exam); }}
                onApproved={completeReview}
                notify={setNotice}
              />
            : activeExam
              ? <ExamPanel exam={activeExam} onReview={setActiveQuestion} onRefresh={async () => { await loadExam(activeExam.id); await refreshExams(); }} notify={setNotice} />
              : hasSearched
                ? <SearchResults
                    results={results}
                    selectedIds={selectedIds}
                    exams={exams}
                    yearFilter={yearFilter}
                    examFilter={examFilter}
                    solutionFilter={solutionFilter}
                    includeUnreviewed={includeUnreviewed}
                    onIncludeUnreviewed={setIncludeUnreviewed}
                    sortOrder={sortOrder}
                    onSortOrder={(value) => { setSortOrder(value); void runSearch(value); }}
                    onYearFilter={setYearFilter}
                    onExamFilter={setExamFilter}
                    onSolutionFilter={setSolutionFilter}
                    onSearch={() => void runSearch()}
                    onSelect={updateResultsSelection}
                    onExport={() => void createExport()}
                    onViewSource={setSourceQuestion}
                    onEdit={(question, document) => void editFromSearch(question, document)}
                    onApprove={(question) => void approveFromSearch(question)}
                  />
                : <Welcome />}
        </section>
      </main>
      {sourceQuestion && <SourceModal question={sourceQuestion} onClose={() => setSourceQuestion(null)} />}
    </div>
  );
}

function exam_label(exam: Exam) {
  return exam.paper_name;
}

function downloadPdf(url: string, filename: string) {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
}

function UploadPanel({ onCreated, onBatchImported, notify, busy, setBusy }: {
  onCreated: (exam: Exam) => void;
  onBatchImported: () => Promise<void>;
  notify: (message: string) => void;
  busy: boolean;
  setBusy: (value: boolean) => void;
}) {
  const [questionFile, setQuestionFile] = useState<File | null>(null);
  const [solutionFile, setSolutionFile] = useState<File | null>(null);
  const [year, setYear] = useState("");
  const [timezone, setTimezone] = useState("");
  const [paper, setPaper] = useState("");
  const [month, setMonth] = useState("");
  const [theme, setTheme] = useState("");
  const [title, setTitle] = useState("");
  const [batchFiles, setBatchFiles] = useState<File[]>([]);
  const [batchBusy, setBatchBusy] = useState(false);
  const [batchReport, setBatchReport] = useState<BatchImportReport | null>(null);

  useEffect(() => {
    if (!questionFile) return;
    let cancelled = false;
    void request<MetadataSuggestion>(`/api/metadata/suggest?filename=${encodeURIComponent(questionFile.name)}`)
      .then((suggestion) => {
        if (cancelled) return;
        if (suggestion.year) setYear(String(suggestion.year));
        if (suggestion.timezone) setTimezone(suggestion.timezone);
        if (suggestion.paper_name) setPaper(suggestion.paper_name);
        if (suggestion.month) setMonth(suggestion.month);
        if (suggestion.theme) setTheme(String(suggestion.theme));
      })
      .catch((error: Error) => { if (!cancelled) notify(error.message); });
    return () => { cancelled = true; };
  }, [questionFile, notify]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!questionFile) return;
    setBusy(true);
    const body = new FormData();
    body.append("year", year);
    body.append("timezone", timezone);
    body.append("paper_name", paper);
    body.append("month", month);
    if (theme) body.append("theme", theme);
    if (title.trim()) body.append("title", title.trim());
    body.append("questions_pdf", questionFile);
    if (solutionFile) body.append("solutions_pdf", solutionFile);
    try {
      const exam = await request<Exam>("/api/exams", { method: "POST", body });
      onCreated(exam);
      notify(exam.processing_error ? `Uploaded. Review needed: ${exam.processing_error}` : "Paper uploaded. Review the extracted question boundaries.");
      setQuestionFile(null); setSolutionFile(null); setYear(""); setTimezone(""); setPaper(""); setMonth(""); setTheme(""); setTitle("");
      const form = event.currentTarget as HTMLFormElement;
      form.reset();
    } catch (error) {
      notify((error as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const submitBatch = async () => {
    if (!batchFiles.length) return;
    setBatchBusy(true);
    const body = new FormData();
    batchFiles.forEach((file) => body.append("files", file));
    try {
      const report = await request<BatchImportReport>("/api/batch-import", { method: "POST", body });
      setBatchReport(report);
      setBatchFiles([]);
      await onBatchImported();
      notify(
        `Batch import: ${report.summary.imported_count} imported, ${report.summary.missing_solution_count} missing markschemes, ${report.summary.failed_count + report.summary.processing_failed_count + report.summary.unmatched_solution_count} files need attention.`,
      );
    } catch (error) {
      notify((error as Error).message);
    } finally {
      setBatchBusy(false);
    }
  };

  return (
    <form className="upload-card" onSubmit={submit}>
      <div className="upload-card-heading"><span className="upload-symbol">↑</span><div><h2>Add exam paper</h2><p>Questions and optional markscheme</p></div></div>
      <label className="file-drop">
        <span className="file-symbol">＋</span><span>{questionFile ? questionFile.name : "Choose questions PDF"}<small>PDF with selectable text</small></span>
        <input type="file" accept="application/pdf,.pdf" required onChange={(event) => setQuestionFile(event.target.files?.[0] ?? null)} />
      </label>
      <label className="file-drop optional">
        <span className="file-symbol">＋</span><span>{solutionFile ? solutionFile.name : "Add markscheme PDF"}<small>Optional · can be added later</small></span>
        <input type="file" accept="application/pdf,.pdf" onChange={(event) => setSolutionFile(event.target.files?.[0] ?? null)} />
      </label>
      <div className="metadata-grid">
        <label>Year<input inputMode="numeric" required min="1900" max="2200" type="number" value={year} onChange={(event) => setYear(event.target.value)} placeholder="2024" /></label>
        <label>Time zone<select required value={timezone} onChange={(event) => setTimezone(event.target.value)}><option value="">Select</option><option>TZ1</option><option>TZ2</option><option>TZ3</option></select></label>
        <label>Paper<input required pattern="P[1-9][0-9]*" value={paper} onChange={(event) => setPaper(event.target.value.toUpperCase())} placeholder="P1" /></label>
        <label>Month<select required value={month} onChange={(event) => setMonth(event.target.value)}><option value="">Select</option><option>May</option><option>Nov</option></select></label>
      </div>
      <label className="full-label">Theme <span className="optional-text">optional</span><select value={theme} onChange={(event) => setTheme(event.target.value)}><option value="">No theme</option>{Object.entries(themes).map(([code, name]) => <option key={code} value={code}>{code} · {name}</option>)}</select></label>
      <details className="title-option"><summary>Custom exam title <span>optional</span></summary><input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={200} placeholder="Defaults to year, month, paper, and timezone" /></details>
      <button className="primary-button upload-submit" disabled={busy || !questionFile}>{busy ? "Uploading and extracting…" : "Upload and review"}<span>→</span></button>
      <p className="upload-footnote">Year, timezone, paper, and month are required.</p>
      <details className="batch-import">
        <summary>Batch import named PDFs</summary>
        <p>Select question PDFs and markschemes together. Files are paired by year, timezone, paper, month, and theme.</p>
        <label className="file-drop batch-drop">
          <span className="file-symbol">＋</span>
          <span>{batchFiles.length ? `${batchFiles.length} PDF${batchFiles.length === 1 ? "" : "s"} selected` : "Choose multiple PDF files"}<small>Matching markschemes may be omitted</small></span>
          <input type="file" accept="application/pdf,.pdf" multiple onChange={(event) => { setBatchFiles(Array.from(event.target.files ?? [])); setBatchReport(null); event.currentTarget.value = ""; }} />
        </label>
        <p className="batch-pattern">yyyy_TZ1_P1_May[_theme].pdf<br />yyyy_TZ1_P1_May[_theme]_markscheme.pdf</p>
        <button type="button" className="secondary-button batch-submit" disabled={batchBusy || !batchFiles.length} onClick={() => void submitBatch()}>
          {batchBusy ? `Importing ${batchFiles.length} PDFs…` : `Import ${batchFiles.length || ""} selected PDFs`}
        </button>
        {batchReport && <div className="batch-report" role="status">
          <strong>{batchReport.summary.imported_count} exams imported</strong>
          <span>{batchReport.summary.missing_solution_count} missing markschemes · {batchReport.summary.failed_count} failed · {batchReport.summary.processing_failed_count} processing issues · {batchReport.summary.unmatched_solution_count} unmatched markschemes</span>
          {batchReport.imported.length > 0 && <div><b>Imported papers</b><ul>{batchReport.imported.map((item) => <li key={item.exam_id}>{item.question_filename} — {item.question_count} questions, {item.matched_solution_count} matched</li>)}</ul></div>}
          {batchReport.missing_solutions.length > 0 && <div><b>Missing markschemes</b><ul>{batchReport.missing_solutions.map((item, index) => <li key={`${item.filename}-${index}`}>{item.filename}</li>)}</ul></div>}
          {batchReport.imported.some((item) => item.processing_error) && <div><b>Processing issues</b><ul>{batchReport.imported.filter((item) => item.processing_error).map((item) => <li key={item.exam_id}>{item.question_filename}: {item.processing_error}</li>)}</ul></div>}
          {[...batchReport.failed, ...batchReport.unmatched_solutions].length > 0 && <div><b>Needs attention</b><ul>{[...batchReport.failed, ...batchReport.unmatched_solutions].map((item, index) => <li key={`${item.filename}-${index}`}>{item.filename}: {item.reason}</li>)}</ul></div>}
        </div>}
      </details>
    </form>
  );
}

function ExamPanel({ exam, onReview, onRefresh, notify }: {
  exam: Exam;
  onReview: (question: Question) => void;
  onRefresh: () => void;
  notify: (message: string) => void;
}) {
  const [attaching, setAttaching] = useState(false);
  const questions = exam.questions ?? [];
  const pending = questions.filter((question) => question.status === "needs_review");
  const questionFile = exam.files.find((file) => file.role === "questions");
  const solutionFile = exam.files.find((file) => file.role === "solutions");

  const attachSolution = async (file?: File) => {
    if (!file) return;
    setAttaching(true);
    const body = new FormData();
    body.append("solutions_pdf", file);
    try {
      await request(`/api/exams/${exam.id}/solution`, { method: "POST", body });
      notify("Markscheme added; question matches are ready for review.");
      onRefresh();
    } catch (error) {
      notify((error as Error).message);
    } finally {
      setAttaching(false);
    }
  };

  return (
    <div className="page-content">
      <div className="breadcrumb"><span>Library</span><b> / </b>{exam.year} {exam.month} {exam.paper_name}</div>
      <div className="exam-hero">
        <div><div className="eyebrow">EXAM PAPER</div><h1>{exam.title}</h1><p>{exam.year} · {exam.timezone} · {exam.paper_name} · {exam.month}{exam.theme ? ` · Theme ${exam.theme}: ${themes[exam.theme]}` : ""}</p></div>
        <span className={`status-badge ${pending.length ? "review" : "approved"}`}>{pending.length ? `${pending.length} to review` : "All reviewed"}</span>
      </div>
      {exam.processing_error && <div className="inline-warning"><strong>Review note</strong> {exam.processing_error}</div>}
      <div className="source-row">
        {questionFile && <a className="source-card" href={questionFile.url} target="_blank" rel="noreferrer"><span className="file-badge">Q</span><span><strong>Questions PDF</strong><small>{questionFile.original_filename} · {questionFile.page_count} pages</small></span><b>↗</b></a>}
        {solutionFile
          ? <a className="source-card" href={solutionFile.url} target="_blank" rel="noreferrer"><span className="file-badge solution">M</span><span><strong>Markscheme PDF</strong><small>{solutionFile.original_filename} · {solutionFile.page_count} pages</small></span><b>↗</b></a>
          : <label className="source-card attach-card"><span className="file-badge solution">＋</span><span><strong>{attaching ? "Adding markscheme…" : "Add markscheme"}</strong><small>PDF · You can attach it anytime</small></span><input type="file" accept="application/pdf,.pdf" disabled={attaching} onChange={(event) => void attachSolution(event.target.files?.[0])} /></label>}
      </div>
      <div className="section-heading"><div><p className="eyebrow">EXTRACTED QUESTIONS</p><h2>Review boundaries and matches</h2></div><span className="count-pill">{questions.length}</span></div>
      {questions.length === 0 ? <div className="empty-panel"><span>⌕</span><h3>No numbered questions detected</h3><p>Open the review tools to add question regions manually from the source PDF.</p></div> : (
        <div className="question-list">
          {questions.map((question) => <button key={question.id} className="question-row" onClick={() => onReview(question)}>
            <span className="question-number">Q{question.question_number}</span>
            <span className="question-summary"><strong>{question.question_text.split("\n").find(Boolean)?.slice(0, 115) || "No text extracted"}</strong><small>{question.question_segments.length} page region{question.question_segments.length === 1 ? "" : "s"} · confidence {Math.round(question.extraction_confidence * 100)}%</small></span>
            <span className={`solution-tag ${question.solution_state}`}>{question.solution_state === "matched" ? `M ${question.solution_number ?? ""}` : question.solution_state === "doubtful" ? "Check match" : "No solution"}</span>
            <span className={`question-status ${question.status}`}>{question.status === "approved" ? "Approved" : "Review"}</span><span className="item-chevron">›</span>
          </button>)}
        </div>
      )}
      <ManualQuestion exam={exam} questionFile={questionFile} onAdded={onRefresh} notify={notify} />
    </div>
  );
}

function ManualQuestion({ exam, questionFile, onAdded, notify }: { exam: Exam; questionFile?: ExamFile; onAdded: () => void; notify: (message: string) => void }) {
  const [open, setOpen] = useState(false);
  const [number, setNumber] = useState("");
  const [regions, setRegions] = useState<Region[]>([]);
  const [saving, setSaving] = useState(false);
  if (!questionFile) return null;
  const add = async () => {
    if (!number || !regions.length) { notify("Select at least one PDF region and enter its question number."); return; }
    setSaving(true);
    try {
      await request(`/api/exams/${exam.id}/questions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question_number: Number(number), question_segments: regions }),
      });
      setRegions([]); setNumber(""); setOpen(false);
      notify(`Question ${number} added to the review queue.`);
      onAdded();
    } catch (error) { notify((error as Error).message); }
    finally { setSaving(false); }
  };
  return <section className="manual-add">
    <button className="text-button" onClick={() => setOpen((value) => !value)}>{open ? "− Cancel manual question" : "+ Add a question manually"}</button>
    {open && <div className="manual-editor"><div className="manual-heading"><label>Question number<input type="number" min="1" value={number} onChange={(event) => setNumber(event.target.value)} /></label><p>Draw a region on each page that contains this question.</p></div>
      <PdfRegionEditor fileId={questionFile.id} regions={regions} onChange={setRegions} label="Question region" />
      <button className="primary-button" disabled={saving || !regions.length} onClick={() => void add()}>{saving ? "Adding…" : "Add to review queue"}</button>
    </div>}
  </section>;
}

function ReviewPanel({ exam, question, onClose, onSaved, onApproved, backLabel, initialDocument, notify }: {
  exam: Exam;
  question: Question;
  onClose: () => void;
  onSaved: (question: Question) => void;
  onApproved: (question: Question) => void;
  backLabel: string;
  initialDocument: "question" | "solution";
  notify: (message: string) => void;
}) {
  const questionFile = exam.files.find((file) => file.role === "questions");
  const solutionFile = exam.files.find((file) => file.role === "solutions");
  const [number, setNumber] = useState(String(question.question_number));
  const [questionRegions, setQuestionRegions] = useState(question.question_segments);
  const [solutionRegions, setSolutionRegions] = useState(question.solution_segments);
  const [solutionNumber, setSolutionNumber] = useState(question.solution_number ? String(question.solution_number) : "");
  const [solutionState, setSolutionState] = useState(question.solution_state);
  const [saving, setSaving] = useState(false);
  const [savedQuestion, setSavedQuestion] = useState<Question>(question);
  const [activeDocument, setActiveDocument] = useState<"question" | "solution">(initialDocument);

  useEffect(() => {
    setNumber(String(question.question_number));
    setQuestionRegions(question.question_segments);
    setSolutionRegions(question.solution_segments);
    setSolutionNumber(question.solution_number ? String(question.solution_number) : "");
    setSolutionState(question.solution_state);
    setSavedQuestion(question);
  }, [question]);

  const save = async (): Promise<Question | null> => {
    setSaving(true);
    try {
      const saved = await request<Question>(`/api/questions/${question.id}/review`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question_number: Number(number),
          question_segments: questionRegions,
          solution_number: solutionNumber ? Number(solutionNumber) : null,
          solution_segments: solutionState === "missing" ? null : solutionRegions.length ? solutionRegions : null,
          solution_state: solutionState,
        }),
      });
      setSavedQuestion(saved);
      onSaved(saved);
      notify("Review changes saved.");
      return saved;
    } catch (error) {
      notify((error as Error).message);
      return null;
    } finally {
      setSaving(false);
    }
  };

  const approve = async () => {
    const saved = await save();
    if (saved) onApproved(saved);
  };

  const solutionChoices = useMemo(() => {
    const byNumber = new Map<number, Region[]>();
    for (const candidate of exam.questions) {
      if (candidate.solution_number && candidate.solution_segments.length && candidate.solution_file_id === solutionFile?.id) {
        byNumber.set(candidate.solution_number, candidate.solution_segments);
      }
    }
    return byNumber;
  }, [exam.questions, solutionFile?.id]);

  return (
    <div className="page-content review-page">
      <button className="back-button" onClick={onClose}>← Back to {backLabel}</button>
      <div className="review-title"><div><p className="eyebrow">BOUNDARY REVIEW · QUESTION {number}</p><h1>Review extracted question</h1><p>Correct the page regions and verify its markscheme match before approving.</p></div><span className="status-badge review">Needs review</span></div>
      <div className="review-number"><label>Question number<input type="number" min="1" value={number} onChange={(event) => setNumber(event.target.value)} /></label><span>Extracted confidence <strong>{Math.round(question.extraction_confidence * 100)}%</strong></span></div>
      {questionFile && <section className="review-editor">
        <div className="editor-heading"><div><p className="eyebrow">SOURCE PDF</p><h2>Question boundary</h2></div><a href={questionFile.url} target="_blank" rel="noreferrer">Open original ↗</a></div>
        <PdfRegionEditor fileId={questionFile.id} regions={questionRegions} onChange={setQuestionRegions} label="Question region" />
        <details className="extract-preview"><summary>Extracted search text (formatting may be incomplete)</summary><p>Use the original PDF above to check mathematical notation and diagrams.</p><pre>{savedQuestion.question_text || "No search text extracted."}</pre></details>
      </section>}
      <section className="review-editor solution-editor">
        <div className="editor-heading"><div><p className="eyebrow">MARKSCHEME LINK</p><h2>Solution region</h2></div>{solutionFile && <a href={solutionFile.url} target="_blank" rel="noreferrer">Open original ↗</a>}</div>
        {!solutionFile ? <div className="empty-inline">No markscheme is attached. You can attach one from the exam page.</div> : <>
          <div className="solution-controls">
            <label>Solution number<input type="number" min="1" value={solutionNumber} onChange={(event) => { setSolutionNumber(event.target.value); setSolutionState("matched"); }} placeholder="Optional" /></label>
            {solutionChoices.size > 0 && <label>Detected solutions<select value="" onChange={(event) => { const selected = Number(event.target.value); if (selected) { setSolutionNumber(String(selected)); setSolutionRegions(solutionChoices.get(selected) ?? []); setSolutionState("matched"); } }}><option value="">Choose matching number</option>{Array.from(solutionChoices.keys()).sort((a, b) => a - b).map((value) => <option value={value} key={value}>Solution {value}</option>)}</select></label>}
            <label>Link status<select value={solutionState} onChange={(event) => { const state = event.target.value as Question["solution_state"]; setSolutionState(state); if (state === "missing") { setSolutionNumber(""); setSolutionRegions([]); } }}><option value="matched">Matched</option><option value="missing">Missing</option><option value="doubtful">Doubtful — resolve before approval</option></select></label>
          </div>
          {activeDocument === "solution" && <PdfRegionEditor fileId={solutionFile.id} regions={solutionRegions} onChange={setSolutionRegions} label="Solution region" />}
          {activeDocument !== "solution" && solutionRegions.length > 0 && <div className="region-summary">{solutionRegions.length} detected solution page region{solutionRegions.length === 1 ? "" : "s"} for question {solutionNumber || "—"} <button className="text-button" onClick={() => setActiveDocument("solution")}>Inspect / edit region</button></div>}
          {activeDocument !== "solution" && solutionRegions.length === 0 && <button className="text-button" onClick={() => { setActiveDocument("solution"); if (!solutionNumber) setSolutionNumber(number); }}>+ Draw a solution region</button>}
        </>}
      </section>
      <div className="review-actions"><button className="secondary-button" disabled={saving} onClick={() => void save()}>{saving ? "Saving…" : "Save review"}</button><button className="primary-button" disabled={saving || !questionRegions.length || solutionState === "doubtful"} onClick={() => void approve()}>{saving ? "Saving…" : "Approve question"}<span>→</span></button></div>
    </div>
  );
}

function PdfRegionEditor({ fileId, regions, onChange, label, readOnly = false, initialPage = 1 }: {
  fileId: string;
  regions: Region[];
  onChange: (regions: Region[]) => void;
  label: string;
  readOnly?: boolean;
  initialPage?: number;
}) {
  const [canvas, setCanvas] = useState<HTMLCanvasElement | null>(null);
  const [pageCount, setPageCount] = useState(0);
  const [pageNumber, setPageNumber] = useState(initialPage);
  const [viewport, setViewport] = useState({ width: 0, height: 0, scale: 1 });
  const [drag, setDrag] = useState<{ x: number; y: number; currentX: number; currentY: number } | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");

  useEffect(() => {
    if (!canvas) return;
    let cancelled = false;
    setLoading(true);
    setLoadError("");
    const loadingTask = getDocument({ url: `/api/files/${fileId}/pdf` });
    void loadingTask.promise.then(async (document) => {
      if (cancelled) { await loadingTask.destroy(); return; }
      setPageCount(document.numPages);
      if (pageNumber > document.numPages) {
        setPageNumber(1);
        await loadingTask.destroy();
        return;
      }
      const page = await document.getPage(pageNumber);
      const base = page.getViewport({ scale: 1 });
      const scale = Math.min(1.15, 850 / base.width);
      const view = page.getViewport({ scale });
      const context = canvas.getContext("2d");
      if (!context) return;
      canvas.width = Math.ceil(view.width);
      canvas.height = Math.ceil(view.height);
      canvas.style.width = `${view.width}px`;
      canvas.style.height = `${view.height}px`;
      setViewport({ width: view.width, height: view.height, scale });
      await page.render({ canvas, canvasContext: context, viewport: view }).promise;
      if (cancelled) return;
      setLoading(false);
      await loadingTask.destroy();
    }).catch((error: Error) => { if (!cancelled) { setLoadError(error.message); setLoading(false); } });
    return () => { cancelled = true; void loadingTask.destroy(); };
  }, [canvas, fileId, pageNumber]);

  const currentRegions = regions.filter((region) => region.page === pageNumber);
  const pointerPosition = (event: ReactPointerEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    return { x: (event.clientX - rect.left) * viewport.width / rect.width, y: (event.clientY - rect.top) * viewport.height / rect.height };
  };
  const startDraw = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (readOnly || !viewport.width) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    const point = pointerPosition(event);
    setDrag({ ...point, currentX: point.x, currentY: point.y });
  };
  const moveDraw = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (readOnly || !drag) return;
    const point = pointerPosition(event);
    setDrag({ ...drag, currentX: point.x, currentY: point.y });
  };
  const endDraw = () => {
    if (!drag) return;
    const x0 = Math.min(drag.x, drag.currentX) / viewport.scale;
    const x1 = Math.max(drag.x, drag.currentX) / viewport.scale;
    const top = Math.min(drag.y, drag.currentY) / viewport.scale;
    const bottom = Math.max(drag.y, drag.currentY) / viewport.scale;
    if (x1 - x0 > 8 && bottom - top > 8) onChange([...regions, { page: pageNumber, bbox: { x0, top, x1, bottom } }]);
    setDrag(null);
  };
  const removeRegion = (index: number) => {
    const item = currentRegions[index];
    onChange(regions.filter((region) => region !== item));
  };

  return <div className={`pdf-editor ${readOnly ? "read-only" : ""}`}>
    <div className="pdf-toolbar"><span>{readOnly ? "The question region is highlighted on the original page." : `Draw a rectangle around the ${label.toLowerCase()}.`}</span><div className="page-controls"><button disabled={pageNumber <= 1} onClick={() => setPageNumber((value) => value - 1)}>‹</button><span>Page {pageNumber}{pageCount ? ` of ${pageCount}` : ""}</span><button disabled={pageNumber >= pageCount} onClick={() => setPageNumber((value) => value + 1)}>›</button></div></div>
    <div className="pdf-canvas-wrap">
      {(loading || loadError) && <div className="canvas-loading">{loadError || "Loading source PDF…"}</div>}
      <canvas ref={setCanvas} />
      {viewport.width > 0 && <svg className="region-overlay" viewBox={`0 0 ${viewport.width} ${viewport.height}`} style={{ width: viewport.width, height: viewport.height }} onPointerDown={startDraw} onPointerMove={moveDraw} onPointerUp={endDraw} onPointerCancel={() => setDrag(null)} aria-label={`${label} selection canvas`}>
        {currentRegions.map((region, index) => <rect key={`${region.page}-${index}`} x={region.bbox.x0 * viewport.scale} y={region.bbox.top * viewport.scale} width={(region.bbox.x1 - region.bbox.x0) * viewport.scale} height={(region.bbox.bottom - region.bbox.top) * viewport.scale} className="region-rect" />)}
        {drag && <rect x={Math.min(drag.x, drag.currentX)} y={Math.min(drag.y, drag.currentY)} width={Math.abs(drag.currentX - drag.x)} height={Math.abs(drag.currentY - drag.y)} className="region-rect drawing" />}
      </svg>}
    </div>
    <div className="region-footer"><span>{readOnly ? `${currentRegions.length} highlighted region${currentRegions.length === 1 ? "" : "s"} on this page` : `${regions.length} selected region${regions.length === 1 ? "" : "s"} across pages`}</span>
      {!readOnly && currentRegions.length > 0 && <div className="region-chips">{currentRegions.map((region, index) => <button key={`${index}`} onClick={() => removeRegion(index)}>Page {region.page} region {index + 1} ×</button>)}</div>}
    </div>
  </div>;
}

function QuestionRegionPreview({ question, region, index, kind = "question" }: { question: Question; region: Region; index: number; kind?: "question" | "solution" }) {
  const [failed, setFailed] = useState(false);
  const width = region.bbox.x1 - region.bbox.x0;
  const height = region.bbox.bottom - region.bbox.top;
  return <figure className="question-region-preview">
    <figcaption>{kind === "solution" ? "Markscheme" : "Original PDF"} · page {region.page} · region {index + 1}</figcaption>
    {failed
      ? <div className="preview-error" role="alert">Could not load this question region. <a href={`/api/files/${question.question_file_id}/pdf#page=${region.page}`} target="_blank" rel="noreferrer">Open the original PDF</a>.</div>
      : <img
          src={`/api/questions/${question.id}/preview?segment=${index}&kind=${kind}`}
          alt={`Original question ${question.question_number}, page ${region.page}, region ${index + 1}. Mathematics and diagrams are shown as in the source PDF.`}
          loading="lazy"
          decoding="async"
          style={{ aspectRatio: `${width} / ${height}` }}
          onError={() => setFailed(true)}
        />}
  </figure>;
}

function ExpandablePreview({ question }: { question: Question }) {
  const [expanded, setExpanded] = useState(false);
  if (question.question_segments.length === 0) return <p>No PDF regions available. Open the source PDF to view this question.</p>;
  const hasMore = question.question_segments.length > 1 || question.question_segments.some((region) => region.bbox.bottom - region.bbox.top > 150);
  return <>
    <div className={expanded ? "preview-body" : "preview-body collapsed"}>
      {question.question_segments.map((region, index) => <QuestionRegionPreview key={`${question.id}-${index}`} question={question} region={region} index={index} />)}
    </div>
    {hasMore && <button className="secondary-button show-all-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? "Show less" : "Show all"}</button>}
  </>;
}

function SolutionPreview({ question, onEdit }: { question: Question; onEdit: () => void }) {
  const [open, setOpen] = useState(false);
  return <div className="solution-preview">
    <button className="secondary-button show-all-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide markscheme" : "Show markscheme"}</button>
    {open && <>
      {question.solution_segments.map((region, index) => <QuestionRegionPreview key={`${question.id}-s${index}`} question={question} region={region} index={index} kind="solution" />)}
      <button className="source-link" onClick={onEdit}>Edit solution region</button>
    </>}
  </div>;
}

function SearchResults({
  results,
  selectedIds,
  exams,
  yearFilter,
  examFilter,
  solutionFilter,
  includeUnreviewed,
  onIncludeUnreviewed,
  sortOrder,
  onSortOrder,
  onYearFilter,
  onExamFilter,
  onSolutionFilter,
  onSearch,
  onSelect,
  onExport,
  onViewSource,
  onEdit,
  onApprove,
}: {
  results: Question[];
  selectedIds: number[];
  exams: Exam[];
  yearFilter: string;
  examFilter: string;
  solutionFilter: string;
  includeUnreviewed: boolean;
  onIncludeUnreviewed: (value: boolean) => void;
  sortOrder: string;
  onSortOrder: (value: string) => void;
  onYearFilter: (value: string) => void;
  onExamFilter: (value: string) => void;
  onSolutionFilter: (value: string) => void;
  onSearch: () => void;
  onSelect: (id: number) => void;
  onExport: () => void;
  onViewSource: (question: Question) => void;
  onEdit: (question: Question, document?: "question" | "solution") => void;
  onApprove: (question: Question) => void;
}) {
  const years = [...new Set(exams.map((exam) => exam.year))].sort((a, b) => b - a);
  return <div className="page-content">
    <div className="breadcrumb">Search <b> / </b> Question bank</div>
    <div className="results-heading"><div><p className="eyebrow">QUESTION BANK</p><h1>Search results</h1><p>{results.length} question{results.length === 1 ? "" : "s"} found</p></div><button className="primary-button" disabled={!selectedIds.length} onClick={onExport}>Export selected ({selectedIds.length}) <span>→</span></button></div>
    <div className="search-filters">
      <label>Year<select value={yearFilter} onChange={(event) => onYearFilter(event.target.value)}><option value="">All years</option>{years.map((year) => <option value={year} key={year}>{year}</option>)}</select></label>
      <label>Exam paper<select value={examFilter} onChange={(event) => onExamFilter(event.target.value)}><option value="">All papers</option>{exams.map((exam) => <option value={exam.id} key={exam.id}>{exam.year} · {exam.month} {exam.paper_name} · {exam.timezone}</option>)}</select></label>
      <label>Markscheme<select value={solutionFilter} onChange={(event) => onSolutionFilter(event.target.value)}><option value="">Any</option><option value="true">Available</option><option value="false">Missing</option></select></label>
      <label className="unreviewed-filter"><input type="checkbox" checked={includeUnreviewed} onChange={(event) => onIncludeUnreviewed(event.target.checked)} /> Include unreviewed questions</label>
      <label>Sort by<select value={sortOrder} onChange={(event) => onSortOrder(event.target.value)}><option value="date_desc">Exam date: newest first</option><option value="date_asc">Exam date: oldest first</option><option value="relevance">Relevance</option></select></label>
      <button className="secondary-button" onClick={onSearch}>Apply filters</button>
    </div>
    {results.length === 0 ? <div className="empty-panel"><span>⌕</span><h3>No matching questions</h3><p>Try another phrase, or enable Include unreviewed questions and click Apply filters.</p></div> : <div className="result-list">{results.map((question) => <article key={question.id} className="result-card">
      <label className="result-select"><input type="checkbox" aria-label={`Select question ${question.question_number} for export`} checked={selectedIds.includes(question.id)} onChange={() => onSelect(question.id)} /><span /></label>
      <div className="result-main">
        <div className="result-metadata">{question.year} · {question.timezone} · {question.paper_name} · {question.month}</div>
        <h3>Question {question.question_number} <span className={`status-badge ${question.status === "approved" ? "approved" : "review"}`}>{question.status === "approved" ? "Approved" : "Needs review"}</span></h3>
        <ExpandablePreview question={question} />
        {question.has_solution && question.solution_segments.length > 0 && <SolutionPreview question={question} onEdit={() => onEdit(question, "solution")} />}
        <div className="result-footer"><button className="source-link" onClick={() => onViewSource(question)}>View source with highlighted region ↗</button><button className="source-link" onClick={() => onEdit(question)}>{question.status === "approved" ? "Edit region" : "Edit region & approve"}</button>{question.status !== "approved" && <button className="source-link" onClick={() => onApprove(question)}>Approve now</button>}<span className={`solution-tag ${question.has_solution ? "matched" : "missing"}`}>{question.has_solution ? "Markscheme included" : "No markscheme"}</span></div>
      </div>
    </article>)}</div>}
  </div>;
}

function SourceModal({ question, onClose }: { question: Question; onClose: () => void }) {
  const initialPage = question.question_segments[0]?.page ?? 1;
  return <div className="source-modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="source-modal" role="dialog" aria-modal="true" aria-labelledby="source-modal-title">
      <header><div><p className="eyebrow">SOURCE PDF · {question.year} {question.timezone} {question.paper_name}</p><h2 id="source-modal-title">Question {question.question_number}</h2></div><button className="modal-close" aria-label="Close source preview" onClick={onClose}>×</button></header>
      <PdfRegionEditor fileId={question.question_file_id} regions={question.question_segments} onChange={() => undefined} label="Question region" readOnly initialPage={initialPage} />
      <a className="source-open-link" href={`/api/files/${question.question_file_id}/pdf#page=${initialPage}`} target="_blank" rel="noreferrer">Open original PDF in a new tab ↗</a>
    </section>
  </div>;
}

function Welcome() {
  return <div className="welcome">
    <div className="welcome-art"><span>∫</span><span>π</span><span>∑</span><span>√</span><div className="art-card"><b>Q</b><div /><div /><div /></div></div>
    <p className="eyebrow">YOUR STUDY LIBRARY</p><h1>A better way to<br />work through past papers.</h1><p className="welcome-copy">Add exam papers, check extracted question boundaries, and build a searchable collection you control.</p>
    <div className="welcome-steps"><div><b>01</b><span>Upload PDFs</span></div><div><b>02</b><span>Review matches</span></div><div><b>03</b><span>Search & export</span></div></div>
  </div>;
}

export default App;
