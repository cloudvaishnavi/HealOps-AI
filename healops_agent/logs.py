"""Bounded cursors for exact log paths, including a retiring rotated handle."""

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .config import LogSource
from .protocol import LogEvent
from .redaction import WITHHELD, redact
from .state import Spool

MAX_LINE = 4096
OPEN_REPARSE_POINT = 0x00200000  # Win32 FILE_FLAG_OPEN_REPARSE_POINT
REPARSE_ATTRIBUTE = 0x00000400  # Win32 FILE_ATTRIBUTE_REPARSE_POINT
SEVERITY = re.compile(r"(?i)\b(DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL|FATAL|TRACE)\b")
ISO_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)")
LEVELS = {"WARN": "WARNING", "FATAL": "CRITICAL", "TRACE": "DEBUG"}


def parse_line(line: bytes, source: LogSource) -> tuple[datetime, str, str, str]:
    text = line.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(text) if text.startswith("{") else None
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        original = parsed.get("message", parsed.get("msg", ""))
        level = parsed.get("severity", parsed.get("level", ""))
        date = parsed.get("observed_at", parsed.get("timestamp", parsed.get("time")))
        message = original if isinstance(original, str) else ""
        level = str(level) if isinstance(level, (str, int)) else ""
    else:
        prefix = ISO_PREFIX.match(text)
        date = prefix.group(1) if prefix else None
        remainder = text[prefix.end():].lstrip() if prefix else text
        match = SEVERITY.match(remainder.lstrip("["))
        level = match.group(1) if match else ""
        message = remainder.lstrip("[")[match.end():].lstrip("] :\t-") if match else remainder

    normalized = level.upper()
    if normalized.isdecimal():
        normalized = {"10": "DEBUG", "20": "INFO", "30": "WARNING", "40": "ERROR", "50": "CRITICAL"}.get(
            normalized, "UNKNOWN"
        )
    severity = LEVELS.get(normalized, normalized)
    if severity not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        severity = "UNKNOWN"
    timestamp, timestamp_source = datetime.now(UTC), "agent"
    if isinstance(date, str):
        try:
            candidate = datetime.fromisoformat(date)
            if candidate.tzinfo is not None:
                candidate = candidate.astimezone(UTC)
                # Keep an erroneous future timestamp from poisoning an entire ingestion batch.
                if candidate <= timestamp:
                    timestamp, timestamp_source = candidate, "log"
        except (ValueError, OverflowError):
            pass
    clean = redact(message)
    return timestamp, severity, clean if clean in source.approved_messages else WITHHELD, timestamp_source


def open_log(path: Path):
    if path.resolve() != path:
        raise OSError("Redirected log path")
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        return os.fdopen(fd, "rb")
    import msvcrt
    import pywintypes
    import win32con
    import win32file
    from stat import S_ISREG

    try:
        handle = win32file.CreateFile(
            str(path), win32con.GENERIC_READ,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
            None, win32con.OPEN_EXISTING, OPEN_REPARSE_POINT, None,
        )
    except pywintypes.error:
        raise OSError("Log file cannot be opened") from None
    try:
        flags = win32file.GetFileInformationByHandle(handle)[0]
        if flags & REPARSE_ATTRIBUTE:
            raise OSError("Redirected log file")
        fd = msvcrt.open_osfhandle(handle.Detach(), os.O_RDONLY | os.O_BINARY)
        stream = os.fdopen(fd, "rb")
        if not S_ISREG(os.fstat(stream.fileno()).st_mode):
            stream.close()
            raise OSError("Log path is not a regular file")
        return stream
    finally:
        handle.Close()


def file_key(info) -> str:
    return f"{info.st_dev}:{info.st_ino}"


def anchor(stream, offset: int) -> str:
    start = max(0, offset - 64)
    stream.seek(start)
    return hashlib.sha256(stream.read(offset - start)).hexdigest()


def source_key(app: str, source: LogSource) -> str:
    return hashlib.sha256(f"{app}\0{source.name}\0{source.path}".encode()).hexdigest()


class LogReader:
    def __init__(self, application_id: str, source: LogSource):
        self.application_id = application_id
        self.source = source
        self.key = source_key(application_id, source)
        self.handle = None

    def close(self):
        if self.handle:
            self.handle.close()
            self.handle = None

    def open(self):
        from stat import S_ISREG
        if not S_ISREG(self.source.path.stat().st_mode):
            raise OSError("Log path is not a regular file")
        self.handle = open_log(self.source.path)

    def read(self, spool: Spool, budget: int) -> None:
        if self.handle is None:
            self.open()
        info = os.fstat(self.handle.fileno())
        key = file_key(info)
        cursor = spool.cursor(self.key)
        first = cursor is None
        if first or cursor["file"] != key:
            offset = info.st_size if first and not self.source.start_at_beginning else 0
            cursor = {"file": key, "offset": offset, "epoch": uuid4().hex, "discard": False,
                      "anchor": anchor(self.handle, offset)}
            if offset:
                self.handle.seek(offset - 1)
                cursor["discard"] = self.handle.read(1) != b"\n"
        elif info.st_size < cursor["offset"] or anchor(self.handle, cursor["offset"]) != cursor["anchor"]:
            cursor = {"file": key, "offset": 0, "epoch": uuid4().hex, "discard": False, "anchor": ""}

        offset = cursor["offset"]
        self.handle.seek(offset)
        chunk = self.handle.read(budget)
        consumed = 0
        events = []
        while consumed < len(chunk):
            end = chunk.find(b"\n", consumed)
            if end < 0:
                if cursor["discard"] or len(chunk) - consumed > MAX_LINE:
                    cursor["discard"] = True
                    consumed = len(chunk)
                break
            line = chunk[consumed:end].rstrip(b"\r")
            if line and not cursor["discard"] and len(line) <= MAX_LINE:
                timestamp, severity, message, provenance = parse_line(line, self.source)
                identifier = uuid5(NAMESPACE_URL, f"{self.key}:{cursor['epoch']}:{offset + consumed}")
                events.append(LogEvent(
                    event_id=identifier.hex, observed_at=timestamp, service=self.source.service,
                    source=self.source.name, severity=severity, message=message, timestamp_source=provenance,
                ))
            cursor["discard"] = False
            consumed = end + 1
        cursor["offset"] = offset + consumed
        cursor["anchor"] = anchor(self.handle, cursor["offset"])
        spool.enqueue(self.application_id, events, (self.key, cursor))

        try:
            rotated = file_key(self.source.path.stat()) != key
        except OSError:
            rotated = False
        if rotated and offset + len(chunk) >= info.st_size:
            # Complete lines in a renamed file are drained before following the new file.
            self.close()
