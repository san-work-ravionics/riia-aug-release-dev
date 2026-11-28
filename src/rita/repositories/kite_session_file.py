"""File-backed repository for the daily Kite access session (F46 Phase 1, ADR-002).

Single owner of every filesystem access to the git-ignored session file named by
``settings.integrations.kite_session_file`` (project-root relative). Routes and services
never touch the path themselves.

Exemption note: project.md section 8 ("constructors take ``db: Session``") applies to the
SQLAlchemy repositories; a file-backed repository is constructed from a path instead
(precedent: ``FnoSampleFileRepo``).

File format (JSON): ``{"access_token": str, "saved_at": ISO-8601 +05:30, "login_date": "YYYY-MM-DD"}``.
Writes are atomic (temp file + ``os.replace``) with best-effort mode 600. The token is held as
``SecretStr`` and never logged; a corrupt file is reported without its content.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import structlog
from pydantic import SecretStr

from rita.config import _PROJECT_ROOT, get_settings

log = structlog.get_logger()

# Fixed offset (no tzdata dependency on Windows). India has no DST.
IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class KiteStoredSession:
    access_token: SecretStr = field(repr=False)
    saved_at: datetime          # timezone-aware, IST
    login_date: date            # IST calendar date of saved_at


class KiteSessionFileRepo:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    @classmethod
    def from_settings(cls) -> "KiteSessionFileRepo":
        p = Path(get_settings().integrations.kite_session_file)
        return cls(p if p.is_absolute() else _PROJECT_ROOT / p)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> Optional[KiteStoredSession]:
        """The stored session, or ``None`` when the file is missing, unreadable or corrupt."""
        try:
            if not self._path.is_file():
                return None
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("not an object")
            token = raw.get("access_token")
            if not isinstance(token, str) or not token.strip():
                raise ValueError("no access token")
            saved_at = datetime.fromisoformat(str(raw.get("saved_at")))
            if saved_at.tzinfo is None:
                saved_at = saved_at.replace(tzinfo=IST)
            saved_at = saved_at.astimezone(IST)
            return KiteStoredSession(
                access_token=SecretStr(token.strip()),
                saved_at=saved_at,
                login_date=saved_at.date(),
            )
        except (OSError, ValueError, TypeError) as exc:
            # json.JSONDecodeError is a ValueError. Never include file content.
            log.warning("kite.session_file_corrupt", file=self._path.name, error_type=type(exc).__name__)
            return None

    def save(self, access_token: str, saved_at: datetime) -> KiteStoredSession:
        """Atomically replace the session file. Raises ``OSError`` on write failure (the
        caller maps it to a login failure); the exception never carries the token."""
        if saved_at.tzinfo is None:
            saved_at = saved_at.replace(tzinfo=IST)
        saved_at = saved_at.astimezone(IST)
        payload = json.dumps({
            "access_token": access_token,
            "saved_at": saved_at.isoformat(),
            "login_date": saved_at.date().isoformat(),
        })
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            try:
                fh = os.fdopen(fd, "w", encoding="utf-8")
            except BaseException:
                os.close(fd)
                raise
            with fh:
                fh.write(payload)
            os.replace(tmp, self._path)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        try:
            os.chmod(self._path, 0o600)
        except OSError:
            pass  # best effort (Windows ignores most mode bits)
        log.info("kite.session_saved", file=self._path.name, login_date=saved_at.date().isoformat())
        return KiteStoredSession(SecretStr(access_token), saved_at, saved_at.date())

    def clear(self) -> None:
        """Remove the session file if present. Never raises."""
        try:
            self._path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("kite.session_clear_failed", file=self._path.name, error_type=type(exc).__name__)
