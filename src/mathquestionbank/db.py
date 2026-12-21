from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS exams (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    year INTEGER NOT NULL CHECK (year BETWEEN 1900 AND 2200),
    timezone TEXT NOT NULL CHECK (timezone IN ('TZ1', 'TZ2', 'TZ3')),
    paper_name TEXT NOT NULL CHECK (paper_name GLOB 'P[1-9]*'),
    month TEXT NOT NULL CHECK (month IN ('May', 'Nov')),
    theme INTEGER CHECK (theme BETWEEN 1 AND 5),
    processing_state TEXT NOT NULL DEFAULT 'uploaded'
        CHECK (processing_state IN ('uploaded', 'processed', 'needs_review', 'failed')),
    processing_error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('questions', 'solutions')),
    original_filename TEXT NOT NULL,
    stored_path TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL UNIQUE,
    page_count INTEGER NOT NULL CHECK (page_count > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (exam_id, role)
);

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    question_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    question_number INTEGER NOT NULL CHECK (question_number > 0),
    question_text TEXT NOT NULL DEFAULT '',
    question_segments TEXT NOT NULL DEFAULT '[]',
    solution_file_id TEXT REFERENCES files(id) ON DELETE SET NULL,
    solution_number INTEGER,
    solution_segments TEXT NOT NULL DEFAULT '[]',
    solution_state TEXT NOT NULL DEFAULT 'missing'
        CHECK (solution_state IN ('matched', 'missing', 'doubtful')),
    extraction_confidence REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'needs_review'
        CHECK (status IN ('needs_review', 'approved')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (question_file_id, question_number)
);

CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY,
    question_path TEXT NOT NULL,
    solution_path TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_exams_metadata ON exams(year, timezone, paper_name, month);
CREATE INDEX IF NOT EXISTS idx_files_exam_role ON files(exam_id, role);
CREATE INDEX IF NOT EXISTS idx_questions_exam_status ON questions(exam_id, status);
CREATE INDEX IF NOT EXISTS idx_questions_file_number ON questions(question_file_id, question_number);

CREATE VIRTUAL TABLE IF NOT EXISTS question_fts USING fts5(
    question_text,
    content='questions',
    content_rowid='id',
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS questions_ai AFTER INSERT ON questions BEGIN
    INSERT INTO question_fts(rowid, question_text) VALUES (new.id, new.question_text);
END;
CREATE TRIGGER IF NOT EXISTS questions_ad AFTER DELETE ON questions BEGIN
    INSERT INTO question_fts(question_fts, rowid, question_text) VALUES ('delete', old.id, old.question_text);
END;
CREATE TRIGGER IF NOT EXISTS questions_au AFTER UPDATE OF question_text ON questions BEGIN
    INSERT INTO question_fts(question_fts, rowid, question_text) VALUES ('delete', old.id, old.question_text);
    INSERT INTO question_fts(rowid, question_text) VALUES (new.id, new.question_text);
END;
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as connection:
            with connection:
                yield connection
