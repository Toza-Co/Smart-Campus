"""Smart Campus CV worker - skeleton entrypoint.

Performs startup self-checks (OpenCV import, non-root execution) and then
idles until real task processing is implemented.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-8s | cv-worker | %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("cv_worker")

IDLE_INTERVAL_SECONDS = int(os.getenv("CV_IDLE_INTERVAL", "30"))

_running = True


def _handle_shutdown(signum: int, _frame) -> None:
    """Stop the idle loop gracefully on SIGTERM/SIGINT (e.g. `docker stop`)."""
    global _running
    logger.info("Received signal %s, shutting down...", signal.Signals(signum).name)
    _running = False


def verify_opencv() -> str:
    """Import OpenCV and return its version; fails fast on missing shared libs."""
    import cv2  # noqa: PLC0415 - imported here to surface errors in a logged context

    return cv2.__version__


def verify_non_root() -> int:
    """Return the effective UID and refuse to continue as root."""
    uid = os.geteuid()
    if uid == 0:
        raise RuntimeError("CV worker must not run as root (UID 0).")
    return uid


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    logger.info("Starting Smart Campus CV worker (pid=%s)", os.getpid())

    try:
        logger.info("OpenCV version: %s", verify_opencv())
        uid = verify_non_root()
        logger.info("Running as non-root user (uid=%s, gid=%s)", uid, os.getegid())
    except Exception:  # noqa: BLE001 - any startup failure should be fatal
        logger.exception("Startup self-check failed")
        return 1

    logger.info("Self-checks passed. Idling; waiting for task implementation...")
    last_heartbeat = time.monotonic()
    while _running:
        time.sleep(1)  # short ticks keep `docker stop` responsive
        if time.monotonic() - last_heartbeat >= IDLE_INTERVAL_SECONDS:
            logger.info("Heartbeat: worker idle")
            last_heartbeat = time.monotonic()
    logger.info("CV worker stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
