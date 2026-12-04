"""Upload safety (UJ-04, AC-04.1, AC-A1.2): type by content, size limits, safe unzip,
virus scan (ClamAV clamd INSTREAM when CLAMAV_HOST is set; a built-in EICAR check always)."""
from __future__ import annotations

import io
import os
import socket
import struct
import zipfile
from dataclasses import dataclass

EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
MAX_DEPTH, MAX_FILES, MAX_UNCOMPRESSED = 2, 200, 500 * 1024 * 1024


class UploadRejected(Exception):
    pass


@dataclass
class SafeFile:
    name: str
    data: bytes
    kind: str


def sniff(data: bytes, name: str = "") -> str:
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return "unknown"
        if "word/document.xml" in names:
            return "docx"
        if "xl/workbook.xml" in names:
            return "xlsx"
        return "zip"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if name.lower().endswith(".csv") and b"\x00" not in data[:4096]:
        return "csv"
    return "unknown"


def clamav_scan(data: bytes) -> str | None:
    """Returns a virus name, or None when clean / not configured."""
    if EICAR in data:
        return "Eicar-Test-Signature"
    host = os.getenv("CLAMAV_HOST")
    if not host:
        return None
    with socket.create_connection((host, int(os.getenv("CLAMAV_PORT", "3310"))), timeout=30) as s:
        s.sendall(b"zINSTREAM\0")
        for i in range(0, len(data), 8192):
            chunk = data[i:i + 8192]
            s.sendall(struct.pack("!L", len(chunk)) + chunk)
        s.sendall(struct.pack("!L", 0))
        reply = s.recv(4096).decode(errors="replace")
    return reply.split("FOUND")[0].split(":")[-1].strip() if "FOUND" in reply else None


ALLOWED = {"pdf", "docx", "xlsx", "png", "jpg", "zip", "csv"}


def check_files(files: list[tuple[str, bytes]], max_mb: int = 50, depth: int = 0, budget: list | None = None) -> list[SafeFile]:
    budget = budget if budget is not None else [0, 0]          # [file count, uncompressed bytes]
    out: list[SafeFile] = []
    for name, data in files:
        if len(data) > max_mb * 1024 * 1024:
            raise UploadRejected(f"{name}: larger than {max_mb} MB")
        kind = sniff(data, name)
        if kind not in ALLOWED:
            raise UploadRejected(f"{name}: file type not accepted (checked by content)")
        virus = clamav_scan(data)
        if virus:
            raise UploadRejected(f"{name}: blocked by virus scan ({virus})")
        if kind == "zip":
            if depth + 1 > MAX_DEPTH:
                raise UploadRejected(f"{name}: archives nested more than {MAX_DEPTH} deep")
            z = zipfile.ZipFile(io.BytesIO(data))
            inner = []
            for info in z.infolist():
                n = info.filename.replace("\\", "/")
                if n.startswith("/") or ".." in n.split("/") or ":" in n:      # checked for directory entries too (AC-A1.2)
                    raise UploadRejected(f"{name}: unsafe path in archive ({info.filename})")
                if info.is_dir():
                    continue
                budget[0] += 1
                budget[1] += info.file_size
                if budget[0] > MAX_FILES or budget[1] > MAX_UNCOMPRESSED:
                    raise UploadRejected(f"{name}: archive too large (max {MAX_FILES} files / 500 MB)")
                inner.append((n.split("/")[-1], z.read(info)))
            out += check_files(inner, max_mb, depth + 1, budget)
        else:
            out.append(SafeFile(name, data, kind))
    return out
