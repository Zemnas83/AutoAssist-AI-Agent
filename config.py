"""Settings, read from a .env file (copy .env.example to .env to change them)."""
import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# "auto" = use LM Studio if it is running, otherwise mock mode.
# "llm"  = always use LM Studio.   "mock" = never call an LLM.
MODE = os.getenv("AUTOASSIST_MODE", "auto").lower()

LMSTUDIO_BASE_URL = os.getenv("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
LMSTUDIO_API_KEY = os.getenv("LMSTUDIO_API_KEY", "lm-studio")  # LM Studio ignores the key
# The "API Model Identifier" shown in LM Studio (Developer -> Local Server).
# Leave empty to use the first model LM Studio lists.
LMSTUDIO_MODEL = os.getenv("LMSTUDIO_MODEL", "qwen3.5-9b")

TEMPERATURE = float(os.getenv("TEMPERATURE", "0.2"))
MAX_TOKENS_ROUTING = int(os.getenv("MAX_TOKENS_ROUTING", "100"))
MAX_TOKENS_REPLY = int(os.getenv("MAX_TOKENS_REPLY", "300"))
MAX_TOKENS_MEMORY = int(os.getenv("MAX_TOKENS_MEMORY", "700"))
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "90"))
# Adds "/no_think" to prompts so Qwen3-style reasoning models answer quickly.
DISABLE_THINKING = os.getenv("DISABLE_THINKING", "true").lower() == "true"

# Pricing guardrails for the Inventory & Pricing Agent.
MAX_DISCOUNT_PCT = float(os.getenv("MAX_DISCOUNT_PCT", "5"))

DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "autoassist.db"))
DATA_DIR = os.path.join(BASE_DIR, "data")

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))

DEALERSHIP = "Riverbend Motors"
