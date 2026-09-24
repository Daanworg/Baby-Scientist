"""Settings and data-folder handling for Prodigy."""
import copy
import json
import os
import sys
import threading

APP_NAME = "Prodigy"
VERSION = "1.0.0"


def data_dir() -> str:
    """Folder where settings, memory and sessions live (never inside the code folder)."""
    base = os.environ.get("PRODIGY_HOME")
    if not base:
        if sys.platform.startswith("win"):
            base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
        else:
            base = os.path.join(os.path.expanduser("~"), ".prodigy")
    os.makedirs(base, exist_ok=True)
    return base


# Each role has a chain of models. If a model is rate-limited on every key, or no
# longer exists, the next model in the chain is used. "Detect models" in the app
# fills these from what your keys can actually use.
DEFAULT_SETTINGS = {
    "api_keys": [],
    "api_base": "https://generativelanguage.googleapis.com/v1beta",
    "models": {
        "planner": ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"],
        "search": ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-flash-lite"],
        "analyzer": ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"],
        "consolidator": ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"],
        "creator": ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"],
        "lite": ["gemini-2.5-flash-lite", "gemini-2.0-flash-lite", "gemini-2.5-flash"],
    },
    "embedding_model": "gemini-embedding-001",
    "embedding_dim": 768,
    "temperature": 0.3,
    "creator_temperature": 0.25,
    "max_output_tokens": 16384,
    "default_max_cycles": 6,
    "research_cycles_before_create": 1,
    "ingest_threshold": 0.75,
    "rag_top_k": {"planner_context": 30, "planner_candidate": 12, "analyzer": 15, "creator": 20},
    "rag_chars": 1500,
    "max_quota_wait_seconds": 120,
    "resolve_source_urls": True,
    "port": 8765,
}


def _merge(defaults, loaded):
    out = copy.deepcopy(defaults)
    for k, v in (loaded or {}).items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings:
    def __init__(self, path: str = None):
        self.path = path or os.path.join(data_dir(), "settings.json")
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self):
        data = {}
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        merged = _merge(DEFAULT_SETTINGS, data)
        env_base = os.environ.get("PRODIGY_API_BASE")
        if env_base:
            merged["api_base"] = env_base
        return merged

    def get(self, key, default=None):
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def all(self):
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, changes: dict):
        with self._lock:
            self._data = _merge(self._data, changes)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, indent=2)
            os.replace(tmp, self.path)

    def keys(self):
        return [k.strip() for k in self.get("api_keys", []) if isinstance(k, str) and k.strip()]

    def model_chain(self, role: str):
        chains = self.get("models", {})
        chain = chains.get(role) or chains.get("analyzer") or []
        return [m.replace("models/", "").strip() for m in chain if isinstance(m, str) and m.strip()]
