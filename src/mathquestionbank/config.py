from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


def default_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MathQuestionBank"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MathQuestionBank"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "mathquestionbank"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    max_upload_bytes: int = 100 * 1024 * 1024
    host: str = "127.0.0.1"
    port: int = 8000

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.environ.get("MATHQUESTIONBANK_DATA_DIR", default_data_dir())).expanduser()
        max_upload_bytes = int(os.environ.get("MATHQUESTIONBANK_MAX_UPLOAD_BYTES", 100 * 1024 * 1024))
        return cls(data_dir=data_dir, max_upload_bytes=max_upload_bytes)

    @property
    def database_path(self) -> Path:
        return self.data_dir / "mathquestionbank.sqlite3"

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "tmp"

    def prepare(self) -> None:
        for directory in (self.data_dir, self.originals_dir, self.exports_dir, self.temp_dir):
            directory.mkdir(parents=True, exist_ok=True)
