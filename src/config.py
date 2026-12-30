"""Configuration settings for the Contract Redlining Agent."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PLAYBOOK_PATH = DATA_DIR / "playbook.json"
SAMPLE_CONTRACT_PATH = DATA_DIR / "sample_contract.txt"

# Model configuration: current free-tier-capable Gemini models
AVAILABLE_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
]
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

# Retry / rate-limit configuration for free tier
MAX_RETRIES = 4
INITIAL_BACKOFF_SEC = 2.0
MAX_BACKOFF_SEC = 32.0

# Placeholder for jurisdiction trap (never invent a jurisdiction)
JURISDICTION_PLACEHOLDER = "[CHOOSE_JURISDICTION]"


def _read_dotenv_key() -> str | None:
    """Read GEMINI_API_KEY or GOOGLE_API_KEY from .env if present."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return None
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            val = v.strip().strip('"').strip("'")
            if val:
                return val
    return None


def get_api_key() -> str | None:
    """Resolve Gemini API key from environment variables, .env, or Streamlit secrets."""
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if key:
        return key.strip()

    dotenv_key = _read_dotenv_key()
    if dotenv_key:
        return dotenv_key

    try:
        import streamlit as st

        if "GEMINI_API_KEY" in st.secrets:
            return str(st.secrets["GEMINI_API_KEY"]).strip()
        if "GOOGLE_API_KEY" in st.secrets:
            return str(st.secrets["GOOGLE_API_KEY"]).strip()
    except Exception:
        pass

    return None
