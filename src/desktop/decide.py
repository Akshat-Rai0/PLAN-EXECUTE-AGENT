import json
import os
import sys
from dataclasses import dataclass
from typing import Literal

import httpx
from dotenv import load_dotenv

load_dotenv()

DEFAULT_DECIDER_MODELS = (
    "google:gemini-decision-1,"
    "openrouter:perplexity/pplx-decider-v1.3:free,"
    "openrouter:perplexity/pplx-decider-flash-v1.3:free,"
    "openrouter:nvidia/nemotron-3.5-decision-8b:free,"
    "local"
)

TIMEOUT = 20.0
MAX_ATTEMPTS = 2  # initial try + 1 retry


class MalformedDecision(ValueError):
    pass


@dataclass
class Question:
    name: str
    kind: Literal["noul", "choice", "score"]
    instructions: str
    options: list[str] | None = None   # choice only
    levels: list[str] | None = None    # score rubric


@dataclass
class Answer:
    name: str
    kind: str
    probability: float | None = None
    choice: str | None = None
    probabilities: dict[str, float] | None = None
    score: float | None = None
    confidence: float | None = None
    backend: str = ""


def _question_payload(q: Question) -> dict:
    payload = {"type": q.kind, "instructions": q.instructions}
    if q.kind == "choice":
        if not q.options:
            raise MalformedDecision(f"choice question {q.name!r} has no options")
        payload["criteria"] = {opt: opt for opt in q.options}
    elif q.kind == "score":
        if not q.levels:
            raise MalformedDecision(f"score question {q.name!r} has no levels")
        payload["criteria"] = list(q.levels)
    # noul: omit criteria — live probe showed criteria causes HTTP 400.
    return payload


_SENSITIVE_KEY_PARTS = ("key", "secret", "token", "password", "passwd", "credential")


def _serialize_state(state: dict) -> str:
    # Text-only by design: screenshot_path stays as a path note; no images
    # are sent to decision models in v1. Redact anything that looks like a
    # credential before it leaves the machine.
    safe = {
        k: ("<redacted>" if any(p in str(k).lower() for p in _SENSITIVE_KEY_PARTS) else v)
        for k, v in state.items()
    }
    return json.dumps(safe, default=str, separators=(",", ":"))


def _post_json(url: str, headers: dict, body: dict) -> dict:
    last_exc: Exception | None = None
    with httpx.Client(timeout=TIMEOUT) as client:
        for attempt in range(MAX_ATTEMPTS):
            try:
                resp = client.post(url, headers=headers, json=body)
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_exc = MalformedDecision(f"HTTP {resp.status_code}")
                    continue
                if 400 <= resp.status_code < 500:
                    # Non-retryable client error (auth, bad request) — fail
                    # this provider immediately with a clear message.
                    raise MalformedDecision(f"HTTP {resp.status_code}: {resp.text[:200]}")
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    raise MalformedDecision("non-object response")
                return data
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
            except httpx.HTTPStatusError as exc:
                last_exc = exc
    raise MalformedDecision(f"request failed: {last_exc}")


def _normalize_answer(q: Question, raw: dict, backend: str) -> Answer:
    if not isinstance(raw, dict):
        raise MalformedDecision(f"answer for {q.name!r} is not an object")
    ans = Answer(name=q.name, kind=q.kind, backend=backend)
    conf = raw.get("confidence")
    if isinstance(conf, (int, float)):
        ans.confidence = float(conf)

    if q.kind == "noul":
        val = raw.get("noul", raw.get("probability"))
        if isinstance(val, (int, float)):
            ans.probability = float(val)
        elif isinstance(raw.get("probabilities"), dict):
            probs = raw["probabilities"]
            t = probs.get("true", probs.get("True", 0.5))
            ans.probability = float(t)
        else:
            raise MalformedDecision(f"noul answer for {q.name!r} has no value")
    elif q.kind == "choice":
        choice = raw.get("choice")
        probs_raw = raw.get("probabilities")
        probs = {str(k): float(v) for k, v in probs_raw.items()
                 if isinstance(v, (int, float))} if isinstance(probs_raw, dict) else {}
        if isinstance(choice, str):
            ans.choice = choice
        elif probs:
            ans.choice = max(probs, key=probs.get)
        else:
            raise MalformedDecision(f"choice answer for {q.name!r} has no choice")
        if probs:
            ans.probabilities = probs
    elif q.kind == "score":
        val = raw.get("score")
        if isinstance(val, (int, float)):
            ans.score = float(val)
        else:
            probs = raw.get("probabilities")
            levels = q.levels or []
            numeric_probs = {k: v for k, v in probs.items()
                             if isinstance(v, (int, float))} \
                if isinstance(probs, dict) else {}
            if numeric_probs and levels:
                # argmax probability -> rubric level index
                best = max(numeric_probs, key=numeric_probs.get)
                try:
                    idx = int(best)
                except (TypeError, ValueError):
                    try:
                        idx = levels.index(str(best))
                    except ValueError:
                        idx = 0
                if 0 <= idx < len(levels):
                    ans.score = float(idx)
                else:
                    raise MalformedDecision(
                        f"score answer for {q.name!r} level index out of range")
            elif isinstance(val, str) and levels and val in levels:
                ans.score = float(levels.index(val))
            else:
                raise MalformedDecision(f"score answer for {q.name!r} has no score")
    return ans


def _extract_answers(data: dict, questions: list[Question], backend: str) -> dict[str, Answer]:
    answers_raw = data.get("answers")
    if not isinstance(answers_raw, dict) or not answers_raw:
        raise MalformedDecision("response missing 'answers'")
    out: dict[str, Answer] = {}
    for q in questions:
        if q.name not in answers_raw:
            raise MalformedDecision(f"missing answer for question {q.name!r}")
        out[q.name] = _normalize_answer(q, answers_raw[q.name], backend)
    return out


def _google_decide(model: str, state: dict, questions: list[Question]) -> dict[str, Answer]:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise MalformedDecision("GEMINI_API_KEY not set")
    q_payload = {q.name: _question_payload(q) for q in questions}
    body = {
        "model": model,
        "input": _serialize_state(state),
        "questions": q_payload,
    }
    data = _post_json(
        "https://generativelanguage.googleapis.com/v1beta/decisions",
        {"x-goog-api-key": key, "Content-Type": "application/json"},
        body,
    )
    return _extract_answers(data, questions, f"google:{model}")


def _openrouter_decide(model: str, state: dict, questions: list[Question]) -> dict[str, Answer]:
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise MalformedDecision("OPENROUTER_API_KEY not set")
    q_payload = {q.name: _question_payload(q) for q in questions}
    body = {
        "model": model,
        "state": state,
        "questions": q_payload,
    }
    data = _post_json(
        "https://openrouter.ai/api/v1/decisions",
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        body,
    )
    return _extract_answers(data, questions, f"openrouter:{model}")


def _local_decide(questions: list[Question]) -> dict[str, Answer]:
    # Pure-python floor: never raises, always answers every question.
    out: dict[str, Answer] = {}
    for q in questions:
        ans = Answer(name=q.name, kind=q.kind, backend="local")
        if q.kind == "noul":
            ans.probability = 0.5
        elif q.kind == "choice":
            opts = q.options or []
            ans.choice = "none" if "none" in opts else (opts[0] if opts else "none")
        elif q.kind == "score":
            levels = q.levels or []
            ans.score = float(len(levels) // 2) if levels else 0.0
        out[q.name] = ans
    return out


def _specs() -> list[str]:
    raw = os.getenv("DECIDER_MODELS", DEFAULT_DECIDER_MODELS)
    return [s.strip() for s in raw.split(",") if s.strip()]


def decide(state: dict, questions: list[Question]) -> dict[str, Answer]:
    """Batch all questions into ONE request per provider; fall through the
    DECIDER_MODELS chain on any failure; local heuristic is the floor.
    Never raises."""
    if not questions:
        return {}
    last_error: Exception | None = None
    for spec in _specs():
        vendor, _, model = spec.partition(":")
        try:
            if vendor == "google":
                return _google_decide(model, state, questions)
            if vendor == "openrouter":
                return _openrouter_decide(model, state, questions)
            if vendor == "local":
                return _local_decide(questions)
            raise MalformedDecision(f"unknown vendor {vendor!r}")
        except Exception as exc:  # noqa: BLE001 — fail-open to next provider
            last_error = exc
            print(f"[decide] {spec} failed: {exc}", file=sys.stderr)
    # Everything failed (shouldn't happen): return heuristic answers anyway.
    try:
        return _local_decide(questions)
    except Exception:
        out: dict[str, Answer] = {}
        for q in questions:
            ans = Answer(name=q.name, kind=q.kind, backend="fallback")
            if q.kind == "noul":
                ans.probability = 0.5
            elif q.kind == "choice":
                opts = q.options or []
                ans.choice = "none" if "none" in opts else (opts[0] if opts else "none")
            elif q.kind == "score":
                ans.score = float(len(q.levels or []) // 2)
            out[q.name] = ans
        return out
