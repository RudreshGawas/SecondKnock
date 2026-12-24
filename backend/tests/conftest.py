import os
import tempfile
from pathlib import Path

_test_data = tempfile.TemporaryDirectory(prefix="ndr-rescue-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_test_data.name) / 'test.db'}"


def pytest_sessionfinish(session, exitstatus):
    from app.db import engine

    engine.dispose()
    _test_data.cleanup()
