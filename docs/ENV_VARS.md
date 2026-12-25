# Environment Variables (auto-generated)

| Name | Default | Description |
| --- | --- | --- |
| `ALERT_ADMIN_USER_IDS` | `your_discord_user_id_here` | Comma-separated Discord user IDs authorized to use !alert |
| `ALERT_ENABLE` | `false` | Enable/disable the admin DM alert system |
| `ALERT_SESSION_TIMEOUT_S` | `1800` | Alert session timeout in seconds (30 minutes) |
| `ALLOW_REPLY_TO_BOT_WITHOUT_MENTION` | `—` | Configuration for allow reply to bot without mention. |
| `AMBIENT_REACT_CHANNELS` | `—` | Configuration for ambient react channels. |
| `AMBIENT_REACT_CHANNEL_COOLDOWN_S` | `—` | Configuration for ambient react channel cooldown s. |
| `AMBIENT_REACT_ENABLED` | `—` | Enable or disable ambient react. |
| `AMBIENT_REACT_GLOBAL_COOLDOWN_S` | `—` | Configuration for ambient react global cooldown s. |
| `AMBIENT_REACT_MIN_CHARS` | `—` | Configuration for ambient react min chars. |
| `AMBIENT_REACT_MIN_COUNT` | `—` | Configuration for ambient react min count. |
| `AMBIENT_REACT_MODE` | `pileon` | Configuration for ambient react mode. |
| `AMBIENT_REACT_PROBABILITY` | `0.03` | Configuration for ambient react probability. |
| `AMBIENT_REACT_QUIET_HOURS` | `—` | Configuration for ambient react quiet hours. |
| `AMBIENT_REACT_TIMEOUT_S` | `45` | Timeout for ambient react in seconds. |
| `AMBIENT_REPLY_CHANNELS` | `—` | Configuration for ambient reply channels. |
| `AMBIENT_REPLY_CHANNEL_COOLDOWN_S` | `—` | Configuration for ambient reply channel cooldown s. |
| `AMBIENT_REPLY_CONTEXT_MESSAGES` | `—` | Configuration for ambient reply context messages. |
| `AMBIENT_REPLY_ENABLED` | `—` | Enable or disable ambient reply. |
| `AMBIENT_REPLY_GLOBAL_COOLDOWN_S` | `—` | Configuration for ambient reply global cooldown s. |
| `AMBIENT_REPLY_MIN_CHARS` | `—` | Configuration for ambient reply min chars. |
| `AMBIENT_REPLY_PROBABILITY` | `0.002` | Configuration for ambient reply probability. |
| `AMBIENT_REPLY_QUIET_HOURS` | `—` | Configuration for ambient reply quiet hours. |
| `ANTHROPIC_API_KEY` | `—` | API setting for anthropic key. |
| `BOT_PREFIX` | `!` | What stands before a command's name. Commas between more than one: !,? |
| `BOT_REPLY_ALLOWLIST` | `—` | Configuration for bot reply allowlist. |
| `BOT_REPLY_ALLOWLIST_ENABLED` | `—` | Enable or disable bot reply allowlist. |
| `BOT_REPLY_MAX_PER_WINDOW` | `—` | Configuration for bot reply max per window. |
| `BOT_REPLY_WINDOW_S` | `—` | Configuration for bot reply window s. |
| `BOT_SPEAKS_ONLY_WHEN_SPOKEN_TO` | `—` | Configuration for bot speaks only when spoken to. |
| `CACHE_BACKEND` | `memory` | Configuration for cache backend. |
| `CACHE_DIR` | `.cache/router` | Directory for cache. |
| `CACHE_READABILITY_TTL_S` | `14400` | Configuration for cache readability ttl s. |
| `CACHE_SINGLE_FLIGHT_ENABLE` | `true` | Enable or disable cache single flight. |
| `CAMOFOX_ACCESS_KEY` | `—` | Configuration for camofox access key. |
| `CAMOFOX_URL` | `http://127.0.0.1:9377` | Self-hosted camofox browser (optional; Bearer key from its container env): |
| `CHANGE_NICKNAME` | `False` | Should the bot auto-update its nickname? |
| `CIRCUIT_COOLDOWN_S` | `60` | Configuration for circuit cooldown s. |
| `CIRCUIT_PROBE_WINDOW_S` | `0.5` | Configuration for circuit probe window s. |
| `CLOUDFLARE_ACCOUNT_ID` | `—` | Configuration for cloudflare account id. |
| `CLOUDFLARE_API_TOKEN` | `—` | API setting for cloudflare token. |
| `CLOUDFLARE_IMAGE_EDIT_MODEL` | `—` | Configuration for cloudflare image edit model. |
| `CLOUDFLARE_VISION_MODEL` | `—` | Configuration for cloudflare vision model. |
| `CONTEXT_DERIVED_MAX_CHARS_PER_NOTE` | `1500` | transcript cannot explode prompt size; identity + head/tail are preserved. |
| `CONTEXT_DERIVED_MAX_NOTES_PER_TURN` | `8` | Configuration for context derived max notes per turn. |
| `CONTEXT_IGNORE_BOT_CONTINUATION_CHUNKS` | `—` | Configuration for context ignore bot continuation chunks. |
| `CUSTOM_SEARCH_API_ENDPOINT` | `—` | API setting for custom search endpoint. |
| `CUSTOM_SEARCH_API_KEY` | `—` | API setting for custom search key. |
| `CUSTOM_SEARCH_HEADERS` | `—` | Configuration for custom search headers. |
| `CUSTOM_SEARCH_RESULT_PATHS` | `—` | Configuration for custom search result paths. |
| `CUSTOM_SEARCH_TIMEOUT_MS` | `8000` | Timeout for custom search in ms. |
| `DASHBOARD_ALLOW_EVERYONE_MENTIONS` | `—` | Configuration for dashboard allow everyone mentions. |
| `DASHBOARD_AUDIT_DB_PATH` | `./data/dashboard_audit.db` | Path to dashboard audit db. |
| `DASHBOARD_AUDIT_RETENTION_DAYS` | `180` | Configuration for dashboard audit retention days. |
| `DASHBOARD_AUTH_TOKEN` | `—` | REQUIRED when enabled — strong random string |
| `DASHBOARD_BACKFILL_DB_PATH` | `DEFAULT_BACKFILL_DB_PATH` | Path to dashboard backfill db. |
| `DASHBOARD_BACKFILL_ENABLED` | `—` | Enable or disable dashboard backfill. |
| `DASHBOARD_BACKFILL_MAX_CHANNELS_PER_RUN` | `—` | Configuration for dashboard backfill max channels per run. |
| `DASHBOARD_BACKFILL_MAX_MESSAGES_PER_CHANNEL` | `—` | Configuration for dashboard backfill max messages per channel. |
| `DASHBOARD_BACKFILL_SLEEP_MS` | `—` | Configuration for dashboard backfill sleep ms. |
| `DASHBOARD_DM_ARCHIVE_ENABLED` | `true` | Enable or disable dashboard dm archive. |
| `DASHBOARD_DM_RETENTION_DAYS` | `90` | Configuration for dashboard dm retention days. |
| `DASHBOARD_ENABLED` | `false` | Default: disabled. Bind to localhost. Requires explicit auth token. |
| `DASHBOARD_GUILD_ARCHIVE_ENABLED` | `—` | Enable or disable dashboard guild archive. |
| `DASHBOARD_HOST` | `127.0.0.1` | Configuration for dashboard host. |
| `DASHBOARD_MAX_MESSAGE_CHARS` | `1800` | Configuration for dashboard max message chars. |
| `DASHBOARD_MESSAGE_DB_PATH` | `DEFAULT_MESSAGE_DB_PATH` | Path to dashboard message db. |
| `DASHBOARD_MESSAGE_PAGE_SIZE` | `—` | Configuration for dashboard message page size. |
| `DASHBOARD_MESSAGE_PAGE_SIZE_MAX` | `—` | Configuration for dashboard message page size max. |
| `DASHBOARD_MESSAGE_RETENTION_DAYS` | `—` | Configuration for dashboard message retention days. |
| `DASHBOARD_OWNER_IDS` | `—` | Comma-separated Discord user IDs (falls back to OWNER_IDS) |
| `DASHBOARD_PORT` | `8011` | Port for dashboard. |
| `DASHBOARD_PUBLIC_BIND` | `false` | Configuration for dashboard public bind. |
| `DASHBOARD_RATE_LIMIT_BACKFILLS_PER_HOUR` | `—` | Configuration for dashboard rate limit backfills per hour. |
| `DASHBOARD_RATE_LIMIT_SENDS_PER_MINUTE` | `5` | Configuration for dashboard rate limit sends per minute. |
| `DASHBOARD_REDACT_SECRETS` | `—` | Configuration for dashboard redact secrets. |
| `DASHBOARD_REQUIRE_CSRF` | `—` | Configuration for dashboard require csrf. |
| `DASHBOARD_SESSION_TTL_HOURS` | `—` | Configuration for dashboard session ttl hours. |
| `DASHBOARD_SHOW_MESSAGE_PREVIEWS` | `true` | Configuration for dashboard show message previews. |
| `DASHBOARD_STATIC_CACHE_SECONDS` | `—` | Configuration for dashboard static cache seconds. |
| `DASHBOARD_SUPPRESS_MENTIONS` | `—` | Configuration for dashboard suppress mentions. |
| `DDG_API_ENDPOINT` | `https://duckduckgo.com/html/` | API setting for ddg endpoint. |
| `DDG_API_KEY` | `—` | API setting for ddg key. |
| `DDG_FORCE_HTML` | `true` | Configuration for ddg force html. |
| `DDG_TIMEOUT_MS` | `5000` | Timeout for ddg in ms. |
| `DEAD_MODEL_COOLDOWN_S` | `—` | Configuration for dead model cooldown s. |
| `DEBUG` | `—` | Configuration for debug. |
| `DEFAULT_TIMEOUT` | `—` | Timeout for default in seconds. |
| `DISCORD_LINK_MAX_CHARS` | `4000` | Cap linked-message text injected into a prompt |
| `DISCORD_LINK_TIMEOUT_S` | `10.0` | Per-fetch timeout (channel/member/message) |
| `DISCORD_TOKEN` | `your_discord_bot_token_here` | Configuration for discord token. |
| `DM_LOGS_DIR` | `dm_logs` | Directory for dm logs. |
| `DM_REQUIRE_MENTION` | `—` | Configuration for dm require mention. |
| `DOT_EDIT_ENABLED` | `—` | Enable or disable dot edit. |
| `DOT_EDIT_LOOKBACK` | `—` | Configuration for dot edit lookback. |
| `DOT_EDIT_PREFIX` | `.` | Configuration for dot edit prefix. |
| `EMBED_FIX_DISABLED_SITES` | `—` | Configuration for embed fix disabled sites. |
| `EMBED_FIX_DOMAIN_OVERRIDES` | `—` | Configuration for embed fix domain overrides. |
| `EMBED_FIX_ENABLED` | `—` | Enable or disable embed fix. |
| `EMBED_FIX_MAX_LINKS` | `—` | Configuration for embed fix max links. |
| `EMBED_FIX_REPLY_REQUIRES_MENTION` | `—` | Configuration for embed fix reply requires mention. |
| `EMBED_FIX_RESTRICT_NSFW` | `—` | Configuration for embed fix restrict nsfw. |
| `EMBED_FIX_SUPPRESS_ORIGINAL` | `—` | Configuration for embed fix suppress original. |
| `EMBED_FIX_TRANSLATE_TO` | `en` | Configuration for embed fix translate to. |
| `EMBED_FIX_UPLOAD_MEDIA` | `—` | Configuration for embed fix upload media. |
| `ENABLE_RAG` | `true` | Enable/disable RAG system |
| `FREQUENCY_PENALTY` | `—` | Configuration for frequency penalty. |
| `GUARDIAN_API_KEY` | `—` | when unset -- article fallback drops to RSS, the digest simply won't fire. |
| `HF_HOME` | `—` | Configuration for hf home. |
| `HF_SPACE_EDIT_ENABLED` | `—` | Enable or disable hf space edit. |
| `HF_SPACE_EDIT_SPACE` | `—` | Configuration for hf space edit space. |
| `HF_SPACE_EDIT_TIMEOUT_S` | `—` | Timeout for hf space edit in seconds. |
| `HF_TOKEN` | `—` | Configuration for hf token. |
| `HISTORY_WINDOW` | `10` | Configuration for history window. |
| `HTTP2_ENABLE` | `true` | HTTP/2 for the shared web client, when the `h2` package is installed. |
| `HTTP_CONNECT_TIMEOUT_MS` | `1500` | Time to connect, for requests that bring no limit of their own. |
| `HTTP_MAX_CONNECTIONS` | `64` | Connections the shared web client may have open at once. |
| `HTTP_MAX_KEEPALIVE_CONNECTIONS` | `32` | How many of them stay open for the next request. |
| `HTTP_READ_TIMEOUT_MS` | `5000` | Longest silence while an answer arrives. |
| `HTTP_TOTAL_DEADLINE_MS` | `6000` | Time for a request with all its retries, when it brings no limit of its own. |
| `HYBRID_FORCE_PERCEPTION_ON_REPLY` | `—` | Configuration for hybrid force perception on reply. |
| `IMAGEDL_DEBUG` | `0` | Configuration for imagedl debug. |
| `IMAGEDL_REFERER` | `https://x.com/` | Configuration for imagedl referer. |
| `IMAGEDL_TIMEOUT_PER_ATTEMPT_MS` | `8000` | Timeout for imagedl per attempt in ms. |
| `IMAGE_DOWNLOAD_UA` | `discord-llm-chatbot/1.0 (+https://github.com/privacydied/discord-llm-chatbot)` | contact address so operators can reach you instead of rate-limiting you. |
| `IMAGE_FALLBACK_MODELS` | `—` | Configuration for image fallback models. |
| `IN_MEMORY_CONTEXT_ONLY` | `false` | When true, the bot stores conversation state in memory only and does not write to disk. |
| `LADDER_HEDGE_AFTER_S` | `8` | reply, the next model is asked too, and the first reply wins. 0 = one at a time. |
| `LADDER_RATELIMIT_SKIPS_RETRY` | `1` | Configuration for ladder ratelimit skips retry. |
| `LADDER_TIMEOUT_SKIPS_RETRY` | `1` | Timeout for ladder skips retry in seconds. |
| `LOGS_DIR` | `logs` | Directory for logs. |
| `LOG_FILE` | `logs/bot.jsonl` | Configuration for log file. |
| `LOG_JSONL_PATH` | `logs/bot.jsonl` | Path to log jsonl. |
| `LOG_LEVEL` | `—` | Configuration for log level. |
| `LOG_RATE_LIMIT_WINDOW_S` | `—` | Configuration for log rate limit window s. |
| `LOG_ROTATION_BACKUPS` | `5` | Configuration for log rotation backups. |
| `LOG_ROTATION_SIZE_MB` | `50` | Configuration for log rotation size mb. |
| `LOW_RESOURCE_MODE` | `—` | Configuration for low resource mode. |
| `MALLOC_ARENA_MAX` | `2` | No effect on non-glibc platforms (musl, macOS, Windows). |
| `MAX_ATTACHMENT_SIZE_MB` | `—` | Maximum attachment size mb. |
| `MAX_CONTEXT_LENGTH` | `—` | Maximum context length. |
| `MAX_CONTEXT_MESSAGES` | `—` | Maximum context messages. |
| `MAX_CONVERSATION_LENGTH` | `50` | Maximum conversation length. |
| `MAX_CONVERSATION_LOG_SIZE` | `—` | Maximum conversation log size. |
| `MAX_FILE_SIZE` | `—` | Maximum file size. |
| `MAX_RESPONSE_TOKENS` | `—` | Maximum response tokens. |
| `MAX_SERVER_MEMORY` | `—` | Maximum server memory. |
| `MAX_TEXT_ATTACHMENT_SIZE` | `—` | Maximum text attachment size. |
| `MEDIA_FALLBACK_MODELS` | `—` | Configuration for media fallback models. |
| `MEDIA_FALLBACK_TIMEOUTS` | `—` | Configuration for media fallback timeouts. |
| `MEDIA_PROBE_CACHE_TTL` | `300` | Configuration for media probe cache ttl. |
| `MEDIA_PROBE_TIMEOUT` | `20` | Timeout for media probe in seconds. |
| `MEMORY_DISTILLER_BATCH_SIZE` | `—` | Configuration for memory distiller batch size. |
| `MEMORY_DISTILLER_DRY_RUN` | `—` | Configuration for memory distiller dry run. |
| `MEMORY_DISTILLER_ENABLED` | `—` | Enable or disable memory distiller. |
| `MEMORY_DISTILLER_EXCLUDE_BOT_MESSAGES` | `—` | Configuration for memory distiller exclude bot messages. |
| `MEMORY_DISTILLER_MAX_MEMORIES_PER_WINDOW` | `—` | Configuration for memory distiller max memories per window. |
| `MEMORY_DISTILLER_MIN_CONFIDENCE` | `—` | Configuration for memory distiller min confidence. |
| `MEMORY_DISTILLER_WINDOW_MESSAGES` | `—` | Configuration for memory distiller window messages. |
| `MEMORY_EVICT_STT_CACHE_ON_WARNING` | `true` | downgrade. Set false if you'd rather keep them warm at the cost of memory. |
| `MEMORY_PROFILE_EXTRACT_ENABLED` | `true` | While true, the archive distiller (MEMORY_DISTILLER_ENABLED) stays idle. |
| `MEMORY_PROFILE_EXTRACT_EVERY` | `10` | Configuration for memory profile extract every. |
| `MEMORY_PROFILE_IDLE_S` | `900` | Configuration for memory profile idle s. |
| `MEMORY_PROFILE_MAX_FACTS` | `40` | Configuration for memory profile max facts. |
| `MEMORY_PROFILE_TIMEOUT_S` | `120` | Timeout for memory profile in seconds. |
| `MEMORY_PROFILE_TTL_DAYS` | `0` | Days before a learned fact expires; 0 = never (default) |
| `MEMORY_SAVE_INTERVAL` | `30` | Configuration for memory save interval. |
| `MEMORY_WARNING_THRESHOLD` | `1200` | text-only deployment, raise it if you run multiple large STT models. |
| `MEM_FETCH_TIMEOUT_S` | `—` | Timeout for mem fetch in seconds. |
| `MEM_LOG_SUBSYS` | `mem.ctx` | Configuration for mem log subsys. |
| `MEM_MAX_AGE_MIN` | `—` | Configuration for mem max age min. |
| `MEM_MAX_CHARS` | `—` | Configuration for mem max chars. |
| `MEM_MAX_MSGS` | `—` | Configuration for mem max msgs. |
| `MODEL_IDLE_UNLOAD_SECONDS` | `900` | while idle; next STT/TTS request reloads in a few seconds. 0 disables. |
| `MULTIMODAL_PER_ITEM_BUDGET` | `45.0` | Configuration for multimodal per item budget. |
| `MULTIMODAL_TOTAL_BUDGET_S` | `—` | Configuration for multimodal total budget s. |
| `NEWS_DIGEST_COOLDOWN_S` | `30.0` | Per-user throttle on the ambient trigger |
| `NEWS_DIGEST_ENABLED` | `true` | News digest ("what's happening in the world today", and !news) |
| `NEWS_DIGEST_LIMIT` | `8` | Headlines per digest |
| `NEWS_DIGEST_TIMEOUT_S` | `12.0` | Timeout for news digest in seconds. |
| `NEWS_FALLBACK_ENABLED` | `true` | Re-resolve stub pages via licensed sources |
| `NEWS_FETCH_TIMEOUT_S` | `8.0` | Per-provider timeout |
| `NEWS_MAX_BODY_CHARS` | `6000` | Cap article text injected into a prompt |
| `NEWS_MIN_ARTICLE_CHARS` | `800` | Below this, treat extraction as a stub |
| `NEWS_RSS_ENABLED` | `true` | Use publisher syndication feeds |
| `NIM_THINKING` | `—` | NIM-only override of thinking on/off (1/0). Empty = follow REASONING_EFFORT. |
| `NOTSOBOT_API_TOKEN` | `—` | When set, notsobot is auto-promoted ahead of paid providers. |
| `NVIDIA_IMAGE_API_BASE` | `—` | API setting for nvidia image base. |
| `NVIDIA_NIM_API_BASE` | `https://integrate.api.nvidia.com/v1` | API setting for nvidia nim base. |
| `NVIDIA_NIM_API_KEY` | `—` | Optional: NVIDIA-specific overrides (only needed if different from OPENAI_* vars) |
| `NVIDIA_NIM_TEXT_MODEL` | `meta/llama3-70b-instruct` | Configuration for nvidia nim text model. |
| `OBS_ENABLE_PROMETHEUS` | `false` | Enable or disable obs prometheus. |
| `OBS_ENABLE_RESOURCE_METRICS` | `true` | Enable or disable obs resource metrics. |
| `OBS_PARALLEL_STARTUP` | `false` | Configuration for obs parallel startup. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | URL for ollama base. |
| `OLLAMA_HOST` | `—` | Configuration for ollama host. |
| `OLLAMA_MODEL` | `llama3` | Configuration for ollama model. |
| `OLLAMA_TIMEOUT` | `60.0` | Timeout for ollama in seconds. |
| `OPENAI_API_BASE` | `https://openrouter.ai/api/v1` | API setting for openai base. |
| `OPENAI_API_KEY` | `your_o...here` | API setting for openai key. |
| `OPENAI_MODEL` | `gpt-4` | Configuration for openai model. |
| `OPENAI_TEXT_MODEL` | `deepseek/deepseek-chat-v3-0324:free` | Configuration for openai text model. |
| `OPENROUTER_API_KEY` | `—` | API setting for openrouter key. |
| `OPENROUTER_DEAD_MODEL_COOLDOWN_S` | `—` | Configuration for openrouter dead model cooldown s. |
| `OPENROUTER_REASONING_EXCLUDE` | `—` | Configuration for openrouter reasoning exclude. |
| `OWNER_IDS` | `—` | Configuration for owner ids. |
| `PERSISTENT_MEMORY_DEFAULT_TTL_DAYS` | `0` | Days before a memory expires; 0 = never (default). TEMP applies to temporary_context. |
| `PERSISTENT_MEMORY_ENABLE` | `—` | Enable or disable persistent memory. |
| `PERSISTENT_MEMORY_MAX_PROMPT_CHARS` | `—` | Configuration for persistent memory max prompt chars. |
| `PERSISTENT_MEMORY_MIN_IMPORTANCE` | `—` | Configuration for persistent memory min importance. |
| `PERSISTENT_MEMORY_MIN_RELEVANCE` | `0.25` | searched for. Higher = fewer, more relevant. Words found as typed always match. |
| `PERSISTENT_MEMORY_QUEUE_MAX` | `—` | Configuration for persistent memory queue max. |
| `PERSISTENT_MEMORY_SQLITE_PATH` | `./data/memory.db` | Path to persistent memory sqlite. |
| `PERSISTENT_MEMORY_TEMP_TTL_DAYS` | `0` | Configuration for persistent memory temp ttl days. |
| `POCKET_TTS_AUTOSTART` | `true` | Configuration for pocket tts autostart. |
| `POCKET_TTS_HF_HOME` | `—` | optional model-weights cache dir |
| `POCKET_TTS_KEEP_WARM` | `false` | load at boot, never idle-stop (no cold starts; holds the RAM) |
| `POCKET_TTS_LANGUAGE` | `english` | english (100M) | english_18m_2026-10 (2x faster) | ... |
| `POCKET_TTS_PYTHON` | `/path/pocket-tts/venv/bin/python` | Configuration for pocket tts python. |
| `POCKET_TTS_QUANTIZE` | `false` | int8 weights: ~1.45x faster, ~400 MB less RAM |
| `POCKET_TTS_START_TIMEOUT_S` | `180` | Timeout for pocket tts start in seconds. |
| `POCKET_TTS_THREADS` | `2` | Configuration for pocket tts threads. |
| `POCKET_TTS_URL` | `http://127.0.0.1:8767` | URL for pocket tts. |
| `PRESENCE_PENALTY` | `0.5` | Configuration for presence penalty. |
| `PROMETHEUS_ENABLED` | `true` | Enable or disable prometheus. |
| `PROMETHEUS_HTTP_SERVER` | `true` | Configuration for prometheus http server. |
| `PROMETHEUS_PORT` | `8000` | Port for prometheus. |
| `PROMPT_FILE` | `prompts/prompt-example.txt` | Path to system prompt |
| `PW_SERVER_URL` | `ws://localhost:3006` | connects to this server.  No local-browser fallback exists. |
| `PYTEST_CURRENT_TEST` | `—` | Configuration for pytest current test. |
| `RAG_BACKGROUND_INDEXING` | `true` | Process new documents asynchronously (true) or synchronously (false) |
| `RAG_CHUNK_OVERLAP` | `50` | Overlap between chunks |
| `RAG_CHUNK_SIZE` | `512` | Text chunk size in tokens |
| `RAG_COMBINE_RESULTS` | `true` | Combine vector and keyword results |
| `RAG_DB_PATH` | `./chroma_db` | ChromaDB storage path |
| `RAG_DEDUPLICATION_THRESHOLD` | `0.9` | Similarity threshold for deduplication |
| `RAG_DEDUP_CHUNKS` | `500` | Configuration for rag dedup chunks. |
| `RAG_EAGER_VECTOR_LOAD` | `true` | Load vector index at startup (true) or lazily on first search (false) |
| `RAG_EMBEDDING_BACKEND` | `fastembed` | ~300-500 MB RSS) or "sentence-transformers" (torch). Vectors are compatible. |
| `RAG_EMBEDDING_MODEL_NAME` | `sentence-transformers/all-MiniLM-L6-v2` | Configuration for rag embedding model name. |
| `RAG_EMBEDDING_MODEL_TYPE` | `sentence-transformers` | Configuration for rag embedding model type. |
| `RAG_ENFORCE_GUILD_SCOPING` | `true` | Enforce guild-based access control |
| `RAG_ENFORCE_USER_SCOPING` | `true` | Enforce user-based access control |
| `RAG_FALLBACK_ON_FAILURE` | `true` | Fallback to keyword search on vector failure |
| `RAG_FALLBACK_ON_LOW_CONFIDENCE` | `true` | Fallback to keyword search on low confidence |
| `RAG_INDEXING_BATCH_SIZE` | `32` | Documents to process per batch/flush |
| `RAG_INDEXING_QUEUE_SIZE` | `256` | Maximum items in indexing queue (backpressure) |
| `RAG_INDEXING_WORKERS` | `2` | Number of background indexing workers |
| `RAG_KB_PATH` | `kb` | Knowledge base directory |
| `RAG_KEYWORD_WEIGHT` | `0.3` | Weight for keyword search (0.0-1.0) |
| `RAG_LAZY_LOAD_TIMEOUT` | `0.0` | Seconds to wait in search path for lazy load (0.0 = never block) |
| `RAG_LOG_CONFIDENCE_SCORES` | `true` | Log confidence scores |
| `RAG_LOG_RETRIEVAL_PATHS` | `true` | Log retrieval decision paths |
| `RAG_MAX_COMBINED_RESULTS` | `5` | Maximum combined results |
| `RAG_MAX_DOC_BYTES` | `1048576` | Configuration for rag max doc bytes. |
| `RAG_MAX_KEYWORD_RESULTS` | `3` | Maximum keyword search results |
| `RAG_MAX_SNIPPET_CHARS` | `2000` | Configuration for rag max snippet chars. |
| `RAG_MAX_VECTOR_RESULTS` | `5` | Maximum vector search results |
| `RAG_MIN_CHUNK_SIZE` | `100` | Minimum chunk size |
| `RAG_MIN_RESULTS_THRESHOLD` | `1` | Minimum results before fallback |
| `RAG_VECTOR_CONFIDENCE_THRESHOLD` | `0.3` | Minimum confidence for vector results: 1/(1+distance), so 0.7 drops nearly all |
| `RAG_VECTOR_WEIGHT` | `0.7` | Weight for vector search (0.0-1.0) |
| `REASONING_EFFORT` | `none` | thinking on + reasoning_effort (clamped to low/medium/high). |
| `REASONING_FALLBACK_EFFORT` | `low` | without it. See bot/reasoning_policy.py. |
| `REASONING_MEMORY_TTL_S` | `21600` | Configuration for reasoning memory ttl s. |
| `REMINDERS_FILE` | `—` | Configuration for reminders file. |
| `REMINDERS_MAX_PER_USER` | `—` | Configuration for reminders max per user. |
| `REPLY_TRIGGERS` | `dm,mention,reply,bot_threads,owner,command_prefix` | Configuration for reply triggers. |
| `REQUIRE_MENTION_IN_GUILDS` | `—` | Configuration for require mention in guilds. |
| `RESOURCE_CHECK_INTERVAL` | `DEFAULT_RESOURCE_CHECK_INTERVAL` | Configuration for resource check interval. |
| `RESOURCE_CPU_CRITICAL_PERCENT` | `DEFAULT_CPU_CRITICAL_PERCENT` | Configuration for resource cpu critical percent. |
| `RESOURCE_CPU_WARNING_PERCENT` | `DEFAULT_CPU_WARNING_PERCENT` | Configuration for resource cpu warning percent. |
| `RESOURCE_RSS_CRITICAL_MB` | `DEFAULT_RSS_CRITICAL_MB` | Configuration for resource rss critical mb. |
| `RESOURCE_RSS_WARNING_MB` | `DEFAULT_RSS_WARNING_MB` | Configuration for resource rss warning mb. |
| `RSS_FEEDS_ENABLED` | `—` | Enable or disable rss feeds. |
| `RSS_FEEDS_FILE` | `—` | Configuration for rss feeds file. |
| `RSS_MAX_POSTS_PER_POLL` | `—` | Configuration for rss max posts per poll. |
| `RSS_POLL_INTERVAL_S` | `—` | Configuration for rss poll interval s. |
| `RSS_STATE_FILE` | `—` | Configuration for rss state file. |
| `SCREENSHOT_API_COOKIES` | `—` | API setting for screenshot cookies. |
| `SCREENSHOT_API_DELAY` | `2000` | API setting for screenshot delay. |
| `SCREENSHOT_API_DEVICE` | `desktop` | API setting for screenshot device. |
| `SCREENSHOT_API_DIMENSION` | `1024x768` | API setting for screenshot dimension. |
| `SCREENSHOT_API_FORMAT` | `jpg` | API setting for screenshot format. |
| `SCREENSHOT_API_KEY` | `your_screenshot_api_key_here` | API setting for screenshot key. |
| `SCREENSHOT_API_URL` | `https://api.screenshotmachine.com` | URL for screenshot api. |
| `SCREENSHOT_FALLBACK_PLAYWRIGHT` | `true` | Configuration for screenshot fallback playwright. |
| `SCREENSHOT_PW_TIMEOUT_MS` | `15000` | Timeout for screenshot pw in ms. |
| `SCREENSHOT_PW_USER_AGENT` | `—` | Configuration for screenshot pw user agent. |
| `SCREENSHOT_PW_VIEWPORT` | `1280x1024` | Configuration for screenshot pw viewport. |
| `SEARCH_BREAKER_FAILURE_WINDOW` | `5` | Configuration for search breaker failure window. |
| `SEARCH_BREAKER_HALFOPEN_PROB` | `0.25` | Configuration for search breaker halfopen prob. |
| `SEARCH_BREAKER_OPEN_MS` | `15000` | Configuration for search breaker open ms. |
| `SEARCH_INLINE_MAX_CONCURRENCY` | `3` | Configuration for search inline max concurrency. |
| `SEARCH_LOCALE` | `—` | Configuration for search locale. |
| `SEARCH_MAX_RESULTS` | `5` | Configuration for search max results. |
| `SEARCH_POOL_MAX_CONNECTIONS` | `10` | Configuration for search pool max connections. |
| `SEARCH_PROVIDER` | `ddg` | ddg | custom |
| `SEARCH_SAFE` | `moderate` | off|moderate|strict |
| `SENTENCE_TRANSFORMERS_HOME` | `—` | Configuration for sentence transformers home. |
| `SERVER_ARCHIVE_ADMIN_ONLY` | `true` | Configuration for server archive admin only. |
| `SERVER_ARCHIVE_ARCHIVE_BOT_MESSAGES` | `false` | Configuration for server archive archive bot messages. |
| `SERVER_ARCHIVE_BATCH_SIZE` | `100` | Configuration for server archive batch size. |
| `SERVER_ARCHIVE_DB_PATH` | `./data/server_archive.db` | Path to server archive db. |
| `SERVER_ARCHIVE_ENABLE` | `—` | Enable or disable server archive. |
| `SERVER_ARCHIVE_ENABLED` | `true` | Enable or disable server archive. |
| `SERVER_ARCHIVE_INCLUDE_BOT_MESSAGES` | `—` | Configuration for server archive include bot messages. |
| `SERVER_ARCHIVE_LIVE_TAIL` | `true` | Configuration for server archive live tail. |
| `SERVER_ARCHIVE_MAX_MESSAGE_CHARS` | `8000` | Configuration for server archive max message chars. |
| `SERVER_ARCHIVE_QUEUE_MAX` | `1000` | Configuration for server archive queue max. |
| `SERVER_ARCHIVE_SEARCH_LIMIT` | `10` | Configuration for server archive search limit. |
| `SERVER_ARCHIVE_SYNC_ON_START` | `true` | Configuration for server archive sync on start. |
| `SERVER_PROFILE_DIR` | `server_profiles` | Directory for server profile. |
| `SIGHTENGINE_API_SECRET` | `—` | API setting for sightengine secret. |
| `SIGHTENGINE_API_USER` | `—` | "@bot is this AI?" image check (free account: dashboard.sightengine.com, ~400 checks/month) |
| `STREAMING_EMBED_STYLE` | `compact` | compact | detailed |
| `STREAMING_ENABLE` | `false` | Enable or disable streaming. |
| `STREAMING_ENABLE_MEDIA` | `true` | true keeps cards for heavy media (images/video/audio/PDF/screenshots) |
| `STREAMING_ENABLE_RAG` | `false` | true enables cards for RAG retrieval/ingest flows |
| `STREAMING_ENABLE_SEARCH` | `false` | true enables cards for online search flows |
| `STREAMING_ENABLE_TEXT` | `false` | true enables cards for pure text flows (default false) |
| `STREAMING_MAX_STEPS` | `8` | Configuration for streaming max steps. |
| `STREAMING_TICK_MS` | `750` | Configuration for streaming tick ms. |
| `STT_ACTIVE_PROVIDERS` | `local_whisper` | Comma-separated list of active providers. Currently supported: local_whisper |
| `STT_CACHE_DIR` | `stt/cache` | Directory for stt cache. |
| `STT_CACHE_TTL` | `600` | Configuration for stt cache ttl. |
| `STT_CACHE_TTL_S` | `604800` | Configuration for stt cache ttl s. |
| `STT_CLIP_LONG_MEDIA` | `true` | Configuration for stt clip long media. |
| `STT_COMPUTE_TYPE` | `int8` | Configuration for stt compute type. |
| `STT_CONFIDENCE_MIN` | `0.0` | Acceptance threshold for providers that emit confidence (0.0-1.0) |
| `STT_DIRECT_DEMUX_ENABLED` | `true` | instead of downloading the whole video |
| `STT_ENABLE` | `true` | Enable orchestrated STT pipeline (falls back to legacy STT when false) |
| `STT_ENGINE` | `faster-whisper` | Configuration for stt engine. |
| `STT_FALLBACK` | `whispercpp` | Configuration for stt fallback. |
| `STT_FFMPEG_STALL_S` | `30` | Kill ffmpeg after this many seconds with no new PCM (consumer backpressure does not count) |
| `STT_FFPROBE_TIMEOUT_S` | `20` | ffprobe header probe bound (seconds); on timeout the download duration is used |
| `STT_INIT_TIMEOUT` | `8` | Timeout for stt init in seconds. |
| `STT_LOCAL_CONCURRENCY` | `2` | Local provider concurrency limit |
| `STT_LOCAL_ONLY` | `0` | Configuration for stt local only. |
| `STT_MAX_RAM_MB` | `—` | Configuration for stt max ram mb. |
| `STT_MEMORY_ABORT_THRESHOLD_MB` | `900` | partial transcript rather than continuing to completion. (bot/hear.py) |
| `STT_MEMORY_GROWTH_FLOOR_MB` | `256` | the threshold aborts every job spuriously. (bot/hear.py) |
| `STT_MODE` | `single` | single | cascade_primary_then_fallbacks | parallel_first_acceptable | parallel_best_of | hybrid_draft_then_finalize |
| `STT_MODEL_CACHE_MAX` | `2` | Each additional cached variant pins tens-to-hundreds of MB. (bot/stt.py) |
| `STT_MULTIMODAL_FALLBACK_ENABLED` | `false` | Enable multimodal fallback when primary STT fails |
| `STT_MULTIMODAL_FALLBACK_MAX_RETRIES` | `1` | Maximum retry attempts for multimodal fallback |
| `STT_MULTIMODAL_FALLBACK_MIN_CONFIDENCE` | `0.5` | Minimum confidence threshold for fallback results (0.0-1.0) |
| `STT_MULTIMODAL_FALLBACK_MODELS` | `allenai/molmo-2-8b:free,nvidia/nemotron-nano-12b-v2-vl:free` | Models must be different from vision models and capable of audio processing |
| `STT_MULTIMODAL_FALLBACK_TIMEOUT_S` | `30.0` | Timeout for multimodal fallback API calls (seconds) |
| `STT_WARM_LOAD` | `0` | Configuration for stt warm load. |
| `SYND_DEBUG_MEDIA_PICK` | `0` | Configuration for synd debug media pick. |
| `SYND_INCLUDE_QUOTED_MEDIA` | `true` | Configuration for synd include quoted media. |
| `TEMPERATURE` | `0.2` | Configuration for temperature. |
| `TEMP_DIR` | `temp` | Directory for temp. |
| `TEXT_AUTO_DISCOVERY` | `1` | Configuration for text auto discovery. |
| `TEXT_BACKEND` | `openai` | Backend for text chat: 'openai' (OpenRouter/OpenAI) or 'ollama' (local Ollama) |
| `TEXT_DISCOVERY_CACHE_PATH` | `vision_data/free_text_models.json` | Path to text discovery cache. |
| `TEXT_DISCOVERY_EXCLUDE` | `—` | comma list of model-id substrings kept out of the discovered text ladder |
| `TEXT_DISCOVERY_MAX_MODELS` | `6` | how many discovered rungs to use |
| `TEXT_DISCOVERY_REFRESH_S` | `21600` | refresh interval (6h) |
| `TEXT_DISCOVERY_TIMEOUT_S` | `10.0` | catalogue fetch timeout |
| `TEXT_DISCOVERY_TTL_S` | `21600` | cache freshness window (6h) |
| `TEXT_FALLBACK_MAX_ATTEMPTS` | `—` | Configuration for text fallback max attempts. |
| `TEXT_FALLBACK_MODELS` | `deepseek/deepseek-r1-0528:free,z-ai/glm-4.5-air:free,nvidia|nvidia/nemotron-3-ultra-550b-a55b,nvidia|nvidia/nemotron-3.5-lightning-30b-a3b` | The tool loop also falls back to the first two non-OpenRouter entries here. |
| `TEXT_FALLBACK_TIMEOUTS` | `20.0,25.0,30.0` | TEXT MODEL TIMEOUTS (seconds for each model above) |
| `TEXT_FINAL_MAX_CHARS` | `—` | Configuration for text final max chars. |
| `TEXT_MODEL` | `—` | Configuration for text model. |
| `TEXT_PER_ITEM_BUDGET` | `—` | Configuration for text per item budget. |
| `TEXT_PROMPT_PATH` | `—` | Path to text prompt. |
| `THIRD_PARTY_LOG_LEVEL` | `WARNING` | Configuration for third party log level. |
| `THREAD_CONTEXT_TAIL_COUNT` | `—` | Configuration for thread context tail count. |
| `TIMEOUT` | `120.0` | Timeout for operation in seconds. |
| `TIMEOUT_COOLDOWN_S` | `600` | How long a model that hung for a whole attempt window is skipped (seconds). |
| `TOOLS_CALL_TIMEOUT_S` | `20` | Per-completion cap in the tool loop, so one hung model falls to the next. |
| `TOOLS_ENABLED` | `false` | Requires a model that supports tool calling. |
| `TOOLS_HEDGE_AFTER_S` | `5` | "nvidia|" model of its ladder and uses whichever replies first. 0 = off. |
| `TOOLS_MAX_ITERATIONS` | `4` | Max model round-trips per message (search + read + answer needs 3) |
| `TOOLS_MODEL` | `—` | Defaults to OPENAI_TEXT_MODEL |
| `TOOLS_SCOUT_TIMEOUT_S` | `3` | needs a lookup (price, news, link, ...). The bot waits for it this long at most. 0 = off. |
| `TOOLS_TIMEOUT_S` | `90.0` | Whole-loop wall clock (view_image alone may take ~45s) |
| `TOP_P` | `—` | Configuration for top p. |
| `TRANSFORMERS_CACHE` | `—` | Configuration for transformers cache. |
| `TTS_BACKEND` | `pocket` | Configuration for tts backend. |
| `TTS_ENABLED` | `false` | Enable or disable tts. |
| `TTS_ENGINE` | `pocket` | pocket | stub |
| `TTS_GLOBAL_DEFAULT` | `false` | true = every reply is a voice message (users opt out with !tts off) |
| `TTS_INCLUDE_TRANSCRIPT` | `true` | Configuration for tts include transcript. |
| `TTS_PREFS_FILE` | `—` | Configuration for tts prefs file. |
| `TTS_TIMEOUT_COLD_S` | `—` | Timeout for tts cold in seconds. |
| `TTS_TIMEOUT_S` | `—` | Timeout for tts in seconds. |
| `TTS_TIMEOUT_WARM_S` | `—` | Timeout for tts warm in seconds. |
| `TTS_VOICE` | `alba` | Configuration for tts voice. |
| `TWEET_CACHE_TTL_S` | `86400` | Configuration for tweet cache ttl s. |
| `TWEET_NEGATIVE_TTL_S` | `900` | Configuration for tweet negative ttl s. |
| `TWITTER_UNROLL_ENABLED` | `true` | api.fxtwitter.com reply as the post, so it costs no extra request or API key. |
| `TWITTER_UNROLL_MAX_CHARS` | `20000` | Configuration for twitter unroll max chars. |
| `TWITTER_UNROLL_MAX_TWEETS` | `100` | Limits to avoid blowing prompt budget |
| `URL_PROCESS_TIMEOUT_S` | `25.0` | URL extraction budgets (seconds) |
| `USER_LOGS_DIR` | `user_logs` | Directory for user logs. |
| `USER_PROFILE_DIR` | `user_profiles` | Directory for user profile. |
| `USE_ENHANCED_CONTEXT` | `true` | Configuration for use enhanced context. |
| `VIDEO_CACHE_DIR` | `cache/video_audio` | Directory for video cache. |
| `VIDEO_CACHE_EXPIRY_DAYS` | `7` | Configuration for video cache expiry days. |
| `VIDEO_COOKIES_FILE` | `—` | Configuration for video cookies file. |
| `VIDEO_COOKIES_FROM_BROWSER` | `—` | Configuration for video cookies from browser. |
| `VIDEO_COOKIES_SITES` | `tiktok` | Configuration for video cookies sites. |
| `VIDEO_MAX_CONCURRENT` | `3` | Configuration for video max concurrent. |
| `VIDEO_MAX_DURATION` | `600` | Configuration for video max duration. |
| `VIDEO_MAX_DURATION_YOUTUBE` | `3600` | Configuration for video max duration youtube. |
| `VIDEO_STILL_VL_ENABLED` | `true` | and describe it via the VL flow, so replies use audio + visual context. [PA] |
| `VISION_ALLOWED_PROVIDERS` | `cloudflare,hfspace,together,novita,notsobot` | Comma-separated list of allowed providers |
| `VISION_ALLOW_PAID_FALLBACK` | `0` | vision ladder. Set to 1 only if you WANT paid models as a last-resort fallback. |
| `VISION_API_KEY` | `your_vision_api_key_here` | API key for Vision providers (Together.ai, Novita.ai) |
| `VISION_ARTIFACTS_DIR` | `vision_data/artifacts` | Directory for generated artifacts (images, videos) |
| `VISION_ARTIFACT_TTL_DAYS` | `7` | Artifact cache TTL in days |
| `VISION_AUDIT_ENABLED` | `true` | Enable detailed audit logging for all Vision operations |
| `VISION_AUTO_DISCOVERY` | `1` | VISION_FALLBACK_MODELS below is kept as the tail (last-resort) ladder. |
| `VISION_BUDGET_DAILY_USD` | `5.00` | The most one person may spend on pictures per day, week and month, in USD |
| `VISION_BUDGET_MONTHLY_USD` | `50.00` | Configuration for vision budget monthly usd. |
| `VISION_BUDGET_PARSE_FALLBACK_COST_USD` | `—` | Configuration for vision budget parse fallback cost usd. |
| `VISION_BUDGET_PER_JOB_USD` | `0.25` | The most one picture may cost, in USD |
| `VISION_BUDGET_WEEKLY_USD` | `20.00` | Configuration for vision budget weekly usd. |
| `VISION_CONVERSATIONAL_EDIT_ENABLED` | `true` | prompt). Per-guild toggle: !feature image_editing on|off |
| `VISION_CONVERSATIONAL_EDIT_POLL_INTERVAL_S` | `2.0` | Seconds between job-status polls while waiting for the edit to finish |
| `VISION_CONVERSATIONAL_EDIT_TIMEOUT_S` | `90.0` | Max seconds to wait for a conversational edit job before giving up (bounded wait) [REH] |
| `VISION_DATA_DIR` | `vision_data` | Base directory for Vision system data storage |
| `VISION_DEFAULT_PROVIDER` | `together` | Default provider to use: together or novita |
| `VISION_DISCOVERY_CACHE_PATH` | `vision_data/free_vision_models.json` | Path to vision discovery cache. |
| `VISION_DISCOVERY_KICK_MIN_INTERVAL_S` | `600` | debounce for the "model retired" instant refresh |
| `VISION_DISCOVERY_MAX_MODELS` | `6` | how many discovered rungs to use |
| `VISION_DISCOVERY_PROBE` | `1` | failures are quarantined; 429/5xx keep their place (the breaker handles those). |
| `VISION_DISCOVERY_PROBE_CONCURRENCY` | `4` | Configuration for vision discovery probe concurrency. |
| `VISION_DISCOVERY_PROBE_TIMEOUT_S` | `20.0` | Timeout for vision discovery probe in seconds. |
| `VISION_DISCOVERY_QUARANTINE_PATH` | `vision_data/vision_model_quarantine.json` | Path to vision discovery quarantine. |
| `VISION_DISCOVERY_QUARANTINE_TTL_S` | `86400` | how long a hard-failed model stays benched (24h) |
| `VISION_DISCOVERY_REFRESH_S` | `21600` | refresh interval (6h) |
| `VISION_DISCOVERY_TIMEOUT_S` | `10.0` | catalogue fetch timeout |
| `VISION_DISCOVERY_TTL_S` | `21600` | cache freshness window (6h) |
| `VISION_DRY_RUN_MODE` | `false` | Enable dry run mode (no actual API calls, testing only) |
| `VISION_EDIT_INTENT_KEYWORDS` | `—` | defaults (edit/remove/change/... plus "give him"/"make it"/... imperatives). |
| `VISION_ENABLED` | `false` | Enable Vision generation features (text-to-image, image editing, video generation) |
| `VISION_EPHEMERAL_RESPONSES` | `false` | Use ephemeral responses for slash commands (true/false) |
| `VISION_FALBACK_TIMEOUTS` | `—` | Configuration for vision falback timeouts. |
| `VISION_FALLBACK_MODELS` | `moonshotai/kimi-vl-a3b-thinking:free,nvidia|nvidia/nemotron-3.5-super-vl-120b-a12b,nvidia|nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | Configuration for vision fallback models. |
| `VISION_FALLBACK_TIMEOUTS` | `12.0,15.0,18.0` | VISION MODEL TIMEOUTS (seconds for each model above) |
| `VISION_FORCE_OPENROUTER_THRESHOLD` | `—` | Configuration for vision force openrouter threshold. |
| `VISION_IMAGE_FALLBACK_MODELS` | `"nvidia|black-forest-labs/flux.1-dev,nvidia|black-forest-labs/flux.2-klein-4b"` | and never respond, so it is deliberately not listed here. |
| `VISION_INTENT_THRESHOLD` | `—` | Configuration for vision intent threshold. |
| `VISION_JOBS_DIR` | `vision_data/jobs` | Directory for job state persistence |
| `VISION_JOB_TIMEOUT_SECONDS` | `300` | Job timeout in seconds (5 minutes default) |
| `VISION_LEDGER_FSYNC` | `false` | Configuration for vision ledger fsync. |
| `VISION_LEDGER_PATH` | `vision_data/ledger.jsonl` | Path to budget and cost ledger file |
| `VISION_LOG_LEVEL` | `INFO` | Log level for Vision system: DEBUG, INFO, WARNING, ERROR |
| `VISION_MAX_ARTIFACT_SIZE_MB` | `50` | Maximum size per artifact in MB |
| `VISION_MAX_CONCURRENT_JOBS` | `5` | Maximum concurrent Vision jobs across all users |
| `VISION_MAX_TOTAL_ARTIFACTS_GB` | `5` | Maximum total artifacts storage in GB |
| `VISION_MAX_USER_CONCURRENT_JOBS` | `2` | Maximum concurrent jobs per user |
| `VISION_MODEL` | `""` | Examples: novita:qwen-image, novita:sdxl, together:flux.1-pro, qwen-image, flux.1-pro |
| `VISION_ORCH_DEBUG` | `0` | Configuration for vision orch debug. |
| `VISION_PER_ITEM_BUDGET` | `—` | Configuration for vision per item budget. |
| `VISION_POLICY_PATH` | `configs/vision_policy.json` | Path to Vision safety policy configuration file |
| `VISION_PROGRESS_UPDATE_INTERVAL_S` | `10` | Progress update interval for Discord messages in seconds |
| `VISION_PROVIDER_MAX_RETRIES` | `2` | Maximum provider retry attempts |
| `VISION_PROVIDER_QUOTA_COOLDOWN_S` | `—` | Configuration for vision provider quota cooldown s. |
| `VISION_PROVIDER_RETRY_DELAY_MS` | `1000` | Base delay between retries in milliseconds |
| `VISION_PROVIDER_TIMEOUT_MS` | `30000` | Provider API timeout in milliseconds |
| `VISION_REPLY_IMAGE_FORCE_VL` | `—` | Configuration for vision reply image force vl. |
| `VISION_REPLY_IMAGE_SILENT` | `—` | Configuration for vision reply image silent. |
| `VISION_T2I_ENABLED` | `—` | Enable or disable vision t2i. |
| `VISION_TRIGGER_DEBUG` | `0` | Configuration for vision trigger debug. |
| `VL_CONCURRENCY_LIMIT` | `4` | Configuration for vl concurrency limit. |
| `VL_DEBUG_FLOW` | `0` | Configuration for vl debug flow. |
| `VL_DESCRIPTION_TTL_S` | `86400` | Reuse an image's description for 24h (an image never changes) |
| `VL_MAX_IMAGES` | `4` | Configuration for vl max images. |
| `VL_MODEL` | `moonshotai/kimi-vl-a3b-thinking:free` | Configuration for vl model. |
| `VL_NOTES_MAX_CHARS` | `1600` | Keep large enough for a full screenshot transcription; default 1600. |
| `VL_NOTES_TIMEOUT_S` | `—` | Timeout for vl notes in seconds. |
| `VL_PROMPT_FILE` | `—` | Configuration for vl prompt file. |
| `VL_PROMPT_PATH` | `—` | Path to vl prompt. |
| `VL_REPLY_MAX_CHARS` | `420` | Configuration for vl reply max chars. |
| `VL_REQUEST_TIMEOUT` | `—` | Timeout for vl request in seconds. |
| `VL_STRIP_REASONING` | `1` | Configuration for vl strip reasoning. |
| `VOICE_ENABLE_NATIVE` | `true` | TTS replies as native Discord voice messages |
| `VOICE_PUBLISHER_ATTACHMENTS_CREATE_TIMEOUT_S` | `—` | Timeout for voice publisher attachments create in seconds. |
| `VOICE_PUBLISHER_MESSAGE_POST_TIMEOUT_S` | `—` | Timeout for voice publisher message post in seconds. |
| `VOICE_PUBLISHER_OPUS_BITRATE` | `64k` | Configuration for voice publisher opus bitrate. |
| `VOICE_PUBLISHER_OPUS_COMP_LEVEL` | `—` | Configuration for voice publisher opus comp level. |
| `VOICE_PUBLISHER_OPUS_VBR` | `on` | Configuration for voice publisher opus vbr. |
| `VOICE_PUBLISHER_TIMEOUT_S` | `—` | Timeout for voice publisher in seconds. |
| `VOICE_PUBLISHER_UPLOAD_TIMEOUT_S` | `—` | Timeout for voice publisher upload in seconds. |
| `VOICE_TRANSCRIPTS_FILE` | `—` | Configuration for voice transcripts file. |
| `WEBEX_ACCEPT_LANGUAGE` | `en-US,en;q=0.9` | Configuration for webex accept language. |
| `WEBEX_ENABLE_TIER_B` | `1` | Enable or disable webex tier b. |
| `WEBEX_ENABLE_TIER_C` | `1` | Enable or disable webex tier c. |
| `WEBEX_ENABLE_TIER_D` | `1` | Enable or disable webex tier d. |
| `WEBEX_ENABLE_WAYBACK_FALLBACK` | `1` | Enable or disable webex wayback fallback. |
| `WEBEX_TIER_A_MIN_CHARS` | `800` | Configuration for webex tier a min chars. |
| `WEBEX_TIER_A_TIMEOUT_S` | `6.0` | Timeout for webex tier a in seconds. |
| `WEBEX_TIER_B_TIMEOUT_S` | `12.0` | Timeout for webex tier b in seconds. |
| `WEBEX_TIER_C_MAX_CHARS` | `60000` | Configuration for webex tier c max chars. |
| `WEBEX_TIER_C_MIN_WORDS` | `250` | Configuration for webex tier c min words. |
| `WEBEX_TIER_C_RETRIES` | `1` | Configuration for webex tier c retries. |
| `WEBEX_TIER_C_RETRY_DELAY_S` | `2.0` | Configuration for webex tier c retry delay s. |
| `WEBEX_TIER_C_TIMEOUT_S` | `15.0` | Timeout for webex tier c in seconds. |
| `WEBEX_TIER_D_TIMEOUT_S` | `90` | Timeout for webex tier d in seconds. |
| `WEBEX_WAYBACK_TIMEOUT_S` | `10.0` | Timeout for webex wayback in seconds. |
| `WEB_EXTRACT_TIMEOUT_S` | `30.0` | Timeout for web extract in seconds. |
| `WHISPER_API_BASE` | `—` | API setting for whisper base. |
| `WHISPER_API_KEY` | `—` | API setting for whisper key. |
| `WHISPER_CPP_MODEL` | `ggml-medium.bin` | Configuration for whisper cpp model. |
| `WHISPER_MODEL` | `whisper-1` | Configuration for whisper model. |
| `WHISPER_MODEL_SIZE` | `base` | Configuration for whisper model size. |
| `X_API_ALLOW_FALLBACK_ON_5XX` | `true` | Allow generic extraction fallback on 5xx/429 |
| `X_API_AUTH_MODE` | `oauth2_app` | API setting for x auth mode. |
| `X_API_BEARER_TOKEN` | `—` | API setting for x bearer token. |
| `X_API_BREAKER_FAILURE_WINDOW` | `5` | API setting for x breaker failure window. |
| `X_API_BREAKER_HALFOPEN_PROB` | `0.25` | API setting for x breaker halfopen prob. |
| `X_API_BREAKER_OPEN_MS` | `15000` | API setting for x breaker open ms. |
| `X_API_ENABLED` | `false` | Enable X API integration (requires bearer token) |
| `X_API_REQUIRE_API_FOR_TWITTER` | `false` | If true, do not scrape/fallback when API fails (401/403/404/410) |
| `X_API_RETRY_MAX_ATTEMPTS` | `5` | API setting for x retry max attempts. |
| `X_API_ROUTE_PHOTOS_TO_VL` | `false` | Photo media routing to Vision-Language analysis (disabled by default) |
| `X_API_TIMEOUT_MS` | `8000` | Timeout for x api in ms. |
| `X_EXPANSIONS` | `author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id` | Configuration for x expansions. |
| `X_MEDIA_FIELDS` | `media_key,type,url,preview_image_url,variants,width,height,alt_text,public_metrics` | Configuration for x media fields. |
| `X_PLACE_FIELDS` | `full_name,id,country_code,geo,name,place_type` | Configuration for x place fields. |
| `X_POLL_FIELDS` | `—` | Configuration for x poll fields. |
| `X_SKIP_GENERIC_ON_SYNDICATION_MISS` | `true` | Skip 25s+30s scraping fallbacks when syndication has no text and no API token |
| `X_SYNDICATION_ENABLED` | `—` | Enable or disable x syndication. |
| `X_SYNDICATION_VL_MAX_IMAGES` | `1` | Configuration for x syndication vl max images. |
| `X_TWEET_FIELDS` | `id,text,created_at,author_id,public_metrics,possibly_sensitive,lang,attachments,entities,referenced_tweets,conversation_id` | Configuration for x tweet fields. |
| `X_TWITTER_STT_PROBE_FIRST` | `true` | Fast probe: attempt STT on X URLs before API/syndication (helps video tweets route to STT) |
| `X_USER_FIELDS` | `id,name,username,profile_image_url,verified,protected` | Configuration for x user fields. |
| `YOUTUBE_TRANSCRIPT_PREFERRED_LANGS` | `en,en-US` | Caption languages to take first. After them comes the language of the video. Machine translations are never used. |
| `YTDLP_PROBE_CACHE_MAX_ENTRIES` | `—` | Configuration for ytdlp probe cache max entries. |
| `YTDLP_PROBE_CACHE_TTL_S` | `—` | Configuration for ytdlp probe cache ttl s. |