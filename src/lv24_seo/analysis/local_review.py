"""Bounded explicit model adapters and legacy loopback review-only actions."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from lv24_seo.analysis.action_plan import build_action_plan
from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.core.errors import AUTH_REQUIRED, UPSTREAM_UNAVAILABLE, WRITE_DISABLED, SeoError

MAX_PROMPT_TOKENS = 4096
MAX_COMPLETION_TOKENS = 256
MAX_REQUEST_BYTES = 8000
MAX_RESPONSE_BYTES = 64000
DEADLINE_SECONDS = 30
_MODEL = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
_SYSTEM = (
    "Select review recommendations from the numbered catalogue. "
    "Prioritize observed failures, then missing evidence, then resolution review. "
    "Return only a JSON object with selection, a nonempty array of unique listed integers. "
    "Do not execute actions, invoke tools, add fields, or invent actions."
)


# Fixed HTTPS destinations; callers cannot inject endpoints, headers or proxy settings.
_CLOUD = {
    "openai": ("https://api.openai.com/v1/chat/completions", "LV24_SEO_OPENAI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "LV24_SEO_GROQ_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1/chat/completions", "LV24_SEO_MISTRAL_API_KEY"),
}


@dataclass(slots=True)
class ReviewAttempts:
    # Started means submission to the HTTP client, not provider delivery or billing.
    started: int = 0
    cloud_started: int = 0
    validated: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def start(self, provider: str) -> None:
        self.started += 1
        self.cloud_started += int(provider != "local")

    def record_validated(self, usage: dict[str, int]) -> None:
        self.validated += 1
        self.prompt_tokens += usage["prompt_tokens"]
        self.completion_tokens += usage["completion_tokens"]

    def failure_detail(self) -> dict[str, Any]:
        return {
            "model_http_attempts_started": self.started,
            "cloud_http_attempts_started": self.cloud_started,
            "validated_model_responses": self.validated,
            "cloud_billing_possible": self.cloud_started > 0,
            "all_started_responses_validated": self.started == self.validated,
            "validated_reported_usage": {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
            },
        }


@dataclass(frozen=True, slots=True)
class ReviewAdapter:
    provider: str
    model: str
    port: int = 1234

    def validate(self, *, allow_cloud: bool = False) -> None:
        if not isinstance(self.model, str) or not _MODEL.fullmatch(self.model):
            raise _invalid("invalid explicit review model")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise _invalid("invalid local model port")
        if self.provider == "local":
            return
        if self.provider not in _CLOUD or self.port != 1234:
            raise _invalid("unknown review provider or cloud port override")
        if allow_cloud is not True:
            raise SeoError(code=WRITE_DISABLED, message="cloud review requires explicit consent")

    def connection(self, *, allow_cloud: bool = False) -> tuple[str, dict[str, str]]:
        self.validate(allow_cloud=allow_cloud)
        if self.provider == "local":
            return f"http://127.0.0.1:{self.port}/v1/chat/completions", {}
        endpoint, env_name = _CLOUD[self.provider]
        key = os.environ.get(env_name, "")
        if not 1 <= len(key) <= 4096 or any(not 33 <= ord(c) <= 126 for c in key):
            raise SeoError(code=AUTH_REQUIRED, message=f"configure {env_name} for cloud review")
        return endpoint, {"Authorization": f"Bearer {key}"}


def _error() -> SeoError:
    return SeoError(
        code=UPSTREAM_UNAVAILABLE,
        message="local review model returned unavailable, invalid or over-budget evidence",
        next_action="check the trusted loopback server and compatible model; no fallback executed",
    )


def _client() -> httpx.Client:
    return httpx.Client(
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(10.0, connect=3.0),
        headers={"Accept-Encoding": "identity"},
    )


def _select(
    model: str,
    port: int,
    candidates: list[dict[str, Any]],
    *,
    provider: str = "local",
    allow_cloud: bool = False,
    context: list[dict[str, Any]] | None = None,
    role: str = "planner",
    attempts: ReviewAttempts | None = None,
) -> tuple[list[int], dict[str, int]]:
    endpoint, headers = ReviewAdapter(provider, model, port).connection(allow_cloud=allow_cloud)
    # No URLs, site text, opaque evidence IDs, user-provided prompt or tool definitions.
    public = [{"number": i + 1, "kind": a["kind"]} for i, a in enumerate(candidates)]
    system = _SYSTEM
    if context is not None:
        from lv24_seo.analysis.review_context import validate_contexts

        validate_contexts(context, len(candidates))
        if role not in {"planner", "reviewer"}:
            raise _invalid("invalid contextual review role")
        public = [{**item, **row} for item, row in zip(public, context, strict=True)]
        system = (
            "Select review recommendations supported by typed historical SEO evidence. "
            + (
                "Prioritize current failures and missing evidence over resolution review. "
                if role == "planner"
                else "Independently scrutinize evidence; reject unsupported or ambiguous actions. "
            )
            + "Unknown is not a pass. Incomplete graph is not proof of resolution. "
            "Return exactly one JSON key: selection, an array of unique listed integers. "
            "An empty array means abstain. Do not include an evidence or explanation key. "
            "No tools, free text, execution or invented actions."
        )
    request = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(public, separators=(",", ":"))},
        ],
        "max_tokens": MAX_COMPLETION_TOKENS,
        "temperature": 0,
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    if context is not None and provider == "local":
        request["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "review_selection",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "selection": {
                            "type": "array",
                            "items": {"type": "integer", "minimum": 1, "maximum": len(candidates)},
                            "maxItems": len(candidates),
                        }
                    },
                    "required": ["selection"],
                    "additionalProperties": False,
                },
            },
        }
    if provider in {"openai", "groq"}:
        request["max_completion_tokens"] = request.pop("max_tokens")
        if provider == "openai":
            request["store"] = False
    if len(json.dumps(request).encode()) > MAX_REQUEST_BYTES:
        raise _invalid("local model request exceeds byte budget")
    deadline = time.monotonic() + DEADLINE_SECONDS
    try:
        with _client() as client:
            if attempts is not None:
                attempts.start(provider)
            with client.stream("POST", endpoint, json=request, headers=headers) as response:
                if (
                    response.status_code != 200
                    or response.headers.get("content-encoding", "identity").lower() != "identity"
                ):
                    raise ValueError("response status or encoding")
                raw = bytearray()
                for chunk in response.iter_raw(chunk_size=4096):
                    if len(raw) + len(chunk) > MAX_RESPONSE_BYTES or time.monotonic() >= deadline:
                        raise ValueError("response budget")
                    raw.extend(chunk)
        if time.monotonic() >= deadline:
            raise ValueError("deadline")
        result = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(result, dict) or result.get("model") != model:
            raise ValueError("model identity")
        choices = result["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("choice count")
        choice = choices[0]
        if (
            type(choice["index"]) is not int
            or choice["index"] != 0
            or choice["finish_reason"] != "stop"
        ):
            raise ValueError("completion not stopped")
        message = choice["message"]
        if (
            message.get("role") != "assistant"
            or message.get("tool_calls")
            or message.get("function_call")
            or message.get("refusal")
        ):
            raise ValueError("unexpected tool or refusal")
        content = message["content"]
        if not isinstance(content, str) or len(content.encode()) > 4096:
            raise ValueError("content")
        selected = json.loads(content, object_pairs_hook=_unique_pairs)
        if not isinstance(selected, dict) or set(selected) != {"selection"}:
            raise ValueError("selection shape")
        ids = selected["selection"]
        if (
            not isinstance(ids, list)
            or not (0 if context is not None else 1) <= len(ids) <= len(candidates)
            or any(type(i) is not int or not 1 <= i <= len(candidates) for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("selection")
        usage = result["usage"]
        counts = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        if (
            any(type(v) is not int or v < 0 for v in counts.values())
            or counts["prompt_tokens"] > MAX_PROMPT_TOKENS
            or counts["completion_tokens"] > MAX_COMPLETION_TOKENS
            or counts["total_tokens"] != counts["prompt_tokens"] + counts["completion_tokens"]
        ):
            raise ValueError("reported token budget")
        if attempts is not None:
            attempts.record_validated(counts)
        return ids, counts
    except (
        httpx.HTTPError,
        httpx.StreamError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as exc:
        if provider != "local":
            # Never propagate provider body, HTTP exception, request headers or credential.
            raise SeoError(
                code=UPSTREAM_UNAVAILABLE,
                message="cloud review returned unavailable, invalid or over-budget evidence",
                next_action="check selected compatible model; no retry or fallback executed",
            ) from None
        raise _error() from exc


def review_with_local_model(
    db: Path,
    previous_id: int,
    current_id: int,
    url: str,
    *,
    model: str,
    port: int = 1234,
    depth: int = 1,
    page_limit: int = 30,
    max_actions: int = 10,
    strict: bool = False,
) -> dict[str, Any]:
    if (
        not isinstance(model, str)
        or not _MODEL.fullmatch(model)
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        raise _invalid("invalid explicit local model or port")
    initial = build_action_plan(
        db,
        previous_id,
        current_id,
        url,
        depth=depth,
        page_limit=page_limit,
        max_actions=max_actions,
        strict=strict,
    )
    data = initial["data"]
    candidates = data["candidates"]
    if not candidates or (strict and initial["meta"]["truncated"]):
        initial["data"]["local_model"] = {
            "model": model,
            "status": "skipped_no_candidates" if not candidates else "skipped_strict_incomplete",
            "usage": None,
        }
        return initial
    indices, usage = _select(model, port, candidates)
    proposal = json.dumps(
        {
            "version": 1,
            "graph_sha256": data["graph_sha256"],
            "catalogue_sha256": data["catalogue_sha256"],
            "action_ids": [candidates[i - 1]["id"] for i in indices],
        }
    ).encode()
    checked = build_action_plan(
        db,
        previous_id,
        current_id,
        url,
        proposal=proposal,
        depth=depth,
        page_limit=page_limit,
        max_actions=max_actions,
        strict=strict,
    )
    checked["data"]["budget"]["model_calls"] = 1
    checked["data"]["local_model"] = {
        "model": model,
        "status": "validated",
        "usage": usage,
        "max_prompt_tokens": MAX_PROMPT_TOKENS,
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
    }
    checked["meta"]["request_count"] = 1
    checked["meta"]["limitations"].extend(
        [
            "Single explicit loopback request; only numbered action kinds sent, no site text.",
            "Server-reported token counts are checked after inference, not a hard quota.",
            "Cooperative deadline and HTTP timeouts; no guarantee server stops computing.",
            "No retry, cloud fallback, model revision attestation, execution or writes.",
        ]
    )
    return checked
