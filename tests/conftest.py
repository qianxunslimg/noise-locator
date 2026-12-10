"""Pytest bootstrap: isolate storage into a temp dir and expose the repo root."""

import os
import sys
import tempfile

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Redirect all persisted data (SQLite DB, event folders, calibration) to a
# unique temporary directory so tests never touch the real server/data/.
os.environ["NOISE_LOCATOR_DATA_DIR"] = tempfile.mkdtemp(prefix="noise_locator_test_")
