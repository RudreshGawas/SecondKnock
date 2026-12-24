import os
import tempfile
from pathlib import Path

_test_data = tempfile.TemporaryDirectory(prefix="ndr-rescue-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_test_data.name) / 'test.db'}"
os.environ["APP_ENV"] = "development"
os.environ["EVAL_ENABLED"] = "true"
os.environ["TMS_BASE_URL"] = "mock://tms"
os.environ["TMS_API_KEY"] = ""
os.environ["TMS_WEBHOOK_SECRET"] = ""
os.environ["OPS_PASSWORD"] = ""


def pytest_sessionfinish(session, exitstatus):
    from app.db import engine

    engine.dispose()
    _test_data.cleanup()
