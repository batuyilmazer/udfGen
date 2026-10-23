"""Safe access to the parts of an OOXML (WordprocessingML) package."""
from __future__ import annotations

import io
import posixpath
import zipfile
import zlib
from typing import Dict, Optional

from lxml import etree

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "v": "urn:schemas-microsoft-com:vml",
    "o": "urn:schemas-microsoft-com:office:office",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
}
W = NS["w"]
R = NS["r"]

REL_OFFICE_DOCUMENT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
REL_STRICT_OFFICE_DOCUMENT = "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument"


def w(tag: str) -> str:
    return f"{{{W}}}{tag}"


def q(prefix: str, tag: str) -> str:
    return f"{{{NS[prefix]}}}{tag}"


WVAL = w("val")

MAX_PACKAGE_BYTES = 250 * 1024 * 1024  # total uncompressed size
MAX_PART_BYTES = 120 * 1024 * 1024
MAX_RATIO = 200  # compression ratio guard for big parts

_PARSER = etree.XMLParser(
    resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=False, load_dtd=False
)


class PackageError(Exception):
    """Raised for files that are not readable Word documents."""


class Package:
    def __init__(self, data: bytes):
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise PackageError(
                "Dosya eski Word (.doc) biçiminde ya da parola ile şifrelenmiş. "
                "Şifreli belgelerin şifresini kaldırıp tekrar deneyin."
            )
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise PackageError("Dosya geçerli bir Word (.docx) belgesi değil.") from exc
        total = 0
        self._names = {}
        for info in self.zip.infolist():
            total += info.file_size
            if info.file_size > MAX_PART_BYTES:
                raise PackageError("Belge içindeki bir bölüm çok büyük.")
            if info.compress_size and info.file_size > 10_000_000 and info.file_size / info.compress_size > MAX_RATIO:
                raise PackageError("Belge şüpheli derecede sıkıştırılmış (zip bombası).")
            self._names[info.filename.lstrip("/").lower()] = info.filename
        if total > MAX_PACKAGE_BYTES:
            raise PackageError("Belgenin açılmış boyutu çok büyük.")
        self._rels_cache: Dict[str, Dict[str, dict]] = {}
        self.main_part = self._find_main_part()

    # -- raw access ----------------------------------------------------------
    def has(self, name: str) -> bool:
        return name.lstrip("/").lower() in self._names

    def read(self, name: str) -> bytes:
        real = self._names.get(name.lstrip("/").lower())
        if real is None:
            raise KeyError(name)
        try:
            return self.zip.read(real)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
            raise PackageError("Belge bozuk ya da desteklenmeyen biçimde sıkıştırılmış.") from exc

    def xml(self, name: str) -> Optional[etree._Element]:
        if not name or not self.has(name):
            return None
        try:
            return etree.fromstring(self.read(name), _PARSER)
        except etree.XMLSyntaxError as exc:
            raise PackageError(f"Belge bozuk ({name}): {exc}") from exc

    # -- relationships -------------------------------------------------------
    def rels(self, part: str) -> Dict[str, dict]:
        if part in self._rels_cache:
            return self._rels_cache[part]
        base_dir = posixpath.dirname(part)
        rels_name = posixpath.join(base_dir, "_rels", posixpath.basename(part) + ".rels")
        result: Dict[str, dict] = {}
        root = self.xml(rels_name)
        if root is not None:
            for rel in root.iter(q("pr", "Relationship")):
                target = rel.get("Target", "")
                external = rel.get("TargetMode") == "External"
                if not external:
                    if target.startswith("/"):
                        target = target.lstrip("/")
                    else:
                        target = posixpath.normpath(posixpath.join(base_dir, target))
                result[rel.get("Id")] = {"type": rel.get("Type", ""), "target": target, "external": external}
        self._rels_cache[part] = result
        return result

    def related(self, part: str, type_suffix: str) -> Optional[str]:
        for rel in self.rels(part).values():
            if rel["type"].endswith("/" + type_suffix) and not rel["external"]:
                return rel["target"]
        return None

    def _find_main_part(self) -> str:
        for rel in self.rels("").values():
            if rel["type"] in (REL_OFFICE_DOCUMENT, REL_STRICT_OFFICE_DOCUMENT):
                return rel["target"]
        if self.has("word/document.xml"):
            return "word/document.xml"
        raise PackageError("Belgede ana içerik bulunamadı (word/document.xml).")
