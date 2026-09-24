"""Gemini REST client with multi-key rotation and per-role model fallback.

Built for the free tier: every key/model pair has its own rate limit, so when one
pair hits a 429 we cool it down (using the delay Google sends back) and move on to
the next key, then the next model. Only when everything is cooling do we wait.
"""
import json
import threading
import time
import urllib.error
import urllib.request


class GeminiError(Exception):
    pass


class QuotaExhausted(GeminiError):
    pass


class Cancelled(Exception):
    pass


class ApiError(GeminiError):
    def __init__(self, status, message, payload=None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message or ""
        self.payload = payload or {}

    def retry_delay(self):
        for d in (self.payload.get("error", {}) or {}).get("details", []) or []:
            if isinstance(d, dict) and str(d.get("@type", "")).endswith("RetryInfo"):
                try:
                    return float(str(d.get("retryDelay", "")).rstrip("s"))
                except ValueError:
                    pass
        return None

    def is_daily_quota(self):
        return "PerDay" in json.dumps(self.payload) or "per day" in self.message.lower()


class _SkipModel(Exception):
    """This model can't do this particular request (e.g. no search tool support)."""


class GenResult:
    def __init__(self, text, model, grounding=None):
        self.text = text
        self.model = model
        self.grounding = grounding or {}


def _mask(key):
    return f"...{key[-4:]}" if key and len(key) > 4 else "key"


class GeminiClient:
    def __init__(self, settings, status_cb=None):
        self.settings = settings
        self.status_cb = status_cb or (lambda msg: None)
        self._lock = threading.Lock()
        self._cool = {}          # (key, model) -> unix time when usable again
        self._bad_keys = set()   # keys Google rejected as invalid
        self._dead_models = set()
        self._rr = 0

    # ---------- low level HTTP ----------
    def _url(self, path):
        return self.settings.get("api_base").rstrip("/") + "/" + path.lstrip("/")

    def _open(self, method, path, key, body=None, timeout=240):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self._url(path), data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("x-goog-api-key", key)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {}
            msg = (payload.get("error") or {}).get("message") or raw[:300]
            raise ApiError(e.code, msg, payload)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ApiError(0, f"Network error: {e}")

    def _json(self, method, path, key, body=None, timeout=240):
        with self._open(method, path, key, body, timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    # ---------- key / model rotation ----------
    def _pick_key(self, model, exclude):
        keys = self.settings.keys()
        now = time.time()
        with self._lock:
            n = len(keys)
            for i in range(n):
                k = keys[(self._rr + i) % n]
                if k in exclude or k in self._bad_keys:
                    continue
                if self._cool.get((k, model), 0) > now:
                    continue
                self._rr = (self._rr + i + 1) % max(n, 1)
                return k
        return None

    def _rotate(self, chain, attempt, cancel=None, label="request"):
        """Try attempt(model, key) across keys and models until one succeeds."""
        if not self.settings.keys():
            raise GeminiError("No Gemini API keys are set. Open Settings and paste at least one key.")
        last_err = None
        while True:
            models = [m for m in chain if m not in self._dead_models]
            if not models:
                raise GeminiError(f"None of the configured models work for this {label}. "
                                  f"Use 'Detect models' in Settings. Last error: {last_err}")
            for model in models:
                tried = set()
                transient = 0
                while True:
                    if cancel and cancel():
                        raise Cancelled()
                    key = self._pick_key(model, tried)
                    if key is None:
                        break
                    try:
                        return attempt(model, key)
                    except _SkipModel as e:
                        last_err = str(e)
                        break
                    except ApiError as e:
                        last_err = f"{model} ({_mask(key)}): {e}"
                        msg = e.message.lower()
                        if e.status == 429:
                            delay = e.retry_delay() or 60.0
                            if e.is_daily_quota():
                                delay = max(delay, 3600.0)
                            with self._lock:
                                self._cool[(key, model)] = time.time() + delay
                            self.status_cb(f"Rate limit on {model} with key {_mask(key)}; switching (cooldown {int(delay)}s).")
                            tried.add(key)
                        elif e.status in (401, 403) or "api key not valid" in msg or "api_key_invalid" in msg:
                            with self._lock:
                                self._bad_keys.add(key)
                            self.status_cb(f"Key {_mask(key)} was rejected by Google and will be skipped.")
                            tried.add(key)
                        elif e.status == 404 or (e.status == 400 and ("not found" in msg or "is not supported for" in msg)):
                            with self._lock:
                                self._dead_models.add(model)
                            self.status_cb(f"Model {model} is not available; trying the next model.")
                            break
                        elif e.status == 0 or e.status >= 500:
                            transient += 1
                            if transient > 3:
                                break
                            time.sleep(min(2 ** transient, 10))
                        else:
                            raise
            # Everything left is cooling down: wait for the earliest pair, if not too long.
            now = time.time()
            keys = [k for k in self.settings.keys() if k not in self._bad_keys]
            if not keys:
                raise GeminiError("All API keys were rejected by Google. Check them in Settings.")
            waits = [self._cool.get((k, m), 0) - now for k in keys for m in models]
            wait = min(waits) if waits else None
            if wait is None or wait <= 0:
                if last_err and ("Network error" in last_err or "HTTP 5" in last_err):
                    raise GeminiError(last_err)
                continue
            max_wait = float(self.settings.get("max_quota_wait_seconds", 120))
            if wait > max_wait:
                raise QuotaExhausted(f"All keys and models are rate-limited (next free in ~{int(wait)}s). "
                                     f"Add more keys or try again later. Last error: {last_err}")
            self.status_cb(f"All keys are busy; waiting {int(wait) + 1}s for the free-tier limit to reset...")
            end = time.time() + wait + 1
            while time.time() < end:
                if cancel and cancel():
                    raise Cancelled()
                time.sleep(0.5)

    # ---------- public API ----------
    def generate(self, role, system, user, schema=None, json_mode=False, search=False,
                 temperature=None, stream_cb=None, cancel=None):
        chain = self.settings.model_chain(role)
        temp = self.settings.get("temperature", 0.3) if temperature is None else temperature
        state = {"schema": schema}

        def attempt(model, key):
            body = {
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {
                    "temperature": temp,
                    "topP": 0.95,
                    "maxOutputTokens": int(self.settings.get("max_output_tokens", 16384)),
                },
            }
            if system:
                body["systemInstruction"] = {"parts": [{"text": system}]}
            if json_mode or state["schema"]:
                body["generationConfig"]["responseMimeType"] = "application/json"
                if state["schema"]:
                    body["generationConfig"]["responseSchema"] = state["schema"]
            if search:
                body["tools"] = [{"google_search": {}}]
            try:
                if stream_cb:
                    return self._stream(model, key, body, stream_cb, cancel)
                return self._parse(model, self._json("POST", f"models/{model}:generateContent", key, body))
            except ApiError as e:
                m = e.message.lower()
                if e.status == 400 and state["schema"] and "schema" in m:
                    state["schema"] = None  # model dislikes the schema: plain JSON mode instead
                    return attempt(model, key)
                if e.status == 400 and search and ("tool" in m or "search" in m or "grounding" in m):
                    raise _SkipModel(f"{model} does not support Google Search: {e.message}")
                raise

        return self._rotate(chain, attempt, cancel, label=role)

    def _parse(self, model, resp):
        cands = resp.get("candidates") or []
        if not cands:
            fb = resp.get("promptFeedback") or {}
            raise GeminiError(f"Gemini returned no answer (blocked: {fb.get('blockReason', 'unknown')}).")
        cand = cands[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        return GenResult(text, model, cand.get("groundingMetadata") or {})

    def _stream(self, model, key, body, stream_cb, cancel):
        chunks, grounding = [], {}
        with self._open("POST", f"models/{model}:streamGenerateContent?alt=sse", key, body) as r:
            for raw in r:
                if cancel and cancel():
                    raise Cancelled()
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    obj = json.loads(line[5:].strip())
                except ValueError:
                    continue
                for cand in obj.get("candidates") or []:
                    for p in (cand.get("content") or {}).get("parts") or []:
                        if p.get("text") and not p.get("thought"):
                            chunks.append(p["text"])
                            stream_cb(p["text"])
                    if cand.get("groundingMetadata"):
                        grounding = cand["groundingMetadata"]
        return GenResult("".join(chunks), model, grounding)

    def embed(self, texts, task_type, titles=None, cancel=None):
        """Embed texts in batches of 100. Returns a list of vectors (None where it failed)."""
        model = self.settings.get("embedding_model", "gemini-embedding-001").replace("models/", "")
        dim = int(self.settings.get("embedding_dim", 768))
        out = []
        for start in range(0, len(texts), 100):
            batch = texts[start:start + 100]
            bt = (titles or [None] * len(texts))[start:start + 100]
            reqs = []
            for t, title in zip(batch, bt):
                r = {"model": f"models/{model}", "content": {"parts": [{"text": t[:8000]}]},
                     "taskType": task_type, "outputDimensionality": dim}
                if title and task_type == "RETRIEVAL_DOCUMENT":
                    r["title"] = title[:200]
                reqs.append(r)

            def attempt(m, key, reqs=reqs):
                resp = self._json("POST", f"models/{m}:batchEmbedContents", key, {"requests": reqs})
                return [e.get("values") for e in resp.get("embeddings", [])]

            vecs = self._rotate([model], attempt, cancel, label="embedding")
            vecs = list(vecs) + [None] * (len(batch) - len(vecs))
            out.extend(vecs[:len(batch)])
        return out

    def list_models(self):
        keys = [k for k in self.settings.keys() if k not in self._bad_keys]
        if not keys:
            raise GeminiError("Add an API key first.")
        last = None
        for k in keys:
            try:
                resp = self._json("GET", "models?pageSize=1000", k, timeout=30)
                models = []
                for m in resp.get("models", []):
                    models.append({"name": m.get("name", "").replace("models/", ""),
                                   "display": m.get("displayName", ""),
                                   "methods": m.get("supportedGenerationMethods", [])})
                with self._lock:
                    self._dead_models.clear()
                return models
            except ApiError as e:
                last = e
        raise GeminiError(f"Could not list models: {last}")

    def test_keys(self):
        results = []
        for k in self.settings.keys():
            try:
                self._json("GET", "models?pageSize=1", k, timeout=20)
                results.append({"key": _mask(k), "ok": True, "message": "Working"})
                with self._lock:
                    self._bad_keys.discard(k)
            except ApiError as e:
                results.append({"key": _mask(k), "ok": False, "message": str(e)[:200]})
        return results

    def reset_state(self):
        with self._lock:
            self._cool.clear()
            self._bad_keys.clear()
            self._dead_models.clear()


def suggest_chains(models):
    """Build sensible per-role model chains from a detected model list."""
    gen = [m["name"] for m in models if "generateContent" in m.get("methods", [])]
    gen = [n for n in gen if n.startswith("gemini") and not any(
        bad in n for bad in ("embedding", "tts", "image", "audio", "live", "vision", "aqa", "robotics", "computer-use"))]

    def version(n):
        parts = n.split("-")
        try:
            return float(parts[1])
        except (IndexError, ValueError):
            return 0.0

    def rank(n, prefer_lite):
        lite = "lite" in n
        preview = "preview" in n or "exp" in n
        return (lite != prefer_lite, "pro" in n, preview, -version(n), n)

    main = sorted([n for n in gen if "flash" in n], key=lambda n: rank(n, False))
    lite = sorted([n for n in gen if "flash" in n], key=lambda n: rank(n, True))
    main = main[:4] or gen[:4]
    lite = lite[:4] or gen[:4]
    return {"planner": main, "search": main, "analyzer": main, "consolidator": main,
            "creator": main, "lite": lite}
