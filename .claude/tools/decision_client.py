"""Shared client for decision-model APIs (the `/v1/systemone` shape).

Used by the prompt router hook (~/.claude/hooks/decision-router.py) and the bulk
`decide` tool (~/.claude/tools/decide.py). Standard ~/.claude/sop/ENGINEERING.md
("Hand repeated fixed-answer judgments to a decision model").

Configuration is environment-only, so nothing secret is ever written to a file:
  DECISION_MODEL      Deployment / model name (required in every mode)
  DECISION_ENDPOINT   Foundry resource endpoint, or another provider's base URL
  DECISION_API_KEY    API key
  DECISION_PROVIDER   "foundry" (default) or "systemone" (Jev and compatible APIs)
  DECISION_PATH       Optional path override, for gateways that serve the same request
                      shape somewhere else (e.g. OpenRouter's /api/v1/decisions)
  DECISION_THRESHOLD  Minimum confidence the router acts on (default 0.8)
  DECISION_CACHE_DIR  Where the main-key probe result is cached (default ~/.claude/cache)
  DECISION_ALLOW_CLASSIFIED  Set to 1 to send from a project whose docs/PRD.md declares a
                      classification above none / Official-Open (otherwise nothing is sent)

Two ways to be configured:
  1. Dedicated: DECISION_ENDPOINT + DECISION_API_KEY + DECISION_MODEL.
  2. Main model key: no DECISION_ENDPOINT/DECISION_API_KEY, but DECISION_MODEL is set and the
     main model goes through a gateway (ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN or
     ANTHROPIC_API_KEY). The gateway is probed for a decision endpoint once per session;
     if one answers, the main key is used for it. The key is only ever sent to the host it
     already belongs to, never to anthropic.com (which has no decision endpoint).
Anything else — or an endpoint that isn't https:// — means "not configured": callers do nothing.

Standard library only (Python 3.9+), so there is no third-party package to vet.
"""

import http.client
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# Provider presets: request path and how the API key is sent.
PROVIDERS = {
    "foundry": {"path": "/providers/microsoft/v1/systemone", "auth": "api-key"},
    "systemone": {"path": "/v1/systemone", "auth": "bearer"},
}
DEFAULT_PROVIDER = "foundry"
DEFAULT_THRESHOLD = 0.8

# Main-key mode: paths tried on the gateway's base URL, in order, and the probe itself.
MAIN_KEY_PROBE_PATHS = ("/v1/decisions", "/v1/systemone", "/typesafe/v1/systemone")
PROBE_TIMEOUT_SECONDS = 1.5
PROBE_STATE = "Hello there."
PROBE_QUESTIONS = {"probe": {"type": "noul", "instructions": "Is this text a greeting?"}}
CACHE_FILE = "decision-probe.json"
NO_DECISION_HOSTS = ("anthropic.com",)  # main-model hosts known to have no decision endpoint

# How a refused proxy tunnel shows up in urllib, e.g. from Claude Code's Bash sandbox.
PROXY_REFUSED = "Tunnel connection failed"
BLOCKED_HINT = ("A proxy refused the connection to %s. If this ran in Claude Code's Bash sandbox, "
                "approve the network request for that host when Claude Code asks (it lasts for the "
                "session), or run the command yourself with the ! prefix.")

# Data classification: a project whose docs/PRD.md declares anything else sends nothing
# unless the operator sets DECISION_ALLOW_CLASSIFIED=1 (see blocking_classification).
OPEN_CLASSIFICATIONS = ("none", "official-open")
PRD_FILE = os.path.join("docs", "PRD.md")
CLASSIFICATION_LINE = re.compile(r"(?im)^[ \t]*[-*]?[ \t]*classification[ \t]*:[ \t]*(.+?)[ \t]*$")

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
    # Keyword assignments. No leading \b, so prefixed names (DB_PASSWORD=, AZURE_OPENAI_API_KEY=)
    # match; the optional quotes cover JSON and quoted config ("password": "...").
    re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token|access[_-]?key)[\"']?\s*[:=]\s*[\"']?[^\s\"']{6,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"),                   # Authorization: Bearer ...
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),                               # Google API keys
    re.compile(r"\b[rs]k_(live|test)_[A-Za-z0-9]{16,}"),                    # Stripe keys
    re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),                                 # npm tokens
    re.compile(r"(?i)\b(AccountKey|SharedAccessKey)=[A-Za-z0-9+/=]{20,}"),  # Azure connection strings
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@]{4,}@"),         # user:pass@host URLs
]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect. urllib's default re-sends the auth header to whatever host a
    3xx names (even over http), so a gateway redirecting an unknown path to a login page
    would receive the key. A refused redirect surfaces as an HTTP 3xx error instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect)  # still honours proxy settings (e.g. the sandbox)


class DecisionError(Exception):
    """Any failure talking to the decision API; callers fail open on it."""


class Refusal(DecisionError):
    """The model declined to answer; callers route the item to a human (or to Claude)."""


class Blocked(DecisionError):
    """A proxy refused the connection (str(e) is the host); retrying won't help until it's allowed."""


def config_from_env(env=None, session_id=None):
    """Return the request config from the environment, or None when not configured.

    `session_id` lets the main-key probe run once per Claude Code session; without one
    the probe runs on every call (decide runs once, so that is one probe per run).
    Raises Blocked if a proxy refuses the probe, so the caller can say how to allow the host.
    """
    env = os.environ if env is None else env
    model = env.get("DECISION_MODEL", "").strip()
    if not model:
        return None
    try:
        threshold = float(env.get("DECISION_THRESHOLD", DEFAULT_THRESHOLD))
    except ValueError:
        threshold = DEFAULT_THRESHOLD
    path = env.get("DECISION_PATH", "").strip()
    if path and not path.startswith("/"):
        return None

    endpoint = env.get("DECISION_ENDPOINT", "").strip()
    key = env.get("DECISION_API_KEY", "").strip()
    if endpoint or key:
        # Dedicated config: both halves must be present; a half-set config is never guessed at.
        if not (endpoint and key) or not is_https(endpoint):
            return None
        provider = env.get("DECISION_PROVIDER", DEFAULT_PROVIDER).strip().lower() or DEFAULT_PROVIDER
        if provider not in PROVIDERS:
            return None
        preset = PROVIDERS[provider]
        return {"url": endpoint.rstrip("/") + (path or preset["path"]), "auth": preset["auth"],
                "key": key, "model": model, "threshold": threshold, "source": "dedicated"}
    return main_key_config(env, model, threshold, path, session_id)


def is_https(url):
    return url.lower().startswith("https://")


def main_key_config(env, model, threshold, path, session_id):
    """Reuse the main model's gateway key if that same gateway answers decision requests."""
    base = env.get("ANTHROPIC_BASE_URL", "").strip().rstrip("/")
    key = (env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY") or "").strip()
    if not (base and key) or not is_https(base):
        return None
    host = (urllib.parse.urlparse(base).hostname or "").lower()
    if not host or any(host == h or host.endswith("." + h) for h in NO_DECISION_HOSTS):
        return None  # the key's home has no decision endpoint, so it is never sent anywhere

    paths = [path] if path else list(MAIN_KEY_PROBE_PATHS)
    cache = read_cache(env)
    entry = cache.get(base)
    # The cache file is outside our control: only trust a path we would have probed ourselves,
    # so a tampered entry can never steer the key to another host (base + ".evil.test/...").
    if (session_id and isinstance(entry, dict) and entry.get("session") == session_id
            and entry.get("for_path") == path and entry.get("path") in [None] + paths):
        found = entry["path"]
    else:
        found = probe(base, key, model, paths)
        if session_id:
            cache[base] = {"session": session_id, "path": found, "for_path": path}
            write_cache(env, cache)
    if not found:
        return None
    return {"url": base + found, "auth": "bearer", "key": key, "model": model,
            "threshold": threshold, "source": "main-key"}


def probe(base, key, model, paths):
    """Return the first path on `base` that answers a well-formed decision request, or None."""
    for path in paths:
        cfg = {"url": base + path, "auth": "bearer", "key": key, "model": model}
        try:
            resp = call(cfg, PROBE_STATE, PROBE_QUESTIONS, timeout=PROBE_TIMEOUT_SECONDS)
            check_answer(PROBE_QUESTIONS["probe"], resp["answers"].get("probe"))
            return path
        except Refusal:
            return path  # a refusal is still a well-formed answer from a decision endpoint
        except Blocked:
            raise  # not an answer about the gateway, so it must not be cached as "no endpoint"
        except DecisionError:
            continue
    return None


def cache_path(env):
    return os.path.join(env.get("DECISION_CACHE_DIR") or os.path.expanduser("~/.claude/cache"), CACHE_FILE)


def read_cache(env):
    """The probe cache: {base_url: {"session", "path", "for_path"}}. Never holds a key."""
    try:
        with open(cache_path(env)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_cache(env, cache):
    try:
        os.makedirs(os.path.dirname(cache_path(env)), exist_ok=True)
        with open(cache_path(env), "w") as f:
            json.dump(cache, f)
    except OSError:
        pass  # no cache just means probing again next time


def blocking_classification(start_dir, env):
    """The project's declared data classification if it forbids sending, else None.

    Looks for docs/PRD.md in `start_dir` and then its parents. No PRD, no classification
    line, or the unfilled template placeholder means unclassified. A repo can only make
    this stricter (by declaring a classification), never send more than it would anyway.
    """
    if env.get("DECISION_ALLOW_CLASSIFIED") == "1" or not start_dir:
        return None
    d = os.path.abspath(start_dir)
    while True:
        try:
            with open(os.path.join(d, PRD_FILE), encoding="utf-8", errors="replace") as f:
                m = CLASSIFICATION_LINE.search(f.read(200000))
        except OSError:
            m = False  # no PRD here: keep looking upward
        if m is not False:
            if not m or m.group(1).startswith("<"):
                return None
            value = m.group(1).strip("*`_ ")
            return None if value.lower().replace(" ", "-").startswith(OPEN_CLASSIFICATIONS) else value
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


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
    headers = {"Content-Type": "application/json"}
    if cfg["auth"] == "api-key":
        headers["api-key"] = cfg["key"]
    else:
        headers["Authorization"] = "Bearer " + cfg["key"]
    body = json.dumps({"model": cfg["model"], "state": state, "questions": questions}).encode("utf-8")
    url = cfg["url"]

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with OPENER.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
                time.sleep(backoff * (2 ** attempt))
                continue
            raise DecisionError("HTTP %s" % e.code)
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
            if PROXY_REFUSED in str(e):
                raise Blocked(urllib.parse.urlparse(url).hostname or url)
            raise DecisionError(type(e).__name__)
        if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
            raise DecisionError("malformed response")
        return data
    raise DecisionError("rate limited")


def check_answer(question, answer):
    """Raise DecisionError unless `answer` is a well-formed answer to `question`.

    The response is untrusted: a choice must be one of the options we supplied, and every
    number (including each probability) must be finite and in range, so NaN or Infinity
    can't slip past a threshold. Only probabilities_of() passes probabilities on, keyed by
    labels we supplied, so no text the API invents reaches Claude.
    """
    kind = question.get("type")
    if isinstance(answer, dict) and answer.get("type") == "refusal":
        raise Refusal("model refused to answer")
    if not isinstance(answer, dict) or answer.get("type") != kind:
        raise DecisionError("answer type does not match question")
    try:
        if kind == "noul":
            ok = is_unit(answer["noul"])
        elif kind == "choice":
            ok = answer["choice"] in labels_of(question)
        elif kind == "score":
            levels = question.get("criteria") or []
            score = float(answer["score"])
            ok = math.isfinite(score) and 0.0 <= score <= max(len(levels) - 1, 0)
        else:
            ok = False
        if "confidence" in answer:
            ok = ok and is_unit(answer["confidence"])
        if "probabilities" in answer:
            probs = answer["probabilities"]
            ok = ok and isinstance(probs, dict) and all(is_unit(v) for v in probs.values())
    except (KeyError, TypeError, ValueError, ArithmeticError):
        ok = False
    if not ok:
        raise DecisionError("answer out of range for question")


def is_unit(x):
    """A finite number in [0, 1]. bool is excluded; NaN and Infinity fail."""
    if isinstance(x, bool):
        return False
    f = float(x)
    return math.isfinite(f) and 0.0 <= f <= 1.0


def labels_of(question):
    """The answer labels we supplied: choice options, or score levels by name or index."""
    criteria = question.get("criteria") or {}
    if question.get("type") == "choice":
        return list(criteria.keys() if isinstance(criteria, dict) else criteria)
    if question.get("type") == "score":
        return list(criteria) + [str(i) for i in range(len(criteria))]
    return []


def probabilities_of(question, answer):
    """The answer's probabilities, keeping only labels we supplied (call after check_answer)."""
    probs = answer.get("probabilities")
    if not isinstance(probs, dict):
        return None
    return {k: float(probs[k]) for k in labels_of(question) if k in probs}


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
