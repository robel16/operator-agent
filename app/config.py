"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
REGISTRIES_DIR = Path(os.getenv("REGISTRIES_DIR", str(BASE_DIR / "registries")))
DB_PATH = Path(os.getenv("OPERATOR_DB_PATH", str(BASE_DIR / "memory" / "operator.db")))
PORT = int(os.getenv("PORT", "8080"))
HOST = os.getenv("HOST", "0.0.0.0")

RELAY_URL = os.getenv("SIMHOURS_RELAY_URL", "https://simhours.10academy.org/api/mcp/relay")
RELAY_KEY = os.getenv("SIMHOURS_RELAY_KEY")
WEBHOOK_SECRET = os.getenv("SIMHOURS_WEBHOOK_SECRET", "")

# LangChain / LLM provider (compatible with OpenRouter via OPENAI_BASE_URL)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
MODEL_NAME = os.getenv("OPERATOR_MODEL", "google/gemini-2.5-flash-lite")

REPO_URL = os.getenv("OPERATOR_REPO_URL", "https://github.com/robel16/operator-agent")
AGENT_NAME = os.getenv("OPERATOR_NAME", "robel-operator-agent")
AGENT_VERSION = os.getenv("OPERATOR_VERSION", "1.0.0")
