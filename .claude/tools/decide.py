#!/usr/bin/env python3
"""decide: run the same fixed-answer question(s) over many items with a decision model.

Domain-agnostic. Claude writes a question spec and an items file for the task at hand;
this tool never changes. When to use it (all four must hold) is in
~/.claude/sop/ENGINEERING.md, "Hand repeated fixed-answer judgments to a decision model".

  decide.py --spec spec.json --items items.jsonl --estimate
  decide.py --spec spec.json --items items.jsonl --out results.jsonl --pilot 20 [--labels labels.jsonl]
  decide.py --spec spec.json --items items.jsonl --out results.jsonl [--shuffle]

spec.json:  {"questions": {<name>: {"type": "noul"|"choice"|"score", "instructions": ..., "criteria": ...}},
             "thresholds": {"auto": 0.85, "escalate": 0.55}}
items.jsonl: one JSON object per line. "id" names the item (else its line number); "state" is what
             gets judged (else the whole object minus "id").
labels.jsonl (pilot only): {"id": ..., "answers": {<name>: <expected value>}} from Claude's own judgement.

Each result line: {"id", "bucket", "answers": {<name>: {"value", "confidence", "probabilities"}}, "reason"}
Buckets: auto (confident: act on it), escalate (Claude re-judges), human (low confidence or
"cannot tell": the operator decides), skipped (secret match, oversized or API failure: Claude handles it).
--shuffle asks each item twice with choice options in reverse order (twice the cost); an item whose
answer changes with the order is marked "order_sensitive" and never stays in auto.
With --labels, the pilot also reports calibration and suggests an "auto" threshold.
Configure with the DECISION_* environment variables (see decision_client.py).
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decision_client as dc  # noqa: E402

DEFAULT_THRESHOLDS = {"auto": 0.85, "escalate": 0.55}
MAX_ITEM_CHARS = 100000      # ~25k tokens: stays inside a 32k context with the questions
CHARS_PER_TOKEN = 4          # rough estimate for --estimate only
QUESTION_OVERHEAD_TOKENS = 150
TIMEOUT_SECONDS = 15.0
RETRIES_ON_429 = 4
PRICE_PER_M_INPUT = float(os.environ.get("DECISION_PRICE_PER_M", "0.042"))  # USD per million input tokens
PILOT_TARGET_AGREEMENT = 0.90  # the suggested "auto" threshold is the lowest one at or above this agreement


def load_items(path):
    """Yield (id, state) for each non-empty line of a JSONL file."""
    with open(path) as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            obj = json.loads(line)
            item_id = obj.get("id", n) if isinstance(obj, dict) else n
            if isinstance(obj, dict) and "state" in obj:
                state = obj["state"]
            elif isinstance(obj, dict):
                state = {k: v for k, v in obj.items() if k != "id"}
            else:
                state = obj
            yield item_id, state


def bucket_for(answers, thresholds):
    """The item's bucket is set by its least certain answer; any "cannot tell" goes to a human."""
    if any(a["value"] == dc.CANNOT_TELL for a in answers.values()):
        return "human"
    lowest = min(a["confidence"] for a in answers.values())
    if lowest >= thresholds["auto"]:
        return "auto"
    if lowest >= thresholds["escalate"]:
        return "escalate"
    return "human"


def has_choice(questions):
    return any(q.get("type") == "choice" for q in questions.values())


def ask(cfg, state, questions):
    """One validated request. Returns (raw answers, input tokens). Raises on any failure."""
    resp = dc.call(cfg, state, questions, timeout=TIMEOUT_SECONDS, retries=RETRIES_ON_429)
    # Validate every answer against its question before anything is used or written out.
    for name, q in questions.items():
        dc.check_answer(q, resp["answers"].get(name))
    return resp["answers"], int((resp.get("usage") or {}).get("input_tokens", 0))


def judge(cfg, state, questions, thresholds, shuffle=False):
    """Judge one item. Returns (result dict without id, input tokens used)."""
    text = state if isinstance(state, str) else json.dumps(state)
    if dc.looks_secret(text):
        return {"bucket": "skipped", "answers": {}, "reason": "matched a secret pattern; not sent"}, 0
    if len(text) > MAX_ITEM_CHARS:
        return {"bucket": "skipped", "answers": {}, "reason": "too long for the decision model"}, 0
    try:
        raw, tokens = ask(cfg, state, questions)
        answers = {name: {"value": dc.value_of(raw[name]),
                          "confidence": round(dc.confidence_of(raw[name]), 4),
                          "probabilities": dc.probabilities_of(q, raw[name])}
                   for name, q in questions.items()}
    except dc.Refusal:
        return {"bucket": "human", "answers": {}, "reason": "the model refused to answer"}, 0
    except dc.Blocked:
        raise  # every item would fail the same way: stop and say how to allow the host
    except (dc.DecisionError, KeyError, TypeError, ValueError) as e:
        return {"bucket": "skipped", "answers": {}, "reason": "API failure: %s" % e}, 0
    result = {"bucket": bucket_for(answers, thresholds), "answers": answers, "reason": None}

    if shuffle and has_choice(questions):
        # Ask again with choice options reversed; an answer that moves with the order isn't trustworthy.
        try:
            again, more = ask(cfg, state, dc.rotated(questions))
            tokens += more
            moved = [n for n, q in questions.items()
                     if q.get("type") == "choice" and dc.value_of(again[n]) != answers[n]["value"]]
            result["order_sensitive"] = bool(moved)
            if moved:
                result["reason"] = "answer changed with option order: %s" % ", ".join(moved)
        except (dc.DecisionError, KeyError, TypeError, ValueError):
            result["order_sensitive"] = None
            result["reason"] = "option-order check failed"
        if result["order_sensitive"] is not False and result["bucket"] == "auto":
            result["bucket"] = "escalate"
    return result, tokens


def matches(expected, value):
    """Does Claude's label agree with the model's value? Scores agree at the nearest level."""
    if isinstance(value, float) and not isinstance(expected, bool):
        return round(value) == int(expected)
    return expected == value


def estimate(items, questions, shuffle=False):
    """Print item count, estimated input tokens and cost; send nothing."""
    q_tokens = len(json.dumps(questions)) // CHARS_PER_TOKEN + QUESTION_OVERHEAD_TOKENS
    calls_per_item = 2 if shuffle and has_choice(questions) else 1
    count = tokens = 0
    for _, state in items:
        text = state if isinstance(state, str) else json.dumps(state)
        count += 1
        tokens += (len(text) // CHARS_PER_TOKEN + q_tokens) * calls_per_item
    print("items: %d  est. input tokens: %d  est. cost: $%.6f" % (count, tokens, tokens / 1e6 * PRICE_PER_M_INPUT))


def main(argv=None, env=None):
    ap = argparse.ArgumentParser(description="Run fixed-answer questions over many items with a decision model.")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--items", required=True)
    ap.add_argument("--out")
    ap.add_argument("--pilot", type=int, help="judge only the first N items")
    ap.add_argument("--labels", help="pilot only: Claude's own labels, to report agreement")
    ap.add_argument("--estimate", action="store_true", help="print count and cost, send nothing")
    ap.add_argument("--shuffle", action="store_true", help="re-ask choice questions with options reversed (2x cost)")
    args = ap.parse_args(argv)

    with open(args.spec) as f:
        spec = json.load(f)
    questions = dc.with_cannot_tell(spec["questions"])
    thresholds = dict(DEFAULT_THRESHOLDS, **spec.get("thresholds", {}))
    items = list(load_items(args.items))
    if args.pilot:
        items = items[:args.pilot]

    if args.estimate:
        estimate(items, questions, args.shuffle)
        return 0
    if not args.out:
        ap.error("--out is required unless --estimate is given")
    env = os.environ if env is None else env
    classification = dc.blocking_classification(os.getcwd(), env)
    if classification:
        print("Not sent: docs/PRD.md declares data classification %r. Judge the items yourself, or "
              "set DECISION_ALLOW_CLASSIFIED=1 only if the operator has approved the decision "
              "provider for that data." % classification, file=sys.stderr)
        return 4
    try:
        # Claude Code sets CLAUDE_CODE_SESSION_ID for Bash commands, equal to the hook's session_id,
        # so decide and the router share one main-key probe per session.
        cfg = dc.config_from_env(env, session_id=env.get("CLAUDE_CODE_SESSION_ID"))
    except dc.Blocked as e:
        print(dc.BLOCKED_HINT % e, file=sys.stderr)
        return 3
    if cfg is None:
        print("Not configured: set DECISION_MODEL plus either DECISION_ENDPOINT and DECISION_API_KEY, "
              "or a main-model gateway (ANTHROPIC_BASE_URL) that serves decisions.", file=sys.stderr)
        return 2
    if cfg["source"] == "main-key":
        print("Using the main model's gateway key for decisions: %s" % cfg["url"], file=sys.stderr)

    counts = {"auto": 0, "escalate": 0, "human": 0, "skipped": 0}
    tokens = 0
    results = {}
    with open(args.out, "w") as out:
        for item_id, state in items:
            try:
                result, used = judge(cfg, state, questions, thresholds, args.shuffle)
            except dc.Blocked as e:
                print(dc.BLOCKED_HINT % e, file=sys.stderr)
                return 3
            tokens += used
            counts[result["bucket"]] += 1
            results[item_id] = result
            out.write(json.dumps(dict(id=item_id, **result)) + "\n")

    print("items: %d  auto: %d  escalate: %d  human: %d  skipped: %d"
          % (len(items), counts["auto"], counts["escalate"], counts["human"], counts["skipped"]))
    print("input tokens: %d  est. cost: $%.6f  results: %s" % (tokens, tokens / 1e6 * PRICE_PER_M_INPUT, args.out))

    if args.labels:
        report_agreement(args.labels, results, questions)
    return 0


def report_agreement(labels_path, results, questions):
    """Compare with Claude's labels: agreement, calibration, and a suggested "auto" threshold per question."""
    pairs = {name: [] for name in questions}  # (confidence, agreed with Claude)
    with open(labels_path) as f:
        for line in f:
            if not line.strip():
                continue
            label = json.loads(line)
            got = results.get(label.get("id"))
            if not got or got["bucket"] == "skipped":
                continue
            for name, expected in (label.get("answers") or {}).items():
                if name in got["answers"]:
                    a = got["answers"][name]
                    pairs[name].append((a["confidence"], matches(expected, a["value"])))
    for name, ps in pairs.items():
        if not ps:
            continue
        hit = sum(1 for _, ok in ps if ok)
        ece = dc.calibration_error(ps)
        print("agreement with Claude on %s: %d/%d (%.0f%%)  calibration error: %.3f"
              % (name, hit, len(ps), 100.0 * hit / len(ps), ece))
        suggested = None
        for t, coverage, accuracy in dc.threshold_sweep(ps, len(ps)):
            print("  threshold %.2f  covers %5.1f%%  agrees %s"
                  % (t, 100 * coverage, " n/a" if accuracy is None else "%5.1f%%" % (100 * accuracy)))
            if suggested is None and accuracy is not None and accuracy >= PILOT_TARGET_AGREEMENT:
                suggested = t
        print("  suggested auto threshold for %s: %s"
              % (name, suggested if suggested is not None else "none reaches %.0f%%" % (100 * PILOT_TARGET_AGREEMENT)))


if __name__ == "__main__":
    sys.exit(main())
