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
TMS_WEBHOOK_SECRET = os.getenv("TMS_WEBHOOK_SECRET", "")
EVAL_ENABLED = os.getenv("EVAL_ENABLED", "true").lower() in {"1", "true", "yes"}
LLM_ENABLED = os.getenv("LLM_ENABLED", "false").lower() in {"1", "true", "yes"}
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "anthropic").lower()
LLM_API_KEY = os.getenv("LLM_API_KEY", "") or os.getenv("ANTHROPIC_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
LLM_MAX_CALLS_PER_CONV = int(os.getenv("LLM_MAX_CALLS_PER_CONV", "3"))
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-haiku-4-5")
OPS_PASSWORD = os.getenv("OPS_PASSWORD", "")
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
COST_PER_MESSAGE_INR = float(os.getenv("COST_PER_MESSAGE_INR", "0.35"))
COST_PER_LLM_CALL_INR = float(os.getenv("COST_PER_LLM_CALL_INR", "0.08"))
VOICE_CALL_WEBHOOK_URL = os.getenv("VOICE_CALL_WEBHOOK_URL", "")
