#!/usr/bin/env python3
"""Prompt router: a UserPromptSubmit hook that asks a decision model two bounded questions.

1. Which lifecycle stage does this prompt belong to? -> hint Claude at the matching SOP.
2. Is the work wide and checkable? -> hint Claude to consider suggesting ultracode.

It only ever adds context; it never blocks a prompt. It does nothing at all (exit 0,
no output) when it is not configured, when the prompt looks like it holds a secret,
or when the API errors, times out or returns something unexpected.

Configure with the DECISION_* environment variables (see ~/.claude/tools/decision_client.py).
Wire it in with the settings snippet in the ClaudeThisIsTheWay README.

Evaluate against labeled prompts (one JSON object per line: {"prompt": ..., "stage": ...}):
  python3 ~/.claude/hooks/decision-router.py --eval labeled.jsonl
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import decision_client as dc  # noqa: E402  (path set above so the hook works from ~/.claude/hooks)

MAX_PROMPT_CHARS = 2000   # only the start of a prompt is sent
TIMEOUT_SECONDS = 3.0     # a slow API must never hold the prompt up for long
NONE_STAGE = "none"
HANDOFF = "Prompt router unsure of the lifecycle stage: decide it yourself from the SOP router in CLAUDE.md."

# stage key -> (what the model is told it means, the SOP Claude should consult)
STAGES = {
    "discovery": ("Defining the problem, users, goals, requirements or scope of a product or feature", "PRODUCT_BRIEF.md"),
    "design": ("UI, UX, screens, layouts, visual design or accessibility", "DESIGN_GUIDE.md"),
    "architecture": ("System structure, components, data model, cloud resources or diagrams", "ARCHITECTURE.md"),
    "build": ("Writing, changing, refactoring or debugging code, commits or pull requests", "ENGINEERING.md"),
    "verify": ("Testing, checking behaviour against requirements, or test scenarios", "TESTING.md"),
    "harden": ("Security review, vulnerabilities, compliance or scanning of the product", "SECURITY_ASSESSMENT.md"),
    "measure": ("Analytics, metrics, dashboards or measuring usage after release", "ANALYTICS.md"),
    NONE_STAGE: ("Conversation, a question about something else, or no lifecycle work", None),
}

GO_CORRECT = 0.90   # go/no-go: share of acted-on stages that are correct
GO_UNSURE = 0.25    # go/no-go: maximum share of "unsure" prompts
GO_P95_MS = 1000    # go/no-go: p95 latency in milliseconds
PRICE_PER_M_INPUT = float(os.environ.get("DECISION_PRICE_PER_M", "0.042"))  # USD per million input tokens


def questions():
    """The two bounded questions, with "cannot tell" added to the stage choice."""
    return dc.with_cannot_tell({
        "stage": {
            "type": "choice",
            "instructions": "Which software lifecycle stage is this request to a coding assistant mainly about?",
            "criteria": {k: v[0] for k, v in STAGES.items()},
        },
        "wide_checkable": {
            "type": "noul",
            "instructions": ("Does this request ask for work spread across many independent pieces "
                             "that can each be checked on their own, such as a codebase-wide audit, "
                             "a migration across many files, or research across many sources?"),
        },
    })


def route(cfg, prompt):
    """Return (context text or None, raw response). Raises dc.DecisionError on API failure."""
    qs = questions()
    resp = dc.call(cfg, prompt[:MAX_PROMPT_CHARS], qs, timeout=TIMEOUT_SECONDS)
    answers = resp["answers"]
    try:
        for name, q in qs.items():
            dc.check_answer(q, answers.get(name))
    except dc.Refusal:
        return HANDOFF, resp  # the model declined: leave the call to Claude
    stage = answers["stage"]
    lines = []
    stage_value, stage_conf = dc.value_of(stage), dc.confidence_of(stage)

    if stage_value == dc.CANNOT_TELL or stage_conf < cfg["threshold"]:
        lines.append(HANDOFF)
    elif stage_value != NONE_STAGE and stage_value in STAGES:
        lines.append("Prompt router: this looks like %s work (confidence %.2f). Consult ~/.claude/sop/%s."
                     % (stage_value.capitalize(), stage_conf, STAGES[stage_value][1]))

    wide = answers.get("wide_checkable")
    if wide and dc.value_of(wide) and dc.confidence_of(wide) >= cfg["threshold"]:
        lines.append("Prompt router: the work looks wide and checkable; consider suggesting a multi-agent "
                     "workflow (ultracode) per ENGINEERING.md 'Scale the agent to the task'.")

    return (" ".join(lines) or None), resp


def run_hook(stdin, stdout, env=None):
    """Hook entry point. Always returns 0; any problem means 'say nothing'."""
    env = os.environ if env is None else env
    try:
        event = json.load(stdin)
        prompt = event.get("prompt") or ""
    except (ValueError, AttributeError):
        return 0
    if not prompt.strip() or dc.looks_secret(prompt):
        return 0
    # Prompts in a project whose PRD declares classified data never leave the machine.
    if dc.blocking_classification(event.get("cwd"), env):
        return 0
    # The session id lets a main-key gateway probe run once per session, not on every prompt.
    try:
        cfg = dc.config_from_env(env, session_id=event.get("session_id"))
    except dc.DecisionError:
        return 0
    if cfg is None:
        return 0
    try:
        text, _ = route(cfg, prompt)
    except (dc.DecisionError, KeyError, TypeError, ValueError):
        return 0
    if text:
        json.dump({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}, stdout)
    return 0


def run_eval(path, env=None):
    """Score the router on labeled prompts and print the go/no-go result. Returns 0 on GO."""
    try:
        cfg = dc.config_from_env(env)
    except dc.Blocked as e:
        print(dc.BLOCKED_HINT % e)
        return 2
    if cfg is None:
        print("Not configured: set DECISION_MODEL plus either DECISION_ENDPOINT and DECISION_API_KEY, "
              "or a main-model gateway (ANTHROPIC_BASE_URL) that serves decisions.")
        return 2
    print("decision endpoint: %s  (%s config)" % (cfg["url"], cfg["source"]))
    total = acted = correct = unsure = errors = tokens = 0
    latencies = []
    pairs = []  # (confidence, was_correct) for every real stage answer, to check calibration
    with open(path) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    for row in rows:
        total += 1
        start = time.perf_counter()
        try:
            resp = dc.call(cfg, row["prompt"][:MAX_PROMPT_CHARS], questions(), timeout=TIMEOUT_SECONDS)
        except dc.Blocked as e:
            print(dc.BLOCKED_HINT % e)
            return 2
        except dc.DecisionError:
            errors += 1
            continue
        latencies.append((time.perf_counter() - start) * 1000)
        tokens += int((resp.get("usage") or {}).get("input_tokens", 0))
        stage = resp["answers"].get("stage")
        try:
            dc.check_answer(questions()["stage"], stage)
        except dc.Refusal:
            unsure += 1  # a refusal hands off to Claude, the same as "unsure"
            continue
        except dc.DecisionError:
            errors += 1
            continue
        value, conf = dc.value_of(stage), dc.confidence_of(stage)
        if value != dc.CANNOT_TELL:
            pairs.append((conf, value == row["stage"]))
        if value == dc.CANNOT_TELL or conf < cfg["threshold"]:
            unsure += 1
            continue
        acted += 1
        correct += int(value == row["stage"])

    latencies.sort()
    p50 = latencies[len(latencies) // 2] if latencies else 0.0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    correct_rate = correct / acted if acted else 0.0
    unsure_rate = unsure / total if total else 1.0
    go = bool(latencies) and errors == 0 and correct_rate >= GO_CORRECT and unsure_rate <= GO_UNSURE and p95 < GO_P95_MS

    print("prompts: %d  acted on: %d  unsure: %d  errors: %d" % (total, acted, unsure, errors))
    print("correct (of acted): %.1f%%  [need >= %.0f%%]" % (100 * correct_rate, 100 * GO_CORRECT))
    print("unsure rate: %.1f%%  [need <= %.0f%%]" % (100 * unsure_rate, 100 * GO_UNSURE))
    print("latency p50: %.0f ms  p95: %.0f ms  [need p95 < %d ms]" % (p50, p95, GO_P95_MS))
    print("input tokens: %d  est. cost: $%.6f  (threshold %.2f)" % (tokens, tokens / 1e6 * PRICE_PER_M_INPUT, cfg["threshold"]))
    print_calibration(pairs, total)
    print("RESULT: %s" % ("GO" if go else "NO-GO"))
    return 0 if go else 1


def print_calibration(pairs, total):
    """Print calibration error and a threshold sweep, and suggest the lowest threshold that meets the bar."""
    ece = dc.calibration_error(pairs)
    print("calibration error: %s  (0 = confidence matches accuracy)" % ("n/a" if ece is None else "%.3f" % ece))
    print("threshold  acts on  correct")
    suggested = None
    for t, coverage, accuracy in dc.threshold_sweep(pairs, total):
        print("  %.2f     %5.1f%%   %s" % (t, 100 * coverage, "  n/a" if accuracy is None else "%5.1f%%" % (100 * accuracy)))
        if suggested is None and accuracy is not None and accuracy >= GO_CORRECT and 1 - coverage <= GO_UNSURE:
            suggested = t
    print("suggested DECISION_THRESHOLD: %s" % (suggested if suggested is not None else "none meets the bar"))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--eval":
        sys.exit(run_eval(sys.argv[2]))
    sys.exit(run_hook(sys.stdin, sys.stdout))
