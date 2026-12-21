from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pikepdf
from fastapi import UploadFile

from .config import Settings


class UploadError(ValueError):
    pass


@dataclass(frozen=True)
class StoredPDF:
    original_filename: str
    sha256: str
    path: Path
    page_count: int
    created: bool


async def store_pdf_upload(upload: UploadFile, settings: Settings) -> StoredPDF:
    filename = Path(upload.filename or "upload.pdf").name
    if Path(filename).suffix.lower() != ".pdf":
        raise UploadError("Only PDF files can be uploaded.")

    digest = hashlib.sha256()
    size = 0
    signature = bytearray()
    fd, temp_name = tempfile.mkstemp(prefix="upload-", suffix=".pdf", dir=settings.temp_dir)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as target:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise UploadError(
                        f"PDF exceeds the configured {settings.max_upload_bytes // (1024 * 1024)} MB upload limit."
                    )
                if len(signature) < 1024:
                    signature.extend(chunk[: 1024 - len(signature)])
                digest.update(chunk)
                target.write(chunk)
        if size == 0 or b"%PDF-" not in signature:
            raise UploadError("The uploaded file is empty or is not a valid PDF.")

        try:
            with pikepdf.open(temp_path) as pdf:
                page_count = len(pdf.pages)
        except Exception as exc:
            raise UploadError(f"Could not read the uploaded PDF: {exc}") from exc
        if page_count < 1:
            raise UploadError("The PDF contains no pages.")

        file_hash = digest.hexdigest()
        destination = settings.originals_dir / file_hash[:2] / f"{file_hash}.pdf"
        destination.parent.mkdir(parents=True, exist_ok=True)
        created = not destination.exists()
        if created:
            os.replace(temp_path, destination)
        return StoredPDF(
            original_filename=filename,
            sha256=file_hash,
            path=destination,
            page_count=page_count,
            created=created,
        )
    finally:
        temp_path.unlink(missing_ok=True)
