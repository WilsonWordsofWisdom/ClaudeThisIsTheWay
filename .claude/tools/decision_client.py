"""Shared client for decision-model APIs (the `/v1/systemone` shape).

Used by the prompt router hook (~/.claude/hooks/decision-router.py) and the bulk
`decide` tool (~/.claude/tools/decide.py). Standard ~/.claude/sop/ENGINEERING.md
("Hand repeated fixed-answer judgments to a decision model").

Configuration is environment-only, so nothing secret is ever written to a file:
  DECISION_ENDPOINT   Foundry resource endpoint, or another provider's base URL
  DECISION_API_KEY    API key
  DECISION_MODEL      Deployment / model name
  DECISION_PROVIDER   "foundry" (default) or "systemone" (Jev and compatible APIs)
  DECISION_THRESHOLD  Minimum confidence the router acts on (default 0.8)
Unset endpoint, key or model means "not configured": callers do nothing. So does an
endpoint that isn't https:// — the key and the text would otherwise travel unencrypted.

Standard library only (Python 3.9+), so there is no third-party package to vet.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request

# Provider presets: request path and how the API key is sent.
PROVIDERS = {
    "foundry": {"path": "/providers/microsoft/v1/systemone", "auth": "api-key"},
    "systemone": {"path": "/v1/systemone", "auth": "bearer"},
}
DEFAULT_PROVIDER = "foundry"
DEFAULT_THRESHOLD = 0.8

# The label added to every choice question so the model never has to force a pick.
CANNOT_TELL = "cannot_tell"
CANNOT_TELL_TEXT = "Not enough information to decide"

# Obvious secret shapes. A match means the text is never sent anywhere.
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                          # AWS access key id
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),                # GitHub tokens
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),              # Slack tokens
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),                     # sk- style API keys
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),  # JWT
    re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}"),
    re.compile(r"(?i)\b(AccountKey|SharedAccessKey)=[A-Za-z0-9+/=]{20,}"),  # Azure connection strings
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@]{4,}@"),         # user:pass@host URLs
]


class DecisionError(Exception):
    """Any failure talking to the decision API; callers fail open on it."""


def config_from_env(env=None):
    """Return the provider config from the environment, or None when not configured."""
    env = os.environ if env is None else env
    endpoint = env.get("DECISION_ENDPOINT", "").strip()
    key = env.get("DECISION_API_KEY", "").strip()
    model = env.get("DECISION_MODEL", "").strip()
    if not (endpoint and key and model):
        return None
    if not endpoint.lower().startswith("https://"):
        return None  # never send the key or the text over plain HTTP
    provider = env.get("DECISION_PROVIDER", DEFAULT_PROVIDER).strip().lower() or DEFAULT_PROVIDER
    if provider not in PROVIDERS:
        return None  # an unknown provider is treated as unconfigured, never guessed at
    try:
        threshold = float(env.get("DECISION_THRESHOLD", DEFAULT_THRESHOLD))
    except ValueError:
        threshold = DEFAULT_THRESHOLD
    return {"endpoint": endpoint.rstrip("/"), "key": key, "model": model,
            "provider": provider, "threshold": threshold}


def looks_secret(text):
    """True if the text contains something shaped like a credential."""
    return any(p.search(text) for p in SECRET_PATTERNS)


def with_cannot_tell(questions):
    """Copy of `questions` with a "cannot tell" option added to every choice question."""
    out = {}
    for name, q in questions.items():
        q = dict(q)
        if q.get("type") == "choice":
            criteria = q.get("criteria")
            if isinstance(criteria, dict) and CANNOT_TELL not in criteria:
                q["criteria"] = dict(criteria, **{CANNOT_TELL: CANNOT_TELL_TEXT})
            elif isinstance(criteria, list) and CANNOT_TELL not in criteria:
                q["criteria"] = criteria + [CANNOT_TELL]
        out[name] = q
    return out


def call(cfg, state, questions, timeout=3.0, retries=0, backoff=1.0):
    """POST one decision request and return the parsed response.

    Retries only on HTTP 429 (rate limited), with exponential backoff. Raises
    DecisionError on every other failure so callers can fail open.
    """
    preset = PROVIDERS[cfg["provider"]]
    headers = {"Content-Type": "application/json"}
    if preset["auth"] == "api-key":
        headers["api-key"] = cfg["key"]
    else:
        headers["Authorization"] = "Bearer " + cfg["key"]
    body = json.dumps({"model": cfg["model"], "state": state, "questions": questions}).encode("utf-8")
    url = cfg["endpoint"] + preset["path"]

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
                time.sleep(backoff * (2 ** attempt))
                continue
            raise DecisionError("HTTP %s" % e.code)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise DecisionError(type(e).__name__)
        if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
            raise DecisionError("malformed response")
        return data
    raise DecisionError("rate limited")


def check_answer(question, answer):
    """Raise DecisionError unless `answer` is a well-formed answer to `question`.

    The response is untrusted: a choice must be one of the options we supplied and
    probabilities must lie in [0, 1], so nothing the API invents reaches Claude.
    """
    kind = question.get("type")
    if not isinstance(answer, dict) or answer.get("type") != kind:
        raise DecisionError("answer type does not match question")
    try:
        if kind == "noul":
            ok = 0.0 <= float(answer["noul"]) <= 1.0
        elif kind == "choice":
            criteria = question.get("criteria") or {}
            options = criteria.keys() if isinstance(criteria, dict) else criteria
            ok = answer["choice"] in options
        elif kind == "score":
            levels = question.get("criteria") or []
            ok = 0.0 <= float(answer["score"]) <= max(len(levels) - 1, 0)
        else:
            ok = False
        if "confidence" in answer:
            ok = ok and 0.0 <= float(answer["confidence"]) <= 1.0
    except (KeyError, TypeError, ValueError):
        ok = False
    if not ok:
        raise DecisionError("answer out of range for question")


def value_of(answer):
    """The decided value: True/False for noul, the option for choice, the number for score."""
    kind = answer.get("type")
    if kind == "noul":
        return float(answer["noul"]) >= 0.5
    if kind == "choice":
        return answer["choice"]
    if kind == "score":
        return float(answer["score"])
    raise KeyError("unknown answer type: %r" % kind)


SWEEP_THRESHOLDS = (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)
CALIBRATION_BINS = 5


def calibration_error(pairs, bins=CALIBRATION_BINS):
    """Expected calibration error over (confidence, was_correct) pairs.

    0 means confidence matches accuracy exactly (0.8 confident -> right 80% of the time);
    larger means the model's confidence can't be taken at face value.
    """
    if not pairs:
        return None
    total, err = len(pairs), 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        group = [(c, ok) for c, ok in pairs if lo <= c < hi or (b == bins - 1 and c == 1.0)]
        if group:
            avg_conf = sum(c for c, _ in group) / len(group)
            accuracy = sum(1 for _, ok in group if ok) / len(group)
            err += len(group) / total * abs(avg_conf - accuracy)
    return err


def threshold_sweep(pairs, total, thresholds=SWEEP_THRESHOLDS):
    """For each threshold: (threshold, share of all `total` items acted on, accuracy of those acted on).

    `pairs` are (confidence, was_correct) for items that got a real answer; anything else
    (errors, "cannot tell") counts toward `total` but is never acted on.
    """
    rows = []
    for t in thresholds:
        acted = [ok for c, ok in pairs if c >= t]
        coverage = len(acted) / total if total else 0.0
        accuracy = sum(acted) / len(acted) if acted else None
        rows.append((t, coverage, accuracy))
    return rows


def rotated(questions):
    """Copy of `questions` with each choice question's options in reverse order.

    Asking twice in different orders exposes answers that depend on option position.
    Score levels are an ordered scale, so they are left alone.
    """
    out = {}
    for name, q in questions.items():
        q = dict(q)
        criteria = q.get("criteria")
        if q.get("type") == "choice":
            if isinstance(criteria, dict):
                q["criteria"] = dict(reversed(list(criteria.items())))
            elif isinstance(criteria, list):
                q["criteria"] = list(reversed(criteria))
        out[name] = q
    return out


def confidence_of(answer):
    """How sure the model is of `value_of(answer)`, from 0 to 1."""
    if answer.get("type") == "noul":
        p = float(answer["noul"])
        return max(p, 1.0 - p)
    if "confidence" in answer:
        return float(answer["confidence"])
    probs = answer.get("probabilities") or {}
    return max((float(v) for v in probs.values()), default=0.0)
