# NVIDIA NIM

NVIDIA hosts models behind an OpenAI-compatible API, free and rate-limited. Get a key
(`nvapi-...`) at [build.nvidia.com](https://build.nvidia.com/). The bot can use it in three ways.

## As a stand-in (usual)

Set the key and add `nvidia|<model>` entries to the ladders. They are asked in order, after the
OpenRouter ones, and keep the bot answering when OpenRouter's free daily quota is spent.

```bash
NVIDIA_NIM_API_KEY=nvapi-...
TEXT_FALLBACK_MODELS=openrouter/free,nvidia|nvidia/nemotron-3.5-super-vl-120b-a12b,nvidia|nvidia/nemotron-3.5-lightning-30b-a3b
VISION_FALLBACK_MODELS=openrouter/free,nvidia|nvidia/nemotron-3.5-super-vl-120b-a12b
```

`TEXT_FALLBACK_TIMEOUTS` and `VISION_FALLBACK_TIMEOUTS` hold the seconds for each entry, in the same order.

## As the main text backend

```bash
TEXT_BACKEND=nvidia
NVIDIA_NIM_API_KEY=nvapi-...
NVIDIA_NIM_TEXT_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b
```

| Variable | When it is empty |
| --- | --- |
| `NVIDIA_NIM_API_KEY` | `OPENAI_API_KEY` |
| `NVIDIA_NIM_API_BASE` | `OPENAI_API_BASE`, then `https://integrate.api.nvidia.com/v1` |
| `NVIDIA_NIM_TEXT_MODEL` | `OPENAI_TEXT_MODEL`, then `nvidia/nemotron-3.5-lightning-30b-a3b` |

`TEXT_FALLBACK_MODELS` still decides the order when it is set.

## To make pictures

`VISION_IMAGE_FALLBACK_MODELS=...,nvidia|black-forest-labs/flux.2-klein-4b`. It is the only picture
maker NVIDIA still hosts. On 2026-12-25 it answered every prompt with a black square; the bot
recognises that and asks the next one.

## Which models exist

They come and go: of the Llama 3, Mistral and Gemma models this page used to name, none is left.

```bash
curl -s https://integrate.api.nvidia.com/v1/models | jq -r '.data[].id'
```

A listed model may still be closed to your account.

| Answer | Meaning | What the bot does |
| --- | --- | --- |
| 401, 403 | The key is wrong or expired | Asks the next model |
| 404 `Not found for account`, 410 | Withdrawn, or closed to this account | Skips it for `DEAD_MODEL_COOLDOWN_S`, twice as long each time, up to a day |
| 429 | Too many requests | Asks the next model |
| 503 `content safety screening is temporarily unavailable` | A fault at NVIDIA; in December 2026 it lasted for a week for pictures | Asks the next model |
