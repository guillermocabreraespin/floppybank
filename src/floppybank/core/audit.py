"""Registro de auditoría: JSON Lines encadenado por hash, para detectar manipulaciones."""
from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("floppybank")


def default_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "floppybank"


class AuditLog:
    """Añade entradas con el hash de la anterior. Nunca reescribe las existentes."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_dir() / "audit.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last = self._read_last()

    def _read_last(self) -> str:
        if not self.path.exists():
            return ""
        last = ""
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    last = hashlib.sha256(line.encode()).hexdigest()
        return last

    def record(self, action: str, target: str = "", result: str = "ok", **details: Any) -> None:
        with self._lock:
            entry = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "user": getpass.getuser(),
                "action": action,
                "target": target,
                "result": result,
                "details": details,
                "prev": self._last,
            }
            line = json.dumps(entry, ensure_ascii=False, sort_keys=True, default=str)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._last = hashlib.sha256(line.encode()).hexdigest()
        log.info("%s %s -> %s", action, target, result)

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def verify_chain(self) -> tuple[bool, int]:
        """Comprueba la cadena. Devuelve ``(válida, línea del primer fallo o total)``."""
        prev = ""
        count = 0
        if not self.path.exists():
            return True, 0
        with open(self.path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                count += 1
                if json.loads(line).get("prev") != prev:
                    return False, count
                prev = hashlib.sha256(line.encode()).hexdigest()
        return True, count


def setup_logging(level: int = logging.INFO) -> Path:
    log_dir = default_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "floppybank.log"
    logger = logging.getLogger("floppybank")
    if not logger.handlers:
        h = logging.FileHandler(path, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(h)
        logger.setLevel(level)
    return path
