"""Wait for a condition in a test: a headless run is polled until what the test waited for is there."""
from __future__ import annotations

import time


def wait_until(cond, timeout=20.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")
