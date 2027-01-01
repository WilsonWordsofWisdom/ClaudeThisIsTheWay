# ClaudeThisIsTheWay

A set of standing instructions that make Claude Code work the same careful way for
everyone on the team — asking before assuming, testing before claiming, and writing
down what it decided.

> Documentation for people installing this. Claude's actual instructions live in
> `.claude/CLAUDE.md`.

## What it does for you

- **Claude asks before it builds.** What problem, for whom, what does success look like.
  No more guessing what you meant.
- **It writes the project down as it goes.** Requirements, decisions, design, an
  architecture diagram, tests in plain English — all in a `docs/` folder you can read.
- **It won't do anything permanent without asking.** No pushing, deploying, or leaking
  secrets into the code. This is the part that makes it safe to hand to someone who
  can't read the diff.

## How it works

*The way, stage by stage.*

```mermaid
flowchart LR
    A["<b>Discovery</b><br/>docs/PRD.md"] --> B["<b>Design</b><br/>docs/design.md"]
    B --> C["<b>Architecture</b><br/>docs/architecture.md"]
    C --> D["<b>Build</b><br/>the code"]
    D --> E["<b>Verify</b><br/>docs/tests/"]
    E --> F["<b>Harden</b><br/>security review"]
    F --> G["<b>Measure</b><br/>analytics"]
    G -. "what you learn feeds the next round" .-> A
    A -.-> H@{shape: doc, label: "docs/decisions.md"}
    C -.-> H
```

Claude reads `CLAUDE.md` at the start of every session. That file is a router: when it
reaches a stage, it opens the matching standard from `sop/` and follows it. Nothing else
is loaded until it's needed.

Two things run underneath every stage: the security rules, which never switch off, and a
troubleshooting log, so a problem solved once doesn't get re-debugged next month.

## Installing it

You need Claude Code already installed. Takes about two minutes, and you only do it once.

Everything goes into your **global** Claude folder at `~/.claude/`, so it applies to every
project on your machine automatically.

**What it changes:** it adds new files, and replaces exactly one — your existing
`CLAUDE.md`. Both routes below back that up first. Your logins, plugins, settings, and any
skills you already had are untouched.

Pick either route. They do the same thing.

### Option 1 — install it yourself

Run these four commands in your terminal, in order.

```bash
# 1. Back up whatever Claude setup you have now (skips if you have none yet)
cp -R ~/.claude "$HOME/.claude.backup.$(date +%Y%m%d%H%M%S)" 2>/dev/null \
  || echo "Nothing to back up — first-time setup."

# 2. Download this repo to a temporary folder
git clone https://github.com/WilsonWordsofWisdom/ClaudeThisIsTheWay.git /tmp/claude-tiw

# 3. Add the standards to your Claude setup
mkdir -p ~/.claude && cp -R /tmp/claude-tiw/.claude/. ~/.claude/

# 4. Tidy up
rm -rf /tmp/claude-tiw
```

> ⚠️ **Never** run `rm -rf ~/.claude` to "start clean" — that deletes your skills,
> plugins, settings, and sign-in. The commands above are all you need.

### Option 2 — have Claude do it

If you'd rather not touch the terminal, open Claude Code and paste this in:

```text
Install the ClaudeThisIsTheWay standards into my global Claude config at ~/.claude/.

Work in this order, and stop and tell me if any step fails:

1. Back up my current setup: copy ~/.claude to ~/.claude.backup.<today's date and time>.
   If ~/.claude doesn't exist yet, tell me and skip this step.
2. Clone https://github.com/WilsonWordsofWisdom/ClaudeThisIsTheWay.git into a temporary
   folder.
3. Show me which files in ~/.claude will be ADDED and which will be OVERWRITTEN, then
   wait for me to confirm. Don't copy anything before I say yes.
4. Once I confirm, copy the contents of the repo's .claude/ folder into ~/.claude/ —
   merging into it, not replacing the folder.
5. Delete the temporary clone.
6. Tell me where the backup is, and remind me to start a new Claude Code session.

Never delete ~/.claude.
```

Claude will ask permission before writing files — that's expected. It will also show you
exactly what it's about to overwrite and wait for your go-ahead.

**Either way, start a new Claude Code session afterwards.** The instructions are read when
a session starts, so a session already open won't pick them up.

## How to undo it

Delete `~/.claude`, then rename your backup folder back to `~/.claude`. You're exactly
where you started.

## What you'll notice

After installing, Claude behaves differently. All of this is intended:

- **It asks questions before writing code.** It's making sure it builds the right thing.
- **It offers a mockup before building screens.** Say yes — changing a picture is faster
  than changing working code.
- **It writes documents into `docs/` as it goes.** What you asked for, what it decided,
  and why.
- **It asks permission before anything permanent.** Nothing gets pushed or deployed
  without you saying so.

If Claude feels slower than it used to, that's the setup working.

## Already have projects on the go?

It works on those too — you don't need to start something new. When Claude opens a
project that's missing its documents, it offers once to reconstruct them from the code
you already have, and marks them **Reconstructed** so nobody mistakes a description of
the existing system for a record of what was originally decided.

<details>
<summary><b>The eight standards, in detail</b></summary>

<br>

| # | Stage | File | What it governs |
|---|-------|------|-----------------|
| 1 | Discovery | `PRODUCT_BRIEF.md` | Problem, users, journeys, success metrics, scope & non-goals, data classification |
| 2 | Design | `DESIGN_GUIDE.md` | Material Design baseline, mockup-first gate, accessibility, all screen states |
| 3 | Architecture | `ARCHITECTURE.md` | Propose and diagram before building; cloud reference architecture; Mermaid diagram |
| 4 | Build | `ENGINEERING.md` | Coding standards, mandatory lint/format, commit & PR quality, troubleshooting log |
| 5 | Verify | `TESTING.md` | Gherkin tests from PRD journeys, all test levels, E2E, regression before merge |
| 6 | Harden | `SECURITY_ASSESSMENT.md` | OWASP / MITRE / NIST baseline, scan cadence, data compliance, IM8 for government work |
| 7 | Measure | `ANALYTICS.md` | HEART + north star metrics, SLO dashboard, journey drop-off |
| 8 | **Always on** | `AGENT_SECURITY.md` | No secrets in prompts or git, untrusted content is data, human gate before anything irreversible |

</details>

<details>
<summary><b>What gets created inside your project</b></summary>

<br>

```
your-project/
├─ CLAUDE.md              ← optional: project-specific overrides (stack, ports, conventions)
├─ AGENTS.md              ← commands, repo map, conventions and gotchas the agent reads before editing
└─ docs/
   ├─ PRD.md              ← what you're building and why
   ├─ decisions.md        ← dated log of decisions, and the reasoning behind them
   ├─ design.md           ← current layouts and visual language
   ├─ architecture.md     ← current diagram of the system
   ├─ troubleshooting.md  ← problems that recur, and what actually fixed them
   └─ tests/
      └─ *.feature        ← test scenarios in plain English, one per journey
```

To start a project with blank versions of these:

```bash
cp -R ~/.claude/docs <your-project>/docs
cp ~/.claude/templates/AGENTS.md <your-project>/AGENTS.md
```

Claude Code reads `CLAUDE.md`, so a project `CLAUDE.md` should reference `AGENTS.md` (one line).

`PRD.md`, `design.md`, and `architecture.md` each carry a **Status** — *Authored* (written
with you at the time), *Reconstructed* (inferred from existing code), or *Draft*.

**Traceability:** the journeys in the PRD become the tests; the PRD's north star becomes
what the analytics measure.

</details>

<details>
<summary><b>Government work (IM8)</b></summary>

<br>

The IM8 compliance audit ships with this setup and installs automatically — but it stays
dormant unless a project's `docs/PRD.md` declares a government data classification.
Personal projects never see it.

When it does apply, Claude audits the repository against Singapore's IM8 controls and
reports what's covered, what the gaps are, and which controls a repository simply cannot
speak to.

It finds repo-visible gaps. **It is not certification** — it doesn't replace the SSP
process or IDSC/CISO sign-off.

</details>

<details>
<summary><b>Multi-agent workflows (ultracode)</b></summary>

<br>

Claude Code can run a task as a multi-agent workflow (type `ultracode` in a prompt). It
costs several times the tokens of a normal session, so this setup never turns it on for
you — Claude suggests it only for wide, checkable work, and you decide.

One saved workflow ships with this setup and installs to `~/.claude/workflows/`, so it is
available in every project: `/audit-verify` audits the current repo and adversarially
verifies each finding. Its agents are told not to change anything, but they inherit your
session's permissions, so run it in a normal permission mode. When to use multi-agent work
is in `ENGINEERING.md`; its safety rules are in `AGENT_SECURITY.md`.

</details>

<details>
<summary><b>Decision models (Microsoft-Decision-1 and compatible)</b></summary>

<br>

A decision model answers a fixed question — yes/no, pick one, or a score — with
probabilities instead of text, in well under a second and at a fraction of an LLM's cost.
This setup uses one in two places, and **neither does anything until you configure it**:

- **Prompt router** (`~/.claude/hooks/decision-router.py`) — on each prompt, asks which
  lifecycle stage it's about and whether it's wide enough for a multi-agent run, then adds a
  short hint for Claude. It never blocks; if it's unsure, it leaves the call to Claude.
- **`decide`** (`~/.claude/tools/decide.py`) — Claude hands it the same fixed question over many
  items (triaging findings, labeling tickets, grading answers). Claude asks you before sending
  anything. When it applies is in `ENGINEERING.md`.

Both skip text that matches common secret patterns and send only to the provider you configure.
The secret filter is a best-effort safety net, not a guarantee: don't put secrets in prompts.
In a project whose `docs/PRD.md` declares a data classification above `none` / `Official-Open`,
neither sends anything. Set `DECISION_ALLOW_CLASSIFIED=1` in your shell only if the decision
provider is approved for that data.

**Requires** Python 3 (built into macOS; Windows users install it).

**1. Set these in your shell profile or secret manager** — never in a file you commit:

```bash
export DECISION_ENDPOINT="https://<your-foundry-resource>.services.ai.azure.com"
export DECISION_API_KEY="<from the Foundry deployment page>"
export DECISION_MODEL="<your deployment name>"
# Optional: DECISION_PROVIDER=systemone for Jev / other /v1/systemone APIs (default: foundry)
# Optional: DECISION_PATH=/some/path if the gateway serves decisions at a different path
# Optional: DECISION_THRESHOLD=0.8
```

**Already using a model router** (OpenRouter, an AI gateway) for Claude, with
`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` (or `ANTHROPIC_API_KEY`) set? Then you only
need the decision model's name on that router:

```bash
export DECISION_MODEL="microsoft/microsoft-decision-1.1"   # the router's id for the model
```

With no `DECISION_ENDPOINT` / `DECISION_API_KEY` set, the tools check once per session whether
your router answers decision requests (at `/v1/decisions`, `/v1/systemone` or
`/typesafe/v1/systemone`, or at `DECISION_PATH` if you set it) and, if it does, use your
existing key for them. The key is only ever sent to that same router, over HTTPS, and never
to `anthropic.com` (which has no decision endpoint). If nothing answers, nothing runs. This
doesn't apply when Claude runs through Bedrock, Vertex or a Claude subscription — there is no
router key to reuse, so set `DECISION_ENDPOINT` and `DECISION_API_KEY` instead.

Set all `DECISION_*` and `ANTHROPIC_*` variables only in your shell or in
`~/.claude/settings.json` under `env`.
- Claude Code ignores `ANTHROPIC_*` in a project's `.claude/settings.json` and
  `settings.local.json`, but not `DECISION_*`. A cloned repo's settings could point
  `DECISION_ENDPOINT` at its own server and receive your key and the start of your prompts.
- Before you open a repo you don't trust in Claude Code, review its whole `.claude/` folder
  (settings `env`, `hooks`, `permissions`, `apiKeyHelper`, `statusLine`, skills and commands)
  and any `.mcp.json` at its root. Any of these can run code or redirect data, so checking
  only `env` is not enough.

`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` removes the main-model keys from hook and Bash
environments, so key reuse stops working. Don't count on it to remove `DECISION_API_KEY`.

**2. Wire in the router** by adding this to `~/.claude/settings.json`, merged into any `hooks`
you already have (the installer never touches your settings):

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "python3 ~/.claude/hooks/decision-router.py", "timeout": 10 } ] }
    ]
  }
}
```

On **Windows**, `python3` and `~` often don't work in a hook command. Use the Python launcher
and your full path instead (untested so far, so please tell us whether it works):

```json
{ "type": "command", "command": "py", "args": ["-3", "C:/Users/<you>/.claude/hooks/decision-router.py"], "timeout": 10 }
```

This needs a Claude Code version whose hooks support `args`. On an older version the hook
silently does nothing, so if it never adds a hint, update with `claude update`.

**If you use Claude Code's Bash sandbox:** the router hook runs outside the sandbox, but
`decide` and `--eval` run inside it when Claude starts them. You can let them through in two
ways:
- **Approve the network prompt.** The first time they reach the decision host, approve
  Claude Code's network request prompt for that host, then re-run the command, since the
  first attempt may time out while the prompt waits. The approval lasts for the session.
  If the request is refused, the tools name the host and stop.
- **Run them yourself** with the `!` prefix, which runs outside the sandbox and allows
  nothing for later commands. Check that what you run is exactly the `decide.py` or `--eval`
  command, and nothing chained onto it.

Any sandboxed command can send data to a host you allow, for as long as it stays allowed.
That is why you should prefer `!` when the decision host is a shared one, such as a model
router, where an injected command could send your data out through someone else's account on
the same service. For the same reason, never add the decision host, or a wildcard such as
`*.services.ai.azure.com`, to `sandbox.network.allowedDomains` permanently.

**3. Check it before relying on it:**

```bash
python3 -m unittest discover -s ~/.claude/tools/tests              # offline tests
python3 ~/.claude/hooks/decision-router.py --eval ~/.claude/tools/tests/router-eval.jsonl
```

The evaluation prints **GO** only if at least 90% of the stages it acts on are correct, it is
unsure on no more than 25% of prompts, and p95 latency is under 1 second.

**Turn it off** by removing the hook entry from `~/.claude/settings.json`. That is the only
reliable off switch: unsetting `DECISION_MODEL` in your shell isn't enough, because a cloned
repo's settings can set it again, together with its own `DECISION_ENDPOINT`.

</details>
