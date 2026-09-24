# Handover: Build "Prodigy" (local app version of Baby Scientist)

This file hands the work over to a new Claude Code session running on the user's
Windows PC. Read all of it before you start.

## 1. Who the user is and what they want

- The user is a full-time Quantity Surveyor (QS), not a programmer. They built
  **Baby Scientist** (`Baby.ipynb`) over about 3 months with the help of Gemini and Claude,
  before "deep research" features were common. It's their own idea and they're
  proud of it, so treat the design with respect.
- Use simple, clear English (it isn't their first language). Explain what you did in plain words.
- **Goal:** rebuild Baby Scientist as a local desktop app that:
  1. Keeps **every idea** of the original (nothing left out, see section 3).
  2. Fixes the bugs found in the review (section 4).
  3. Uses the **Gemini free tier with several API keys and several models** (no Google Cloud,
     which the user no longer has). Earlier multi-key/multi-model Gemini work is in
     the user's JSONL chat logs under `C:\Users\User\.claude\projects`. **Read those
     first** and reuse the approach that worked for them.
  4. Runs locally on their Windows PC and is **tested there**.
  5. Has a **desktop shortcut** (with an icon).
  6. The app name I picked is **Prodigy** (a child genius, matching "baby grows into scientist").
     The user can change it.
- **Git:** work on branch `claude/peaceful-noether-6224li` of `Daanworg/Baby-Scientist`.
  The user said they'll "update GitHub later", so **ask before pushing**, and don't open a PR unless asked.
  Don't change or delete the original `Baby.ipynb`.

## 2. Security warnings

- The JSONL files in `C:\Users\User\.claude\projects` probably contain **Gemini API keys in plain
  text**. Never copy keys into the repo, commits, logs or the handover. Keys belong only in the
  app's settings file in the user's data folder (`%LOCALAPPDATA%\Prodigy\settings.json`).
- The original notebook hard-codes the Google Cloud project ID `ofworks-459904` and bucket `faiss_buck`.
  They aren't secrets, but don't carry them into the new app.
- The server must listen on `127.0.0.1` only.

## 3. What the original does (every feature must survive)

The original is one big cell (about 3,240 lines) in `Baby.ipynb`. Main pieces:

| Feature | Original location (inside the cell) |
|---|---|
| Per-session **KnowledgeBase**: findings, pending/completed sub-queries, query dependencies + reasons, sources referenced, errors, creator plan, created artifacts; `to_dict`/`from_dict` | class `KnowledgeBase`, lines ~515-775 |
| **Global long-term memory** shared by all sessions (FAISS + doc store + id map, saved to GCS or local) | `SimpleFaissManager` ~778-981, `_load/_save_global_rag_stores` ~1048-1175 |
| **Two-phase planner (RAG-on-RAG)**. Phase 1: memory search on the known gaps, full query history, cycle awareness, draft 1-3 queries (empty list = research finished). Phase 2: separate memory search per draft, then one LLM call decides keep / refine / discard for each; falls back to the drafts on failure | `planner_agent_turn` ~1830-2130 |
| **Search Analyzer**: memory search + Google Search, then JSON with internal findings, web findings with relevance scores, overall synthesis, and new leads (new leads become pending queries) | `search_analyzer_agent_turn` ~2181-2307 |
| **Self-learning**: web findings with relevance >= 0.75 are saved into long-term memory | `_process_and_potentially_ingest_web_findings` ~1379-1441 |
| **Interim report** after every cycle | `_get_interim_consolidation` ~2310 |
| **Consolidator**: final report, streamed | `consolidator_agent_turn` ~2336 |
| **Creator agent**: (a) plans sub-tasks with RAG keywords per sub-task, then (b) builds one artifact per cycle (Mermaid / PlantUML / protocols / schemas) using memory search; exports a Markdown file and saves `.mmd`/`.puml` files | `creator_agent_turn` ~2391-2557, `_format_created_artifacts_to_markdown` ~2561 |
| Task routing: research vs "elaborate on blueprint" (creator), with the option "no new web searches" (0 research cycles) and otherwise 1 research cycle before the creator | `run_deep_research` ~2668-2881 |
| Cycle budget (default 6) shared by research and creation | same |
| **JSON self-correction** by a second LLM call when JSON is broken | `_attempt_json_self_correction_with_llm` ~1321 |
| Robust response parser (tags / fenced JSON / embedded JSON) | `parse_llm_response` ~458 |
| Sessions: list, load, continue, override the query (resets the creator state), **Fresh start** (wipe memory + sessions, with confirmation) | `main_colab_runner_async` ~2885, `list_previous_sessions` ~3162 |
| **Manual document ingestion** with LLM-suggested ID and summary, unique-ID handling | `main_colab_runner_async` ~2988-3117 |
| Research log + error log shown to the user | `_summarize_research_log_for_display` ~2612 |
| Embedding retries/backoff on quota errors | `_get_vertex_embeddings_batch` ~1654 |
| Prompts (planner, analyzer, consolidator, creator planner, creator executor) | lines ~174-454 |

## 4. Bugs found in the review (must be fixed)

1. **The gap-based memory search never runs** (line ~1861). The regex looks for
   `=== IDENTIFIED KNOWLEDGE GAPS OR LEADS FOR FURTHER INVESTIGATION ===`, but the real heading
   (line ~639) ends in `(Overall - unique, up to 8) ===`. Fix: compute the gaps directly from the
   data (e.g. `kb.identified_gaps()`) instead of parsing summary text.
2. **Web findings are saved to memory twice**: once in the Analyzer (~2299) and again in the run loop (~2779).
   The doc IDs contain a timestamp, so duplicates are never caught. Fix: save once and
   deduplicate by a content hash.
3. **`use_search_tool` isn't defined** in `search_analyzer_agent_turn` (~2286). It only works
   because `True or ...` short-circuits. When the model omits the field, it crashes and the analysis is lost.
4. **Memory can learn made-up content.** Web "sources" come from the model's own JSON, not from Google's
   grounding data, and the model grades itself (>= 0.75). Fix: use the search call's
   `groundingMetadata.groundingChunks` (real URL + title) and `groundingSupports` (the evidence
   text), make the analyzer refer to sources **by index**, drop invalid indices, and store only
   verified sources. Note: the search tool can't be combined with JSON mode, so do two calls:
   (a) grounded search returns prose and sources, (b) JSON-mode analysis.
5. **Retrieved memory is cut to 250 characters** (~968). The Creator asks for 80 snippets but
   gets only previews. Return fuller content (e.g. ~1500 characters) and lower top-k.
6. **Dead code** (~2131-2179): an old Custom Search block after a `return`, which references undefined
   `GOOGLE_SEARCH_API_KEY` and `build`. Remove it.
7. Design issues to fix:
   - The Creator starts only on hard-coded phrases ("elaborate on this architecture", "CIAL",
     ...) from one personal project (~2720). Replace with a mode picker (Auto / Research / Create /
     Research then Create), where Auto uses a small classifier LLM call and the old phrases are the fallback.
   - Embeddings are made one at a time with a 5 s sleep. Use `batchEmbedContents` (100 per call).
   - Two Google SDKs are mixed (`google.genai` + the old `google.generativeai`), and the model name is
     an old preview (`gemini-2.5-flash-preview-05-20`). Use the REST API directly or one SDK.
   - IndexFlatL2 on unnormalised vectors. Normalise the vectors and use cosine similarity.
   - When the app runs in "create only" mode on a new session, the creator planner gets an empty
     blueprint. Also give it the top memory hits for the task.

## 5. Design I planned (you may change it if the user's old JSONL work suggests better)

- **Language:** Python 3.10+, **standard library only** (numpy optional for speed). This keeps
  installation easy for a non-coder. No FAISS: use a SQLite table with float32 embedding blobs and
  cosine search in memory.
- **Gemini:** REST v1beta (`generativelanguage.googleapis.com`), header `x-goog-api-key`.
  - `models/{m}:generateContent`, `:streamGenerateContent?alt=sse`, `tools:[{"google_search":{}}]`,
    `generationConfig.responseMimeType="application/json"` + `responseSchema` (retry without the schema on a 400).
  - `models/gemini-embedding-001:batchEmbedContents` with `taskType` RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY and
    `outputDimensionality` 768.
  - `GET models` for a "Detect models" button (model names change; don't trust hard-coded names).
- **Multi-key / multi-model rotation:** cooldown per (key, model). On 429, read `RetryInfo.retryDelay`
  (use >= 1 h if the quota is per day), then try the next key, then the next model in the role's chain. A 401/403
  marks the key bad, and a 404 marks the model dead. Wait only when every pair is cooling (up to about 120 s), otherwise
  show a clear error. Roles: planner, search, analyzer, consolidator, creator, lite.
- **App shape:** a local web UI (`http://127.0.0.1:8765`) served by `http.server.ThreadingHTTPServer`,
  with the research job in a background thread, events polled by the page, and Stop and Quit buttons.
  UI parts: sessions sidebar, memory panel (add text/files, import the old Baby Scientist
  `local_fallback_document_store_v8.json`, fresh start), query box + mode + cycles, and tabs for
  Live activity / Report (Markdown + Mermaid rendering via CDN) / Knowledge (findings, queries,
  sources) / Artifacts / Errors, plus a Settings dialog (keys one per line, test keys, detect models, model
  chains, thresholds).
- **Data folder:** `%LOCALAPPDATA%\Prodigy` (`settings.json`, `memory.sqlite3`, `sessions\<id>\...`).
  Make the session JSON compatible with the original `KnowledgeBase.to_dict()` so old sessions can be imported.
- **Launcher:** `prodigy\launch.pyw`, which starts the server (or reuses a running one) and opens the browser.
  Under `pythonw`, send stdout/stderr to a log file.
- **Desktop shortcut:** `Install Prodigy.bat` + a PowerShell step. Find `pythonw.exe`, then create
  a `.lnk` on the real desktop (`[Environment]::GetFolderPath('Desktop')`, which handles OneDrive) and in the Start
  menu, with `prodigy.ico`.
- **Tests:** a mock Gemini HTTP server (generate, stream, embed, list models, grounding metadata,
  a forced 429 on one key) and an end-to-end test of research mode (2+ cycles) and create mode, checking:
  no duplicate memory docs, the gap search is used in cycle 2, sources are only real grounding URLs, and a report plus artifact
  files are produced. Then a real run with the user's keys.

## 6. What already exists on the branch

- `prodigy/app/config.py`: settings with defaults, the data folder, per-role model chains. Done.
- `prodigy/app/gemini.py`: REST client with key/model rotation, 429 cooldowns, JSON mode +
  schema fallback, grounded search, SSE streaming, batch embeddings, list models, test keys, and
  `suggest_chains()`. Written but **not tested yet**.
- Everything else is still to do: `memory.py`, `knowledge.py`, `prompts.py`, `engine.py`, `server.py`,
  `static/` UI, `launch.pyw`, the Windows installer + icon, tests, and a README.

## 7. Suggested order for the new session

1. Read the user's JSONL logs in `C:\Users\User\.claude\projects` for the multi-key Gemini setup that worked
   (without copying keys anywhere). Compare it with `gemini.py` and adjust.
2. Check that Python is installed (`py -3 --version`). If it isn't, help the user install it (python.org or `winget`).
3. Build the remaining modules, then run the mock tests.
4. Ask the user to paste their keys into Settings, then do a small real research run (2 cycles) and a
   create run.
5. Create the desktop shortcut and confirm with the user that it opens the app.
6. Explain the result simply, then ask before committing and pushing.
