from __future__ import annotations

from datetime import datetime


def log(stage: str, message: str) -> None:
    """Печатает однотипный лог с отметкой времени, чтобы шаги было проще читать в консоли."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] [{stage}] {message}", flush=True)

