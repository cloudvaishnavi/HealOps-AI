"""Local identity, atomic log checkpoints and bounded delivery queue."""

import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr

from .protocol import MAX_BATCH_BYTES, MAX_BATCH_EVENTS, Id, Observation, WireModel


class Identity(WireModel):
    agent_id: Id
    host_id: Id
    backend: str
    access_token: SecretStr


def default_state() -> Path:
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "HealOps" / "Agent"
    return Path.home() / ".local" / "state" / "healops-agent"


def private_permissions(path: Path, *, directory: bool = False) -> None:
    if os.name != "nt":
        path.chmod(0o700 if directory else 0o600)
        return
    import ntsecuritycon
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    flags = 3 if directory else 0  # Object and container inheritance for state files.
    acl = win32security.ACL()
    for account in (sid, win32security.ConvertStringSidToSid("S-1-5-18")):
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, account)
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, acl, None,
    )


def prepare_state(path: Path) -> Path:
    path = path.absolute()
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Use a dedicated state directory without filesystem redirects")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in path.iterdir():
        if (
            entry.name not in {"identity.bin", "spool.sqlite3", "spool.sqlite3-journal", "agent.lock"}
            and not entry.name.startswith(".identity-")
        ) or entry.is_symlink() or not entry.is_file():
            raise ValueError("State directory contains unrelated files")
    private_permissions(path, directory=True)
    return path


@contextmanager
def state_lock(path: Path):
    with (path / "agent.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    # The OS releases the lock when the file descriptor closes.


def write_identity(path: Path, agent_id: str, backend: str, token: str) -> Identity:
    identity = Identity(agent_id=agent_id, host_id=uuid4().hex, backend=backend, access_token=token)
    payload = json.dumps(identity.model_dump(exclude={"access_token"}) | {"access_token": token}).encode()
    if os.name == "nt":
        import win32crypt
        payload = win32crypt.CryptProtectData(payload, "HealOps Agent", None, None, None, 1)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path, prefix=".identity-", delete=False) as stream:
            pending = Path(stream.name)
            private_permissions(pending)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path / "identity.bin")
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return identity


def read_identity(path: Path, backend: str) -> Identity:
    payload = (path / "identity.bin").read_bytes()
    if os.name == "nt":
        import win32crypt
        _, payload = win32crypt.CryptUnprotectData(payload, None, None, None, 1)
    identity = Identity.model_validate_json(payload)
    if identity.backend != backend:
        raise ValueError("Enrollment is bound to a different backend origin")
    return identity


class Spool:
    def __init__(self, directory: Path, max_events: int, max_bytes: int):
        self.db = sqlite3.connect(directory / "spool.sqlite3")
        self.max_events = max_events
        self.max_bytes = max_bytes
        self.db.executescript("""
            PRAGMA auto_vacuum = FULL;
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL,
                app TEXT NOT NULL, payload TEXT NOT NULL, size INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_app_seq ON events(app, seq);
            CREATE TABLE IF NOT EXISTS cursors (source TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS stats (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS executed_jobs (
                job_id TEXT PRIMARY KEY, status TEXT NOT NULL, recorded_at TEXT NOT NULL
            );
            INSERT OR IGNORE INTO stats VALUES ('dropped', 0);
        """)
        private_permissions(directory / "spool.sqlite3")
        with self.db:
            self.trim()

    def close(self) -> None:
        self.db.close()

    def trim(self) -> None:
        count, size = self.db.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM events").fetchone()
        dropped = 0
        if count > self.max_events or size > self.max_bytes:
            for seq, length in self.db.execute("SELECT seq, size FROM events ORDER BY seq").fetchall():
                self.db.execute("DELETE FROM events WHERE seq = ?", (seq,))
                count -= 1
                size -= length
                dropped += 1
                if count <= self.max_events and size <= self.max_bytes:
                    break
        if dropped:
            self.db.execute("UPDATE stats SET value = value + ? WHERE key = 'dropped'", (dropped,))

    def enqueue(self, app: str, events: list[Observation], checkpoint: tuple[str, dict] | None = None) -> None:
        encoded = [(event.event_id, event.model_dump_json()) for event in events]
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO events(event_id, app, payload, size) VALUES (?, ?, ?, ?)",
                [(identifier, app, payload, len(payload.encode())) for identifier, payload in encoded],
            )
            if checkpoint:
                key, value = checkpoint
                self.db.execute(
                    "INSERT INTO cursors VALUES (?, ?) ON CONFLICT(source) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(value)),
                )
            self.trim()

    def retain_cursors(self, keys: set[str]) -> None:
        with self.db:
            for (key,) in self.db.execute("SELECT source FROM cursors").fetchall():
                if key not in keys:
                    self.db.execute("DELETE FROM cursors WHERE source = ?", (key,))

    def cursor(self, key: str) -> dict | None:
        row = self.db.execute("SELECT value FROM cursors WHERE source=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def next_batch(self) -> tuple[str, list[str], bytes] | None:
        first = self.db.execute("SELECT app FROM events ORDER BY seq LIMIT 1").fetchone()
        if first is None:
            return None
        app = first[0]
        ids, chunks, size = [], [], 128
        for identifier, payload, length in self.db.execute(
            "SELECT event_id, payload, size FROM events WHERE app=? ORDER BY seq LIMIT ?", (app, MAX_BATCH_EVENTS)
        ):
            if size + length + 1 > MAX_BATCH_BYTES:
                break
            ids.append(identifier)
            chunks.append(payload)
            size += length + 1
        payload = '{"schema_version":1,"application_id":"' + app + '","events":[' + ",".join(chunks) + "]}"
        return app, ids, payload.encode()

    def acknowledge(self, ids: list[str], *, rejected: bool = False) -> None:
        with self.db:
            removed = self.db.executemany("DELETE FROM events WHERE event_id=?", [(item,) for item in ids]).rowcount
            if rejected:
                self.db.execute("UPDATE stats SET value = value + ? WHERE key = 'dropped'", (removed,))

    def status(self) -> dict:
        count, size = self.db.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM events").fetchone()
        dropped = self.db.execute("SELECT value FROM stats WHERE key='dropped'").fetchone()[0]
        return {"queued_events": count, "queued_bytes": size, "dropped_events": dropped}

    def has_executed_job(self, job_id: str) -> bool:
        row = self.db.execute("SELECT 1 FROM executed_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return row is not None

    def record_executed_job(self, job_id: str, status: str, recorded_at: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO executed_jobs(job_id, status, recorded_at) VALUES (?, ?, ?)",
                (job_id, status, recorded_at),
            )
