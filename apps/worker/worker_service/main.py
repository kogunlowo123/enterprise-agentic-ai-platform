"""Worker entry point: ``python -m worker_service.main``."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
from types import FrameType

from orchestration.bootstrap import Platform, build_platform
from platform_config import get_settings
from telemetry import configure_logging, configure_tracing
from worker_service.consumers import WorkflowConsumer
from worker_service.jobs import expire_approvals, resume_decided_approvals

logger = logging.getLogger("worker_service.main")
MAINTENANCE_INTERVAL_SECONDS = 5.0
HEARTBEAT_FILE = os.environ.get("EAIP_WORKER_HEARTBEAT_FILE", "")


def _consume(platform: Platform, owner: str, stop: threading.Event) -> None:
    consumer = WorkflowConsumer(platform, owner=owner)
    poll = platform.settings.worker_poll_seconds
    while not stop.is_set():
        try:
            disposition = consumer.poll_once()
        except Exception:
            logger.exception("consumer loop error", extra={"owner": owner})
            disposition = "idle"
        if disposition in ("idle", "busy"):
            stop.wait(poll)


def _maintain(platform: Platform, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            expire_approvals(platform)
            resume_decided_approvals(platform)
            if HEARTBEAT_FILE:
                with open(HEARTBEAT_FILE, "w", encoding="utf-8") as handle:
                    handle.write(str(time.time()))
        except Exception:
            logger.exception("maintenance loop error")
        stop.wait(MAINTENANCE_INTERVAL_SECONDS)


def main() -> None:
    configure_logging()
    settings = get_settings()
    configure_tracing("agentic-worker", otlp_endpoint=settings.otel_exporter_otlp_endpoint)
    platform = build_platform(settings)
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        logger.info("shutdown requested", extra={"signal": signum})
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    base = f"{socket.gethostname()}-{os.getpid()}"
    threads = [
        threading.Thread(target=_consume, args=(platform, f"{base}-{index}", stop), name=f"consumer-{index}")
        for index in range(settings.worker_concurrency)
    ]
    threads.append(threading.Thread(target=_maintain, args=(platform, stop), name="maintenance"))
    for thread in threads:
        thread.start()
    logger.info("worker started", extra={"concurrency": settings.worker_concurrency})
    # In-flight tasks finish before exit; anything cut off is redelivered when its lease lapses.
    for thread in threads:
        thread.join()
    platform.close()
    logger.info("worker stopped")


if __name__ == "__main__":
    main()
