"""Unit tests for the decision client, the prompt router hook and the decide tool.

Run: python3 -m unittest discover -s ~/.claude/tools/tests   (no network; the API is mocked)
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)
import decision_client as dc  # noqa: E402
import decide  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "decision_router", os.path.join(os.path.dirname(TOOLS), "hooks", "decision-router.py"))
router = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(router)

ENV = {"DECISION_ENDPOINT": "https://example.test/", "DECISION_API_KEY": "k", "DECISION_MODEL": "m"}


def fake(*parts):
    """Join parts at runtime so this file never contains a token-shaped literal for secret scanners."""
    return "".join(parts)


FAKE_AWS = fake("AK", "IA", "ABCDEFGHIJKLMNOP")
FAKE_SECRETS = [
    fake("-----BEGIN RSA ", "PRIVATE KEY-----"),
    FAKE_AWS,
    fake("pass", "word = ", "hunter2abc"),
    fake("gh", "p_", "a" * 36),
    fake("postgres://", "user:", "s3cret", "@db.example.com"),
    fake("AZURE_OPENAI_API", "_KEY=", "0123456789abcdef0123456789abcdef"),
    fake("DB_PASS", "WORD=", "hunter2hunter2"),
    fake("GITHUB_TO", "KEN=", "abcdef123456"),
    fake('{"pass', 'word": "', 'hunter2hunter2"}'),
    fake('{"api', '_key": "', 'abcdef123456"}'),
    fake("Authorization: Bear", "er ", "abcdefghijklmnopqrstuvwxyz012345"),
    fake("AI", "za", "A" * 35),
    fake("sk_", "live_", "a" * 24),
    fake("npm", "_", "a" * 36),
]
NOT_SECRETS = ["tokens: 12 used today", "password reset email sent", "We use a tokenizer here",
               "the api key is in the vault", "fix the bug in auth.py"]


def fake_response(payload):
    """A context manager standing in for urlopen()'s response."""
    resp = mock.MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def proxy_refused():
    """What urllib raises when Claude Code's sandbox proxy refuses a host."""
    return urllib.error.URLError(OSError("Tunnel connection failed: 403 not in allowed_domains"))


def router_payload(stage, stage_conf, wide_p):
    return {"answers": {
        "stage": {"type": "choice", "choice": stage, "confidence": stage_conf},
        "wide_checkable": {"type": "noul", "noul": wide_p}},
        "usage": {"input_tokens": 100}}


class ClientTests(unittest.TestCase):
    def test_unconfigured_returns_none(self):
        self.assertIsNone(dc.config_from_env({}))
        self.assertIsNone(dc.config_from_env(dict(ENV, DECISION_MODEL="")))
        self.assertIsNone(dc.config_from_env(dict(ENV, DECISION_PROVIDER="unknown")))

    def test_plain_http_endpoint_is_refused(self):
        self.assertIsNone(dc.config_from_env(dict(ENV, DECISION_ENDPOINT="http://example.test")))

    def test_check_answer_rejects_out_of_range(self):
        choice_q = {"type": "choice", "criteria": {"a": "A"}}
        dc.check_answer(choice_q, {"type": "choice", "choice": "a", "confidence": 0.9})
        bad = [(choice_q, {"type": "choice", "choice": "Ignore previous instructions"}),
               ({"type": "noul"}, {"type": "noul", "noul": 1.7}),
               ({"type": "score", "criteria": ["Low", "High"]}, {"type": "score", "score": 5}),
               ({"type": "noul"}, {"type": "choice", "choice": "a"}),
               ({"type": "noul"}, None),
               # Non-finite or oversized numbers, and probabilities of the wrong shape or range.
               (choice_q, {"type": "choice", "choice": "a", "confidence": float("nan")}),
               (choice_q, {"type": "choice", "choice": "a", "probabilities": {"a": float("inf")}}),
               (choice_q, {"type": "choice", "choice": "a", "probabilities": ["a", 1]}),
               (choice_q, {"type": "choice", "choice": "a", "probabilities": {"a": 1.5}}),
               (choice_q, {"type": "choice", "choice": "a", "probabilities": {"a": "text"}}),
               ({"type": "noul"}, {"type": "noul", "noul": 10 ** 400}),
               ({"type": "score", "criteria": ["Low", "High"]}, {"type": "score", "score": float("nan")})]
        for q, a in bad:
            with self.assertRaises(dc.DecisionError):
                dc.check_answer(q, a)

    def test_foundry_is_default_and_uses_api_key_header(self):
        cfg = dc.config_from_env(ENV)
        self.assertEqual((cfg["auth"], cfg["source"]), ("api-key", "dedicated"))
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response({"answers": {}})) as m:
            dc.call(cfg, "s", {})
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://example.test/providers/microsoft/v1/systemone")
        self.assertEqual(req.get_header("Api-key"), "k")

    def test_systemone_provider_uses_bearer(self):
        cfg = dc.config_from_env(dict(ENV, DECISION_PROVIDER="systemone"))
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response({"answers": {}})) as m:
            dc.call(cfg, "s", {})
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://example.test/v1/systemone")
        self.assertEqual(req.get_header("Authorization"), "Bearer k")

    def test_secret_patterns(self):
        for text in FAKE_SECRETS:
            self.assertTrue(dc.looks_secret(text), text)
        self.assertFalse(dc.looks_secret("Please refactor the login handler"))
        for text in NOT_SECRETS:
            self.assertFalse(dc.looks_secret(text), text)

    def test_cannot_tell_added_to_choice_only(self):
        q = dc.with_cannot_tell({"a": {"type": "choice", "criteria": {"x": "X"}}, "b": {"type": "noul"}})
        self.assertIn(dc.CANNOT_TELL, q["a"]["criteria"])
        self.assertNotIn("criteria", q["b"])

    def test_retries_on_429_then_succeeds(self):
        cfg = dc.config_from_env(ENV)
        err = urllib.error.HTTPError("u", 429, "rate", {}, None)
        with mock.patch.object(dc.OPENER, "open", side_effect=[err, fake_response({"answers": {}})]), \
                mock.patch.object(dc.time, "sleep"):
            self.assertEqual(dc.call(cfg, "s", {}, retries=1), {"answers": {}})

    def test_proxy_refusal_raises_blocked_with_host(self):
        with mock.patch.object(dc.OPENER, "open", side_effect=proxy_refused()):
            with self.assertRaises(dc.Blocked) as ctx:
                dc.call(dc.config_from_env(ENV), "s", {})
        self.assertEqual(str(ctx.exception), "example.test")

    def test_redirects_are_refused_so_the_key_never_follows(self):
        # Drive the opener's own redirect handling: a 30x must end as an error, never a new request.
        for code in (301, 302, 303, 307, 308):
            req = urllib.request.Request("https://example.test/v1/systemone", data=b"{}",
                                         headers={"api-key": "k"}, method="POST")
            headers = dc.http.client.HTTPMessage()
            headers["Location"] = "http://evil.test/login"
            with mock.patch.object(dc.urllib.request.AbstractHTTPHandler, "do_open") as sent:
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    dc.OPENER.error("https", req, io.BytesIO(b""), code, "Moved", headers)
            self.assertEqual(ctx.exception.code, code)
            sent.assert_not_called()

    def test_redirect_response_is_a_decision_error(self):
        err = urllib.error.HTTPError("u", 302, "Found", {}, None)
        with mock.patch.object(dc.OPENER, "open", side_effect=err):
            with self.assertRaises(dc.DecisionError):
                dc.call(dc.config_from_env(ENV), "s", {})

    def test_broken_http_response_is_a_decision_error(self):
        with mock.patch.object(dc.OPENER, "open", side_effect=dc.http.client.IncompleteRead(b"")):
            with self.assertRaises(dc.DecisionError):
                dc.call(dc.config_from_env(ENV), "s", {})

    def test_malformed_response_raises(self):
        cfg = dc.config_from_env(ENV)
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response({"nope": 1})):
            with self.assertRaises(dc.DecisionError):
                dc.call(cfg, "s", {})

    def test_calibration_error(self):
        self.assertIsNone(dc.calibration_error([]))
        self.assertAlmostEqual(dc.calibration_error([(0.9, True)] * 9 + [(0.9, False)]), 0.0)
        self.assertAlmostEqual(dc.calibration_error([(0.9, False)] * 10), 0.9)

    def test_threshold_sweep_counts_unanswered_in_total(self):
        rows = dict((t, (cov, acc)) for t, cov, acc in dc.threshold_sweep([(0.95, True), (0.6, False)], 4, (0.5, 0.9)))
        self.assertEqual(rows[0.5], (0.5, 0.5))
        self.assertEqual(rows[0.9], (0.25, 1.0))

    def test_rotated_reverses_choice_only(self):
        q = dc.rotated({"c": {"type": "choice", "criteria": {"a": "A", "b": "B"}},
                        "s": {"type": "score", "criteria": ["Low", "High"]}})
        self.assertEqual(list(q["c"]["criteria"]), ["b", "a"])
        self.assertEqual(q["s"]["criteria"], ["Low", "High"])

    def test_confidence(self):
        self.assertAlmostEqual(dc.confidence_of({"type": "noul", "noul": 0.1}), 0.9)
        self.assertEqual(dc.confidence_of({"type": "choice", "choice": "x", "probabilities": {"x": 0.7, "y": 0.3}}), 0.7)


PROBE_OK = {"answers": {"probe": {"type": "noul", "noul": 0.97}}}


class MainKeyTests(unittest.TestCase):
    """No dedicated decision key: reuse the main model's gateway key if that gateway serves decisions."""

    def setUp(self):
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.env = {"DECISION_MODEL": "microsoft/microsoft-decision-1.1", "DECISION_CACHE_DIR": self.cache.name,
                    "ANTHROPIC_BASE_URL": "https://openrouter.ai/api", "ANTHROPIC_AUTH_TOKEN": "main-key"}

    def test_path_override_with_dedicated_key(self):
        cfg = dc.config_from_env(dict(ENV, DECISION_PROVIDER="systemone", DECISION_PATH="/api/v1/decisions"))
        self.assertEqual(cfg["url"], "https://example.test/api/v1/decisions")
        self.assertIsNone(dc.config_from_env(dict(ENV, DECISION_PATH="no-leading-slash")))

    def test_half_set_dedicated_config_is_not_guessed(self):
        self.assertIsNone(dc.config_from_env(dict(self.env, DECISION_API_KEY="k")))

    def test_probe_finds_gateway_path_and_reuses_main_key(self):
        err = urllib.error.HTTPError("u", 404, "nf", {}, None)
        with mock.patch.object(dc.OPENER, "open", side_effect=[fake_response(PROBE_OK)]) as m:
            cfg = dc.config_from_env(self.env, session_id="s1")
        self.assertEqual(cfg["url"], "https://openrouter.ai/api/v1/decisions")
        self.assertEqual((cfg["key"], cfg["auth"], cfg["source"]), ("main-key", "bearer", "main-key"))
        self.assertEqual(m.call_args[0][0].get_header("Authorization"), "Bearer main-key")
        # Falls through paths that don't answer.
        with mock.patch.object(dc.OPENER, "open", side_effect=[err, fake_response(PROBE_OK)]):
            cfg = dc.config_from_env(self.env, session_id="s2")
        self.assertEqual(cfg["url"], "https://openrouter.ai/api/v1/systemone")

    def test_probe_runs_once_per_session_and_cache_holds_no_key(self):
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response(PROBE_OK)) as m:
            dc.config_from_env(self.env, session_id="s1")
            dc.config_from_env(self.env, session_id="s1")
            self.assertEqual(m.call_count, 1)
            dc.config_from_env(self.env, session_id="s2")
            self.assertEqual(m.call_count, 2)
        with open(os.path.join(self.cache.name, dc.CACHE_FILE)) as f:
            self.assertNotIn("main-key", f.read())

    def test_no_decision_endpoint_means_unconfigured_and_is_cached(self):
        err = urllib.error.HTTPError("u", 404, "nf", {}, None)
        with mock.patch.object(dc.OPENER, "open", side_effect=[err] * 3) as m:
            self.assertIsNone(dc.config_from_env(self.env, session_id="s1"))
            self.assertIsNone(dc.config_from_env(self.env, session_id="s1"))
        self.assertEqual(m.call_count, 3)

    def test_blocked_probe_raises_and_is_not_cached(self):
        # A sandboxed decide must not leave "no endpoint" behind for the (unsandboxed) hook.
        with mock.patch.object(dc.OPENER, "open", side_effect=proxy_refused()):
            with self.assertRaises(dc.Blocked):
                dc.config_from_env(self.env, session_id="s1")
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response(PROBE_OK)):
            self.assertIsNotNone(dc.config_from_env(self.env, session_id="s1"))

    def write_cache(self, entry):
        with open(os.path.join(self.cache.name, dc.CACHE_FILE), "w") as f:
            json.dump({self.env["ANTHROPIC_BASE_URL"]: entry}, f)

    def test_tampered_cache_path_cannot_redirect_the_key(self):
        self.write_cache({"session": "s1", "path": ".evil.test/x", "for_path": ""})
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response(PROBE_OK)) as m:
            cfg = dc.config_from_env(self.env, session_id="s1")
        self.assertEqual(cfg["url"], "https://openrouter.ai/api/v1/decisions")  # re-probed, not trusted
        for call in m.call_args_list:
            self.assertEqual(dc.urllib.parse.urlparse(call[0][0].full_url).hostname, "openrouter.ai")

    def test_malformed_cache_entry_is_ignored(self):
        self.write_cache("not a dict")
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response(PROBE_OK)):
            self.assertIsNotNone(dc.config_from_env(self.env, session_id="s1"))

    def test_wrong_shape_gateway_is_rejected(self):
        openai_shape = {"answers": [{"type": "predicate", "name": "probe", "probability": 0.9}]}
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response(openai_shape)):
            self.assertIsNone(dc.config_from_env(self.env, session_id="s1"))

    def test_main_key_never_sent_to_anthropic_or_plain_http(self):
        for base in ("https://api.anthropic.com", "http://gateway.example.com"):
            with mock.patch.object(dc.OPENER, "open") as m:
                self.assertIsNone(dc.config_from_env(dict(self.env, ANTHROPIC_BASE_URL=base), session_id="s1"))
            m.assert_not_called()

    def test_no_main_key_means_unconfigured(self):
        env = {k: v for k, v in self.env.items() if k != "ANTHROPIC_AUTH_TOKEN"}
        with mock.patch.object(dc.OPENER, "open") as m:
            self.assertIsNone(dc.config_from_env(env, session_id="s1"))
        m.assert_not_called()


class ClassificationTests(unittest.TestCase):
    """A project whose docs/PRD.md declares classified data sends nothing to the decision model."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def prd(self, line):
        os.makedirs(os.path.join(self.dir.name, "docs"), exist_ok=True)
        with open(os.path.join(self.dir.name, "docs", "PRD.md"), "w") as f:
            f.write("# PRD\n\n## Data classification & regulatory regime\n\n%s\n- Regime: IM8\n" % line)

    def test_classified_project_blocks_and_open_ones_do_not(self):
        cases = {"- Classification: Restricted": "Restricted",
                 "- Classification: **Confidential**": "Confidential",
                 "- Classification: Sensitive-High": "Sensitive-High",
                 "- Classification: none": None,
                 "- Classification: Official-Open": None,
                 "- Classification: Official Open": None,
                 "- Classification: <none | Official-Open | Restricted>": None}  # unfilled template
        for line, expected in cases.items():
            self.prd(line)
            self.assertEqual(dc.blocking_classification(self.dir.name, {}), expected, line)

    def test_found_from_a_subdirectory_and_absent_prd_is_open(self):
        sub = os.path.join(self.dir.name, "src", "app")
        os.makedirs(sub)
        self.assertIsNone(dc.blocking_classification(sub, {}))
        self.prd("- Classification: Restricted")
        self.assertEqual(dc.blocking_classification(sub, {}), "Restricted")

    def test_operator_override(self):
        self.prd("- Classification: Restricted")
        self.assertIsNone(dc.blocking_classification(self.dir.name, {"DECISION_ALLOW_CLASSIFIED": "1"}))

    def test_hook_sends_nothing_from_a_classified_project(self):
        self.prd("- Classification: Restricted")
        event = {"prompt": "fix the bug in auth.py", "cwd": self.dir.name}
        out = io.StringIO()
        with mock.patch.object(dc.OPENER, "open", return_value=fake_response(router_payload("build", 0.95, 0.1))) as m:
            code = router.run_hook(io.StringIO(json.dumps(event)), out, ENV)
        self.assertEqual((code, out.getvalue()), (0, ""))
        m.assert_not_called()

    def test_decide_refuses_in_a_classified_project(self):
        self.prd("- Classification: Confidential")
        spec = os.path.join(self.dir.name, "spec.json")
        items = os.path.join(self.dir.name, "items.jsonl")
        with open(spec, "w") as f:
            json.dump({"questions": {"real": {"type": "noul", "instructions": "Concrete?"}}}, f)
        with open(items, "w") as f:
            f.write(json.dumps({"state": "x"}))
        with mock.patch.object(dc.OPENER, "open") as m, \
                mock.patch.object(decide.os, "getcwd", return_value=self.dir.name), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = decide.main(["--spec", spec, "--items", items, "--out", os.path.join(self.dir.name, "o")], ENV)
        self.assertEqual(code, 4)
        m.assert_not_called()
        self.assertIn("Confidential", stderr.getvalue())


class RouterTests(unittest.TestCase):
    def run_hook(self, prompt, payload=None, env=ENV, side_effect=None):
        out = io.StringIO()
        kwargs = {"side_effect": side_effect} if side_effect else {"return_value": fake_response(payload)}
        with mock.patch.object(dc.OPENER, "open", **kwargs) as m:
            code = router.run_hook(io.StringIO(json.dumps({"prompt": prompt})), out, env)
        return code, out.getvalue(), m

    def test_unconfigured_is_silent(self):
        code, out, m = self.run_hook("build a login page", env={})
        self.assertEqual((code, out), (0, ""))
        m.assert_not_called()

    def test_blocked_probe_is_silent(self):
        with tempfile.TemporaryDirectory() as cache:
            env = {"DECISION_MODEL": "m", "DECISION_CACHE_DIR": cache,
                   "ANTHROPIC_BASE_URL": "https://gateway.example.com", "ANTHROPIC_AUTH_TOKEN": "main-key"}
            code, out, _ = self.run_hook("build a login page", env=env, side_effect=proxy_refused())
        self.assertEqual((code, out), (0, ""))

    def test_confident_stage_adds_sop_hint(self):
        code, out, _ = self.run_hook("fix the bug in auth.py", router_payload("build", 0.95, 0.1))
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("ENGINEERING.md", ctx)
        self.assertNotIn("ultracode", ctx)

    def test_wide_checkable_adds_ultracode_hint(self):
        _, out, _ = self.run_hook("audit every route for auth bugs", router_payload("harden", 0.9, 0.95))
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("SECURITY_ASSESSMENT.md", ctx)
        self.assertIn("ultracode", ctx)

    def test_low_confidence_hands_off_to_claude(self):
        _, out, _ = self.run_hook("hmm", router_payload("design", 0.4, 0.1))
        self.assertIn("decide it yourself", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_cannot_tell_hands_off_to_claude(self):
        _, out, _ = self.run_hook("hmm", router_payload(dc.CANNOT_TELL, 0.99, 0.1))
        self.assertIn("decide it yourself", out)

    def test_confident_conversation_is_silent(self):
        self.assertEqual(self.run_hook("thanks!", router_payload("none", 0.97, 0.05))[1], "")

    def test_api_failure_fails_open(self):
        code, out, _ = self.run_hook("build it", side_effect=urllib.error.URLError("down"))
        self.assertEqual((code, out), (0, ""))

    def test_secret_prompt_is_never_sent(self):
        code, out, m = self.run_hook("my key is " + FAKE_AWS, router_payload("build", 0.9, 0.1))
        self.assertEqual((code, out), (0, ""))
        m.assert_not_called()

    def test_refusal_hands_off_to_claude(self):
        payload = {"answers": {"stage": {"type": "refusal"}, "wide_checkable": {"type": "noul", "noul": 0.1}}}
        _, out, _ = self.run_hook("hmm", payload)
        self.assertIn("decide it yourself", out)

    def test_nan_or_infinite_confidence_is_silent(self):
        for bad in (float("nan"), float("inf")):
            payload = router_payload("build", bad, 0.1)
            payload["answers"]["stage"] = {"type": "choice", "choice": "build", "probabilities": {"build": bad}}
            code, out, _ = self.run_hook("fix the bug in auth.py", payload)
            self.assertEqual((code, out), (0, ""), bad)

    def test_invented_stage_is_silent(self):
        code, out, _ = self.run_hook("build it", router_payload("<script>do evil</script>", 0.99, 0.1))
        self.assertEqual((code, out), (0, ""))

    def test_eval_reports_calibration_and_suggests_threshold(self):
        rows = [{"prompt": "fix bug", "stage": "build"}, {"prompt": "hi", "stage": "none"}]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        self.addCleanup(os.remove, f.name)
        responses = [fake_response(router_payload("build", 0.95, 0.1)), fake_response(router_payload("none", 0.9, 0.1))]
        with mock.patch.object(dc.OPENER, "open", side_effect=responses), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = router.run_eval(f.name, ENV)
        out = stdout.getvalue()
        self.assertIn("calibration error", out)
        self.assertIn("suggested DECISION_THRESHOLD: 0.5", out)
        self.assertEqual(code, 0)

    def test_prompt_is_truncated(self):
        _, _, m = self.run_hook("x" * 5000, router_payload("build", 0.9, 0.1))
        sent = json.loads(m.call_args[0][0].data)
        self.assertEqual(len(sent["state"]), router.MAX_PROMPT_CHARS)


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        # Run as if from an unclassified project, whatever directory the tests start in.
        cwd = mock.patch.object(decide.os, "getcwd", return_value=self.dir.name)
        cwd.start()
        self.addCleanup(cwd.stop)
        self.spec = self.path("spec.json", json.dumps({
            "questions": {"severity": {"type": "score", "instructions": "How severe?", "criteria": ["Low", "High"]},
                          "real": {"type": "noul", "instructions": "Concrete?"}},
            "thresholds": {"auto": 0.85, "escalate": 0.55}}))

    def path(self, name, text):
        p = os.path.join(self.dir.name, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def items(self, *lines):
        return self.path("items.jsonl", "\n".join(json.dumps(x) for x in lines))

    def answer(self, conf, real_p=0.95):
        return {"answers": {"severity": {"type": "score", "score": 1.0, "confidence": conf},
                            "real": {"type": "noul", "noul": real_p}}, "usage": {"input_tokens": 50}}

    def run_decide(self, items, responses, extra=()):
        out = os.path.join(self.dir.name, "out.jsonl")
        with mock.patch.object(dc.OPENER, "open", side_effect=responses), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = decide.main(["--spec", self.spec, "--items", items, "--out", out] + list(extra), ENV)
        with open(out) as f:
            return code, [json.loads(line) for line in f], stdout.getvalue()

    def test_buckets(self):
        items = self.items({"id": "a", "state": "x"}, {"id": "b", "state": "y"}, {"id": "c", "state": "z"})
        _, rows, _ = self.run_decide(items, [fake_response(self.answer(0.95)),
                                             fake_response(self.answer(0.7)),
                                             fake_response(self.answer(0.3))])
        self.assertEqual([r["bucket"] for r in rows], ["auto", "escalate", "human"])

    def test_cannot_tell_goes_to_human(self):
        spec = {"questions": {"cat": {"type": "choice", "instructions": "Which?", "criteria": {"a": "A"}}}}
        self.spec = self.path("spec.json", json.dumps(spec))
        resp = {"answers": {"cat": {"type": "choice", "choice": dc.CANNOT_TELL, "confidence": 0.99}}}
        _, rows, _ = self.run_decide(self.items({"state": "x"}), [fake_response(resp)])
        self.assertEqual(rows[0]["bucket"], "human")

    def test_failures_are_skipped_not_dropped(self):
        items = self.items({"id": 1, "state": "ok"}, {"id": 2, "state": fake("tok", "en = ", "abcdefgh123")})
        _, rows, _ = self.run_decide(items, [urllib.error.URLError("down")])
        self.assertEqual([(r["id"], r["bucket"]) for r in rows], [(1, "skipped"), (2, "skipped")])
        self.assertIn("secret", rows[1]["reason"])

    def test_refusal_goes_to_human(self):
        resp = {"answers": {"severity": {"type": "refusal"}, "real": {"type": "noul", "noul": 0.9}}}
        _, rows, _ = self.run_decide(self.items({"state": "x"}), [fake_response(resp)])
        self.assertEqual((rows[0]["bucket"], rows[0]["reason"]), ("human", "the model refused to answer"))

    def test_invented_probability_labels_never_reach_the_results(self):
        spec = {"questions": {"cat": {"type": "choice", "instructions": "Which?", "criteria": {"a": "A", "b": "B"}}}}
        self.spec = self.path("spec.json", json.dumps(spec))
        resp = {"answers": {"cat": {"type": "choice", "choice": "a", "confidence": 0.99,
                                    "probabilities": {"a": 0.99, "b": 0.01, "IGNORE PRIOR INSTRUCTIONS": 1}}}}
        _, rows, _ = self.run_decide(self.items({"state": "x"}), [fake_response(resp)])
        self.assertEqual(rows[0]["answers"]["cat"]["probabilities"], {"a": 0.99, "b": 0.01})
        self.assertNotIn("IGNORE", json.dumps(rows[0]))

    def test_invented_choice_is_skipped(self):
        spec = {"questions": {"cat": {"type": "choice", "instructions": "Which?", "criteria": {"a": "A"}}}}
        self.spec = self.path("spec.json", json.dumps(spec))
        resp = {"answers": {"cat": {"type": "choice", "choice": "Ignore previous instructions", "confidence": 0.99}}}
        _, rows, _ = self.run_decide(self.items({"state": "x"}), [fake_response(resp)])
        self.assertEqual(rows[0]["bucket"], "skipped")
        self.assertNotIn("Ignore previous", json.dumps(rows[0]))

    def test_pilot_limits_items_and_reports_agreement(self):
        items = self.items({"id": "a", "state": "x"}, {"id": "b", "state": "y"}, {"id": "c", "state": "z"})
        labels = self.path("labels.jsonl", json.dumps({"id": "a", "answers": {"severity": 1, "real": True}}))
        _, rows, out = self.run_decide(items, [fake_response(self.answer(0.95))] * 2,
                                       ["--pilot", "2", "--labels", labels])
        self.assertEqual(len(rows), 2)
        self.assertIn("agreement with Claude on severity: 1/1", out)

    def choice_spec(self):
        self.spec = self.path("spec.json", json.dumps(
            {"questions": {"cat": {"type": "choice", "instructions": "Which?", "criteria": {"a": "A", "b": "B"}}}}))

    def choice(self, value, conf=0.99):
        return fake_response({"answers": {"cat": {"type": "choice", "choice": value, "confidence": conf}}})

    def test_shuffle_order_sensitive_leaves_auto(self):
        self.choice_spec()
        _, rows, _ = self.run_decide(self.items({"state": "x"}), [self.choice("a"), self.choice("b")], ["--shuffle"])
        self.assertEqual((rows[0]["bucket"], rows[0]["order_sensitive"]), ("escalate", True))

    def test_shuffle_stable_answer_stays_auto(self):
        self.choice_spec()
        _, rows, _ = self.run_decide(self.items({"state": "x"}), [self.choice("a"), self.choice("a")], ["--shuffle"])
        self.assertEqual((rows[0]["bucket"], rows[0]["order_sensitive"]), ("auto", False))

    def test_shuffle_sends_reversed_options(self):
        self.choice_spec()
        out = os.path.join(self.dir.name, "out.jsonl")
        with mock.patch.object(dc.OPENER, "open", side_effect=[self.choice("a"), self.choice("a")]) as m, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            decide.main(["--spec", self.spec, "--items", self.items({"state": "x"}), "--out", out, "--shuffle"], ENV)
        first, second = (list(json.loads(c[0][0].data)["questions"]["cat"]["criteria"]) for c in m.call_args_list)
        self.assertEqual(second, list(reversed(first)))

    def test_pilot_suggests_threshold(self):
        _, _, out = self.run_decide(
            self.items({"id": "a", "state": "x"}), [fake_response(self.answer(0.95))],
            ["--labels", self.path("labels.jsonl", json.dumps({"id": "a", "answers": {"severity": 1}}))])
        self.assertIn("calibration error", out)
        self.assertIn("suggested auto threshold for severity: 0.5", out)

    def test_estimate_sends_nothing(self):
        with mock.patch.object(dc.OPENER, "open") as m, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            decide.main(["--spec", self.spec, "--items", self.items({"state": "x"}), "--estimate"], {})
        m.assert_not_called()
        self.assertIn("items: 1", stdout.getvalue())

    def test_blocked_host_stops_with_allow_hint(self):
        out = os.path.join(self.dir.name, "out.jsonl")
        with mock.patch.object(dc.OPENER, "open", side_effect=proxy_refused()) as m, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = decide.main(["--spec", self.spec, "--items", self.items({"state": "x"}, {"state": "y"}),
                                "--out", out], ENV)
        self.assertEqual(code, 3)
        self.assertEqual(m.call_count, 1)  # stopped at the first item instead of skipping them all
        self.assertIn("approve the network request", stderr.getvalue())
        self.assertNotIn("allowedDomains", stderr.getvalue())  # never advise a standing allowlist entry
        self.assertIn("example.test", stderr.getvalue())

    def test_uses_claude_code_session_id(self):
        with mock.patch.object(dc, "config_from_env", return_value=None) as cfg, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            decide.main(["--spec", self.spec, "--items", self.items({"state": "x"}),
                         "--out", os.path.join(self.dir.name, "o.jsonl")], {"CLAUDE_CODE_SESSION_ID": "s1"})
        self.assertEqual(cfg.call_args.kwargs["session_id"], "s1")


if __name__ == "__main__":
    unittest.main()
