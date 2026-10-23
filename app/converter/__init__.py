"""Word → UYAP UDF conversion."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import List

from .docx_reader import read_docx
from .ooxml import PackageError
from .udf_writer import validate_udf, write_udf

__all__ = ["ConversionError", "ConversionResult", "convert_word", "SUPPORTED_EXTENSIONS"]

OOXML_EXTENSIONS = {".docx", ".docm", ".dotx", ".dotm"}
LEGACY_EXTENSIONS = {".doc", ".dot", ".rtf"}
SUPPORTED_EXTENSIONS = OOXML_EXTENSIONS | LEGACY_EXTENSIONS


class ConversionError(Exception):
    """User-facing conversion failure (message is shown to the user)."""


@dataclass
class ConversionResult:
    data: bytes
    warnings: List[str] = field(default_factory=list)


def soffice_path() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def legacy_to_docx(data: bytes, ext: str, timeout: int = 90) -> bytes:
    """Convert .doc/.rtf to .docx with headless LibreOffice (if installed)."""
    binary = soffice_path()
    if not binary:
        raise ConversionError("Eski Word (.doc) desteği bu sunucuda etkin değil. Lütfen belgeyi .docx olarak kaydedip yükleyin.")
    with tempfile.TemporaryDirectory(prefix="udfgen-") as tmp:
        src = os.path.join(tmp, "input" + ext)
        with open(src, "wb") as fh:
            fh.write(data)
        profile = "file://" + os.path.join(tmp, "profile")
        try:
            subprocess.run(
                [binary, f"-env:UserInstallation={profile}", "--headless", "--norestore", "--nologo",
                 "--convert-to", "docx:MS Word 2007 XML", "--outdir", tmp, src],
                check=True, timeout=timeout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise ConversionError("Eski Word belgesinin dönüştürülmesi zaman aşımına uğradı.") from exc
        except subprocess.CalledProcessError as exc:
            raise ConversionError("Eski Word belgesi okunamadı.") from exc
        out = os.path.join(tmp, "input.docx")
        if not os.path.exists(out):
            raise ConversionError("Eski Word belgesi okunamadı.")
        with open(out, "rb") as fh:
            return fh.read()


def convert_word(data: bytes, filename: str) -> ConversionResult:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ConversionError("Yalnızca Word belgeleri (.docx, .doc) desteklenmektedir.")
    warnings: List[str] = []
    if ext in LEGACY_EXTENSIONS:
        data = legacy_to_docx(data, ext)
        warnings.append("Eski biçimli belge önce .docx'e çevrildi; küçük biçim farkları olabilir.")
    try:
        doc = read_docx(data)
    except PackageError as exc:
        raise ConversionError(str(exc)) from exc
    udf = write_udf(doc)
    problem = validate_udf(udf)
    if problem:  # pragma: no cover - indicates a converter bug
        raise RuntimeError(f"internal UDF validation failed: {problem}")
    return ConversionResult(data=udf, warnings=warnings + doc.warnings)
