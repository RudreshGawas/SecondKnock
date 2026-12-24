import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

APP_ENV = os.getenv("APP_ENV", "development")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR / 'ndr_rescue.db'}")
TMS_BASE_URL = os.getenv("TMS_BASE_URL", "mock://tms").rstrip("/")
TMS_API_KEY = os.getenv("TMS_API_KEY", "")
EVAL_ENABLED = os.getenv("EVAL_ENABLED", "true").lower() in {"1", "true", "yes"}
OPS_PASSWORD = os.getenv("OPS_PASSWORD", "")
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
