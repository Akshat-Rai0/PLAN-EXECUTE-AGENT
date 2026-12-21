"""Planner brain: vision LLM call chain with provider fallback.

Returns raw planner text (EXPECTED: line + command lines); the caller
(brain.py) parses commands. Provider chain is env-configurable via
PLANNER_MODELS as comma-separated `vendor:model` entries.
"""

import base64
import os
import re
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv()


class PlannerExhausted(RuntimeError):
    """All planner providers failed."""


DEFAULT_MODELS = (
    "google:gemini-3.5-flash-lite,"
    "google:gemma-4-31b-it,"
    "openrouter:nvidia/nemotron-3.5-super-vl:free"
)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
TIMEOUT = httpx.Timeout(60.0)
MAX_RETRIES = 1

# Every non-empty line must fully match a command form — prose or garbage
# anywhere in the response invalidates the whole batch.
_VALID_LINE_RE = re.compile(
    r"^\s*(EXPECTED:.*|click_el\s+\S.*|click_xy\s+\S+\s+\S+.*|type\s+\S.*|"
    r"key\s+\S+.*|scroll\s+\S+\s+\S+.*|wait\s+\S+.*|done\s*|done_batch\s*|"
    r"ask_user\s+\S.*)\s*$"
)


def _log(msg: str) -> None:
    print(f"[planner] {msg}", file=sys.stderr)


def _provider_chain() -> list[tuple[str, str]]:
    raw = os.getenv("PLANNER_MODELS", DEFAULT_MODELS)
    chain = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        vendor, _, model = entry.partition(":")
        vendor = vendor.strip().lower()
        model = model.strip()
        if vendor in ("google", "gemini"):
            vendor = "google"
        if vendor in ("openrouter", "openrouter-ai"):
            vendor = "openrouter"
        if vendor in ("google", "openrouter") and model:
            chain.append((vendor, model))
    return chain or [("google", "gemini-3.5-flash-lite")]


def _google_call(model: str, prompt: str, img_b64: str, api_key: str) -> str:
    url = GEMINI_URL.format(model=model)
    body = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": img_b64}},
            ],
        }],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 1500},
    }
    headers = {"x-goog-api-key": api_key}
    with httpx.Client(timeout=TIMEOUT, transport=httpx.HTTPTransport(retries=MAX_RETRIES)) as c:
        r = c.post(url, json=body, headers=headers)
    r.raise_for_status()
    cands = r.json().get("candidates") or []
    parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    if not text.strip():
        raise ValueError("empty response text")
    return text.strip()


def _openrouter_call(model: str, prompt: str, img_b64: str, api_key: str) -> str:
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 1500,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
            ],
        }],
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    with httpx.Client(timeout=TIMEOUT, transport=httpx.HTTPTransport(retries=MAX_RETRIES)) as c:
        r = c.post(OPENROUTER_URL, json=body, headers=headers)
    r.raise_for_status()
    choices = r.json().get("choices") or []
    text = (choices[0].get("message") or {}).get("content", "") if choices else ""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty response text")
    return text.strip()


def _build_prompt(goal: str, history: list[str], ax_text: str,
                  step: int) -> str:
    hist_lines = []
    for h in history[-10:]:
        hist_lines.append(h[:200])
    hist = "\n".join(hist_lines) if hist_lines else "(none)"
    ax = ax_text[:1500] if ax_text else "(AX tree unavailable)"
    return (
        "You are a GUI automation planner for macOS. You control the "
        "computer via the commands below. Reply with ONLY command lines — "
        "no prose, no explanations, no markdown fences.\n\n"
        "COMMAND LANGUAGE (one command per line):\n"
        "  EXPECTED: <one-line expected outcome for this batch>   # MUST be first line\n"
        "  click_el <index|title-substring>   # click an accessibility element\n"
        "  click_xy <x> <y>                    # click screen coordinates\n"
        "  type <text>                         # type text into focused field\n"
        "  key <combo>                         # e.g. cmd+s, return, esc\n"
        "  scroll <dx> <dy>\n"
        "  wait <seconds>\n"
        "  done                                # task complete\n"
        "  done_batch                          # optional batch boundary marker\n"
        "  ask_user <question>                 # pause for human answer\n\n"
        "RULES:\n"
        "- First line MUST be 'EXPECTED: <one-line outcome for this batch>'.\n"
        "- Emit 3-5 commands per batch; end the batch after any action that "
        "changes the screen layout.\n"
        "- Use click_el with element index or title when possible; prefer "
        "coordinates only when AX info is missing.\n"
        "- 'done' only when the goal is fully achieved.\n\n"
        f"GOAL: {goal}\n\n"
        f"STEP: {step}\n\n"
        f"ACCESSIBILITY ELEMENTS:\n{ax}\n\n"
        f"RECENT HISTORY:\n{hist}\n\n"
        "The attached screenshot shows the current screen. Reply now with "
        "the next batch of commands only."
    )


def plan_next(goal: str, history: list[str], ax_text: str,
              screenshot_path: str, step: int) -> str:
    """Return raw planner text: EXPECTED: line + command lines."""
    prompt = _build_prompt(goal, history, ax_text, step)
    try:
        img = Path(screenshot_path).read_bytes()
    except OSError as e:
        raise PlannerExhausted(f"screenshot unreadable: {e}") from e
    if not img.startswith(b"\xff\xd8"):
        raise PlannerExhausted(f"screenshot is not a JPEG: {screenshot_path}")
    if len(img) > 4 * 1024 * 1024:
        _log(f"screenshot {len(img) // (1024 * 1024)}MB > 4MB; sending anyway (API limit 20MB)")
    img_b64 = base64.b64encode(img).decode()

    errors: list[str] = []
    keys = {
        "google": os.getenv("GEMINI_API_KEY"),
        "openrouter": os.getenv("OPENROUTER_API_KEY"),
    }
    for vendor, model in _provider_chain():
        api_key = keys.get(vendor)
        if not api_key:
            errors.append(f"{vendor}:{model}: missing API key")
            _log(f"skip {vendor}:{model} — no API key")
            continue
        try:
            if vendor == "google":
                text = _google_call(model, prompt, img_b64, api_key)
            else:
                text = _openrouter_call(model, prompt, img_b64, api_key)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            if code != 429 and code < 500:
                raise  # 4xx (auth/bad request) is a config error — don't mask it
            errors.append(f"{vendor}:{model}: HTTP {code}")
            _log(f"{vendor}:{model} failed HTTP {code} → next provider")
            continue
        except (httpx.TimeoutException, httpx.TransportError, ValueError) as e:
            errors.append(f"{vendor}:{model}: {type(e).__name__}: {e}")
            _log(f"{vendor}:{model} failed ({type(e).__name__}: {e}) → next provider")
            continue
        except Exception as e:  # malformed JSON etc.
            errors.append(f"{vendor}:{model}: {type(e).__name__}: {e}")
            _log(f"{vendor}:{model} failed ({type(e).__name__}: {e}) → next provider")
            continue

        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines or not lines[0].lstrip().upper().startswith("EXPECTED:"):
            errors.append(f"{vendor}:{model}: first line is not EXPECTED:")
            _log(f"{vendor}:{model} missing EXPECTED first line → next provider")
            continue
        if not all(_VALID_LINE_RE.match(ln) for ln in lines):
            errors.append(f"{vendor}:{model}: response contained non-command lines")
            _log(f"{vendor}:{model} returned non-command lines → next provider")
            continue
        return text

    raise PlannerExhausted("; ".join(errors) if errors else "no providers configured")
