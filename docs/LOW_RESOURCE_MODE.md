# LOW_RESOURCE_MODE

Conservative defaults for deployments with limited RAM / CPU (e.g. Synology NAS).

## What it changes

When `LOW_RESOURCE_MODE=true`, the following defaults are reduced. Every value
can be overridden by its own explicit environment variable.

## Config settings affected by LOW_RESOURCE_MODE

| Setting | Normal | Low Resource |
|---------|--------|-------------|
| `CONTEXT_MAX_MESSAGES` | 10 | 5 |
| `CONTEXT_MAX_CHARS_PER_MESSAGE` | 2000 | 500 |
| `CONTEXT_MAX_TOTAL_CHARS` | 8000 | 2000 |
| `PERSISTENT_MEMORY_TOP_K` | 6 | 3 |
| `PERSISTENT_MEMORY_WORKERS` | 1 | 1 |
| `MEMORY_DISTILLER_INTERVAL_SECONDS` | 900 | 3600 |
| `VISION_MAX_CONCURRENT_JOBS` | 3 | 1 |
| `SEARCH_POOL_MAX_CONNECTIONS` | 10 | 3 |
| `DISCORD_MESSAGE_CACHE_MAX` | 5000 | 64 |
| `CONFIG_WATCH_DEBOUNCE_S` | 1.0 | 2.0 |
| `MULTIMODAL_MAX_TOTAL_BYTES` | 50 MB | 10 MB |
| `MULTIMODAL_MAX_CONCURRENCY` | 4 | 1 |
| `IMAGE_MAX_DIMENSION` | 2048 | 1024 |
| `VL_MAX_IMAGES` | 5 | 2 |
| `VL_MAX_IMAGE_DIMENSION` | 2048 | 1024 |
| `VISION_LOW_RESOURCE_RETRIES` | 3 | 2 |
| `STT_MAX_AUDIO_DURATION_S` | 300 | 60 |

## Thread caps

These are always set at startup (unless already set by the environment):

```bash
OMP_NUM_THREADS=1
OPENBLAS_NUM_THREADS=1
MKL_NUM_THREADS=1
TOKENIZERS_PARALLELISM=false
```

## How to enable

Set this in your `.env`:

```bash
LOW_RESOURCE_MODE=true
```

This is a single toggle. You do not need to set every individual value. Any
explicit env var you provide overrides the low-resource default.

## Minimal idle footprint (optional)

For the absolute lowest idle memory/CPU, combine `LOW_RESOURCE_MODE=true` with
disabling features you do not use:

```bash
LOW_RESOURCE_MODE=true
ENABLE_RAG=false
PERSISTENT_MEMORY_ENABLE=false
SERVER_ARCHIVE_ENABLED=false
PROMETHEUS_ENABLED=false
```

When a feature is disabled, its background workers do not start and its heavy
imports do not happen at startup.

## Checking resource usage

Run the profiling script to get a snapshot of current resource usage:

```bash
uv run python utils/profile_resources.py
```

## Tradeoffs

- The links and files of a message are handled one after the other
- Memory distiller runs less frequently (fewer inferred memories)
- Smaller context window (less conversation history)
- Vision requests use smaller images and fewer retries
- The pool of connections for searches is smaller (may increase latency under load)
