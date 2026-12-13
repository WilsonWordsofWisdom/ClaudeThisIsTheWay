# TESTING.md

**Stage:** Verify — alongside and after building, before claiming done.
**Purpose:** Test standards driven by the PRD, so we test what actually matters to users.

## Principles

1. **Test behavior, not implementation.** Tests should survive refactors.
2. **Failing test first.** For a feature or bug, write the test that fails, then make it pass.
3. **Evidence before claims.** "Done" requires seeing verification output — never assert success unseen.

## PRD-driven test cases

- **Generate test cases from the latest `docs/PRD.md` critical user journeys and workflows.**
- **Share the generated cases with the human operator for review and refinement.**
- **Collaborate to find and add missing cases** — edge cases, error paths, and journeys that were overlooked.

## Test levels & tooling

Cover all levels appropriate to the change:

- **Unit** — individual functions/components in isolation.
- **Integration** — modules working together (e.g. API + data, component + state).
- **End-to-end (E2E)** — full user journeys through the running app.
- **Regression** — existing behavior still works after a change.

Pick tools by the project's language/framework — e.g. **Playwright** or **Cypress** for browser E2E of user journeys, and **Jest** (or the framework's native runner) for unit/integration and synthetic journey checks.

**Baseline: every critical user journey in the PRD must have E2E coverage.**

## Gherkin syntax

Write test cases in **Gherkin** so they map cleanly to user journeys and stay readable to non-engineers. Store the `.feature` files under `docs/tests/` so they trace back to the PRD:

```gherkin
Feature: <capability from a PRD journey>
  Scenario: <specific case>
    Given <initial context>
    When <action>
    Then <expected outcome>
```

## Closing a testing pass

Every testing pass — not just the final PR — ends with:

- **A results table.** One row per check/scenario: what was tested, how (automated test name, or manual steps), and pass/fail.
- **A "Recommended fix" column**, populated only for failing/flagged rows.
- **A sequencing call, if anything failed:**
  - *Fix now, before the next feature* — the fix is inside the scope of the already-approved plan (the same decision already made, just incompletely applied), or small enough that holding it up costs more ceremony than the fix.
  - *Branch it off, fix and merge back separately* — the fix is a new/separate concern outside the approved plan's scope, or large enough that bundling it would blur what the current change did.
- **An explicit edge-case ask.** Not "let me know if you spot anything" — ask directly what edge cases might be missing. The agent doesn't know what it doesn't know; a confident "tests pass" summary can hide gaps (boundary values, concurrent access, direct URL access bypassing UI-level gating) that only a human or second reviewer reliably catches.

## Verify is not Build-stage testing

Build-stage testing checks "does this piece I just wrote work" — self-directed, same context that wrote the code, inherently weaker. The Verify-stage pass checks "does behaviour match the documented requirement" — a distinct, more independent check. 

Verify's report must be **scenario-driven**: one row per scenario in `docs/tests/*.feature` (or the project's equivalent acceptance-criteria doc), each with pass/fail plus evidence (an automated test name, or the manual steps taken and what was observed) — not a free-form list of whatever happened to get tested.

- **Restart to a clean/fresh state** before running the Verify pass — don't continue from whatever state Build-stage testing left behind.
- **End with a "what remains unverified" list**, scoped to what the feature/acceptance-criteria file doesn't cover. This distinguishes "not tested" from "not written into the spec at all" — itself a useful signal.
- **A fresh-context verifier agent** is a valid way to make the Verify pass independent of the context that built the code (see `ENGINEERING.md`, *Scale the agent to the task*). Agents agreeing with each other is not evidence; the tests and observed behaviour are.

## Verification checklist

- [ ] **Reproduce bugs with a test first**, then fix.
- [ ] **Cover happy / edge / error paths** for each journey.
- [ ] **Deterministic** — no flakiness, no time/order dependence.
- [ ] **Run the full suite** plus typecheck and lint; read the output.
- [ ] **Exercise the actual change** in the running app, not just unit tests.
- [ ] **Regression before merge** — run the regression suite before or upon merging the working branch into `main`; it must be green.
- [ ] **Report real results** — including failures — and **include test results in the PR summary/comments** (see `ENGINEERING.md`).

## Defers to

Use `test-driven-development` for the red-green loop and `verification-before-completion` before any "it works" claim; this SOP defines where test cases come from and how they're written.
