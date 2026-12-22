# sn-image-base API Specification

## Table of Contents

- [sn-image-generate](#sn-image-generate)
- [sn-image-edit](#sn-image-edit)
- [sn-image-recognize](#sn-image-recognize)
- [sn-text-optimize](#sn-text-optimize)
- [Error Handling](#error-handling)

---

## sn-image-generate

Image generation tool that calls the configured image generation backend.

### Command Format

```bash
python sn_agent_runner.py sn-image-generate \
    --prompt <string> \
    [--api-key <string>] \
    [--base-url <string>] \
    [--negative-prompt <string>] \
    [--image-size 2k] \
    [--aspect-ratio <string>] \
    [--seed <int>] \
    [--unet-name <string>] \
    [--poll-interval <float>] \
    [--timeout <float>] \
    [--insecure] \
    [--output-format text|json] \
    [--save-path <path>]
```

### Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `--prompt` | string | **Yes** | - | Text prompt |
| `--api-key` | string | No | `SN_IMAGE_GEN_API_KEY` -> `SN_API_KEY` | API Key (CLI takes precedence; raises `MissingApiKeyError` if all are empty) |
| `--base-url` | string | No | `SN_IMAGE_GEN_BASE_URL` -> `SN_BASE_URL` | API base URL (CLI takes precedence) |
| `--negative-prompt` | string | No | `""` | Negative prompt |
| `--image-size` | string | No | `"2k"` | Image size (case-insensitive). Recommended: `2k`. `sensenova-u1.6-lite` also supports `4k`; `sensenova-u1-fast` remains limited to `1k`/`2k`. Other values → `ValueError` (see Error Handling). |
| `--aspect-ratio` | string | No | `"16:9"` | Aspect ratio |
| `--seed` | int | No | `None` | Random seed (for reproducibility) |
| `--unet-name` | string | No | `None` | UNet model name |
| `--poll-interval` | float | No | `5.0` | Polling interval in seconds |
| `--timeout` | float | No | `300.0` | Timeout in seconds |
| `--insecure` | flag | No | `False` | Disable TLS verification |
| `--output-format` | string | No | `"text"` | Output format: `text` or `json` |
| `--save-path` | path | No | Auto-generated | Output image path |

### Aspect Ratio Options

`2:3`, `3:2`, `3:4`, `4:3`, `4:5`, `5:4`, `1:1`, `16:9`, `9:16`, `21:9`, `9:21`

### Atlas Cloud Backend

Set `SN_IMAGE_GEN_MODEL_TYPE=atlas-cloud` to use the Atlas Cloud asynchronous
Media API. The existing `sn-image-generate` CLI contract is unchanged.

```bash
SN_IMAGE_GEN_MODEL_TYPE=atlas-cloud \
SN_IMAGE_GEN_BASE_URL=https://api.atlascloud.ai/api/v1 \
SN_IMAGE_GEN_MODEL=bytedance/seedream-v5.0-lite \
SN_IMAGE_GEN_API_KEY=... \
python sn_agent_runner.py sn-image-generate \
    --prompt "A product portrait" \
    --image-size 2k \
    --aspect-ratio 3:4
```

The client submits `POST /model/generateImage`, polls
`GET /model/prediction/{task_id}`, downloads the completed output without forwarding
the API authorization header to the signed output URL, and validates the PNG
signature before saving it. Seedream v5.0 Lite accepts only a fixed list of
`size` presets, so `2k` maps to its 2K tier and `4k` to its largest (3K) tier;
the supported aspect ratios are `1:1`, `4:3`, `3:4`, `16:9`, `9:16`, `3:2`,
`2:3` and `21:9`. Other ratios (`4:5`, `5:4`, `9:21`) fail with a `ValueError`
instead of being sent as a size the API rejects. The built-in `sensenova`
default remains unchanged.

### Magic Hour Backend

Set `SN_IMAGE_GEN_MODEL_TYPE=magic-hour` to use [Magic Hour](https://magichour.ai).
Create a key at <https://magichour.ai/developer>. Images use credits from that account.

```bash
SN_IMAGE_GEN_MODEL_TYPE=magic-hour \
SN_IMAGE_GEN_BASE_URL=https://api.magichour.ai/v1 \
SN_IMAGE_GEN_MODEL=default \
SN_IMAGE_GEN_API_KEY=... \
python sn_agent_runner.py sn-image-generate \
    --prompt "A product portrait" \
    --image-size 2k \
    --aspect-ratio 9:16
```

`default` lets Magic Hour pick a model the account can use. To name one, see the
[API reference](https://docs.magichour.ai/api-reference), which also lists the
resolutions each model supports.

The client submits `POST /ai-image-generator`, polls `GET /image-projects/{id}` and
downloads the result without the API key. The file suffix follows the image type the
server returns. Supported ratios are `1:1`, `16:9` and `9:16`. Other ratios and
`--negative-prompt` fail before anything is submitted.

### Output Path

Default output: `/tmp/openclaw-sn-image/t2i_<timestamp>.png`

### Response Examples

**text format**:

```
Image generated successfully
/tmp/openclaw-sn-image/t2i_20260414_120000.png
```

**json format**:

```json
{
  "status": "ok",
  "output": "/tmp/openclaw-sn-image/t2i_20260414_120000.png",
  "task_id": "task_xxx",
  "message": "Image generated successfully",
  "elapsed_seconds": 1.23
}
```

### API Key Notes

`--api-key` is optional. CLI parameter takes precedence; if not provided, reads `SN_IMAGE_GEN_API_KEY` -> `SN_API_KEY`. If all are empty, raises `MissingApiKeyError`:

**text format**:

```
Error: API key is required but was not provided. Set SN_API_KEY, or set SN_IMAGE_GEN_API_KEY only for an image-generation-specific override, or pass --api-key explicitly.
```

**json format**:

```json
{"status": "failed", "error_type": "MissingApiKeyError", "error": "API key is required but was not provided. Set SN_API_KEY, or set SN_IMAGE_GEN_API_KEY only for an image-generation-specific override, or pass --api-key explicitly.", "elapsed_seconds": 0.05}
```

## sn-image-edit

Edits one or more reference images with SenseNova U1.6 Lite through `/images/edits`.

```bash
python sn_agent_runner.py sn-image-edit \
    --prompt "Change the background to a snowy mountain" \
    --images source.png reference.png \
    [--api-key <string>] [--base-url <string>] \
    [--timeout <float>] [--insecure] \
    [--output-format text|json] [--save-path <path>]
```

Local paths are converted to Data URLs; HTTP(S) URLs and image Data URLs are passed through. The request uses `n=1`, `size=auto`, `watermark=false`, `prompt_extend=true`, and `response_format=url`. The temporary response URL is downloaded to the output path.

---

## sn-image-recognize

Image recognition tool that uses a VLM (Vision Language Model) to analyze image content.

### Command Format

```bash
python sn_agent_runner.py sn-image-recognize \
    (--user-prompt <string> | --user-prompt-path <path>) \
    --images <string> [<string> ...] \
    --api-key <string> \
    --base-url <string> \
    --model <string> \
    [--system-prompt <string>] \
    [--system-prompt-path <path>] \
    [--vlm-type openai-completions|anthropic-messages] \
    [--output-format text|json]
```

### Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `--user-prompt` | string | One of two | - | User instruction (mutually exclusive with `--user-prompt-path`) |
| `--user-prompt-path` | path | One of two | - | Local file path to read user instruction from (mutually exclusive with `--user-prompt`) |
| `--images` | string[] | **Yes** | - | List of image paths (supports multiple) |
| `--api-key` | string | No | No hardcoded default | CLI > `SN_VISION_API_KEY` > `SN_CHAT_API_KEY` > `SN_API_KEY`; raises `MissingApiKeyError` if all are empty |
| `--base-url` | string | No | `https://token.sensenova.cn/v1` | CLI > `SN_VISION_BASE_URL` > `SN_CHAT_BASE_URL` > `SN_BASE_URL` |
| `--model` | string | No | `sensenova-6.8-flash-lite` | CLI > `SN_VISION_MODEL` > `SN_CHAT_MODEL` |
| `--system-prompt` | string | No | `""` | System instruction (mutually exclusive with `--system-prompt-path`) |
| `--system-prompt-path` | path | No | - | Local file path to read system instruction from (mutually exclusive with `--system-prompt`) |
| `--vlm-type` | string | No | `openai-completions` | CLI > `SN_VISION_TYPE` > `SN_CHAT_TYPE` |
| `--output-format` | string | No | `"text"` | Output format: `text` or `json` |

`--vlm-type` options:

- `openai-completions`: OpenAI-compatible `/v1/chat/completions` endpoint
- `anthropic-messages`: Anthropic Messages `/v1/messages` endpoint

### Response Examples

**text format**:

```
This image shows an adorable orange cat napping in the sunlight.
```

**json format**:

```json
{
  "status": "ok",
  "result": "This image shows an adorable orange cat napping in the sunlight.",
  "model": "sensenova-6.8-flash-lite",
  "base_url": "https://token.sensenova.cn/v1",
  "interface_type": "openai-completions",
  "elapsed_seconds": 2.15
}
```

### Parameter Priority

`--api-key`, `--base-url`, `--model`, and `--vlm-type` use priority: **CLI parameter > command-specific environment variable > shared `SN_CHAT_*` environment variable > global `SN_*` environment variable > built-in default**.

| Parameter | Built-in Default | Environment Variable |
|-----------|-----------------|---------------------|
| `--api-key` | None (required) | `SN_VISION_API_KEY` -> `SN_CHAT_API_KEY` -> `SN_API_KEY` |
| `--base-url` | `https://token.sensenova.cn/v1` | `SN_VISION_BASE_URL` -> `SN_CHAT_BASE_URL` -> `SN_BASE_URL` |
| `--model` | `sensenova-6.8-flash-lite` | `SN_VISION_MODEL` -> `SN_CHAT_MODEL` |
| `--vlm-type` | `openai-completions` | `SN_VISION_TYPE` -> `SN_CHAT_TYPE` |

Compatibility note: host-only chat base URLs such as `https://token.sensenova.cn`
are also accepted. If the base URL has no path, the runner inserts `/v1` before
the interface endpoint; if it already has a path such as `/v1`, the runner
appends only the interface endpoint path.

---

## sn-text-optimize

Text optimization tool that uses an LLM (Language Model) to optimize text content.

### Command Format

```bash
python sn_agent_runner.py sn-text-optimize \
    (--user-prompt <string> | --user-prompt-path <path>) \
    --api-key <string> \
    --base-url <string> \
    --model <string> \
    [--system-prompt <string>] \
    [--system-prompt-path <path>] \
    [--llm-type openai-completions|anthropic-messages] \
    [--output-format text|json]
```

### Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `--user-prompt` | string | One of two | - | User instruction (mutually exclusive with `--user-prompt-path`) |
| `--user-prompt-path` | path | One of two | - | Local file path to read user instruction from (mutually exclusive with `--user-prompt`) |
| `--api-key` | string | No | No hardcoded default | CLI > `SN_TEXT_API_KEY` > `SN_CHAT_API_KEY` > `SN_API_KEY`; raises `MissingApiKeyError` if all are empty |
| `--base-url` | string | No | `https://token.sensenova.cn/v1` | CLI > `SN_TEXT_BASE_URL` > `SN_CHAT_BASE_URL` > `SN_BASE_URL` |
| `--model` | string | No | `sensenova-6.8-flash-lite` | CLI > `SN_TEXT_MODEL` > `SN_CHAT_MODEL` |
| `--system-prompt` | string | No | `""` | System instruction (mutually exclusive with `--system-prompt-path`) |
| `--system-prompt-path` | path | No | - | Local file path to read system instruction from (mutually exclusive with `--system-prompt`) |
| `--llm-type` | string | No | `openai-completions` | CLI > `SN_TEXT_TYPE` > `SN_CHAT_TYPE` |
| `--output-format` | string | No | `"text"` | Output format: `text` or `json` |

`--llm-type` options:

- `openai-completions`: OpenAI-compatible `/v1/chat/completions` endpoint
- `anthropic-messages`: Anthropic Messages `/v1/messages` endpoint

### Response Examples

**text format**:

```
Optimized text content...
```

**json format**:

```json
{
  "status": "ok",
  "result": "Optimized text content...",
  "model": "sensenova-6.8-flash-lite",
  "base_url": "https://token.sensenova.cn/v1",
  "interface_type": "openai-completions",
  "elapsed_seconds": 0.83
}
```

### Parameter Priority

`--api-key`, `--base-url`, `--model`, and `--llm-type` use priority: **CLI parameter > command-specific environment variable > shared `SN_CHAT_*` environment variable > global `SN_*` environment variable > built-in default**.

| Parameter | Built-in Default | Environment Variable |
|-----------|-----------------|---------------------|
| `--api-key` | None (required) | `SN_TEXT_API_KEY` -> `SN_CHAT_API_KEY` -> `SN_API_KEY` |
| `--base-url` | `https://token.sensenova.cn/v1` | `SN_TEXT_BASE_URL` -> `SN_CHAT_BASE_URL` -> `SN_BASE_URL` |
| `--model` | `sensenova-6.8-flash-lite` | `SN_TEXT_MODEL` -> `SN_CHAT_MODEL` |
| `--llm-type` | `openai-completions` | `SN_TEXT_TYPE` -> `SN_CHAT_TYPE` |

Compatibility note: host-only chat base URLs such as `https://token.sensenova.cn`
are also accepted. If the base URL has no path, the runner inserts `/v1` before
the interface endpoint; if it already has a path such as `/v1`, the runner
appends only the interface endpoint path.

---

## Error Handling

All failure responses share the same JSON schema:

```json
{
  "status": "failed",
  "error_type": "<exception class name or synthetic tag>",
  "error": "<human-readable details>",
  "elapsed_seconds": 0.05
}
```

- `error_type`: the Python exception class name (e.g. `ValueError`, `MissingApiKeyError`, `HTTPStatusError`) for caught exceptions, or a synthetic tag (e.g. `EmptyResponse`) when the failure is not an exception. Agents can branch on this field to decide retry vs surface-to-user.
- `error`: the human-readable detail string. For HTTP errors this includes the status code and response body; for ValueError / config errors this is the message thrown by the call site.
- `elapsed_seconds`: wall-time the runner spent before returning the failure.

In text mode, `error` is written to stderr (no `error_type` prefix). `stdout` is unaffected on failure.

### Error sources

| `error_type` | Source | Trigger |
|--------------|--------|---------|
| `MissingApiKeyError` | Custom business exception | API key not provided for `sn-image-generate` |
| `ValueError` | `_resolve_prompt`, `run_image_generate`, backend `_resolve_size` | prompt mutual-exclusion / file-read failure; `--image-size` not in the allowed input set; `4k` on models without 4K support; unsupported aspect ratio inside backend |
| argparse missing param | argparse standard error | Missing required parameters for `sn-image-recognize` / `sn-text-optimize` (still exits via argparse's stderr + exit 2; **not** unified) |
| `HTTPStatusError` (or backend's `U1HttpError` subclass) | httpx request layer | API returns non-2xx status code |
| `httpx.HTTPError` / `OSError` | httpx request layer | Network error, timeout, etc. |
| `EmptyResponse` | Backend post-processing | API returned 2xx but no image in the response |

---

## API Key Environment Variables

| Tool | Environment Variables (high → low priority) | Notes |
|------|---------------------------------------------|-------|
| `sn-image-generate` | `SN_IMAGE_GEN_API_KEY` -> `SN_API_KEY` | CLI > optional image generation key > global key; raises `MissingApiKeyError` if all are empty |
| `sn-image-recognize` | `SN_VISION_API_KEY` -> `SN_CHAT_API_KEY` -> `SN_API_KEY` | CLI > command-specific key > shared chat key > global key; raises `MissingApiKeyError` if all are empty |
| `sn-text-optimize` | `SN_TEXT_API_KEY` -> `SN_CHAT_API_KEY` -> `SN_API_KEY` | CLI > command-specific key > shared chat key > global key; raises `MissingApiKeyError` if all are empty |

`SN_API_KEY` is the global key for all capabilities. `SN_CHAT_API_KEY` is the shared key for both text and vision chat calls. Use command-specific keys only when a command needs a different provider.
