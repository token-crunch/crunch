# Model-Tier Coding Benchmarks

A calibrated suite of coding evaluation tasks, organized into six capability
tiers. Each tier contains **10 tasks**. The suite is designed as a *ladder*:

> Every task should **challenge** a model at its own tier, while being
> **comfortably attainable** for a model one tier higher.

That single property is what makes the suite discriminating. A benchmark that
everyone passes (or everyone fails) sorts nothing. These tasks are placed at the
*boundary* of each tier so that the pass/fail line falls between adjacent tiers.

## Tiers

| Tier | Reference level | Character of the work |
|------|-----------------|------------------------|
| **S** | Mythos / Fable | Research-grade: novel algorithm design, whole-system correctness, the subtlest bugs. The discriminating ceiling — even frontier models earn partial credit. |
| **A** | Opus 4.8 / GPT-5.5 | Expert: complex multi-component features, concurrency correctness, protocol work, ambiguous specs needing judgment. |
| **B** | Sonnet | Workhorse: real features across a small codebase, non-trivial debugging, robust tests, modest system design. |
| **C** | Haiku | Fast frontier-small: multi-file mini-projects, moderate algorithms, standard patterns, directed refactors. |
| **D** | Qwen 3.7-plus | Solid mid-size open: multi-function programs, basic algorithms and data structures, small specs. |
| **E** | Gemma 4 31B | Competent small local: single-function, fully-specified, standard-library-only tasks. |

## How to read a case file

Every case is a self-contained Markdown file with the same sections:

- **Header** — tier, domain, and the calibration claim (who it challenges, who
  should breeze through it).
- **Scenario** — the framing/story that motivates the task.
- **Task** — precisely what to build.
- **Constraints** — language, libraries, limits, forbidden shortcuts.
- **Provided material** — starter code, fixtures, or "green field".
- **Acceptance criteria** — an objective checklist a verifier can score.
- **Why this sits at tier X** — the specific capability that gates the task,
  and what the next tier up finds trivial about it.

## Scoring guidance

Each task is pass/fail against its acceptance checklist, with **partial credit**
allowed where the checklist is itemized. A model is characterized as "tier X" if
it passes the large majority of tier-X tasks *and* fails the majority of tasks
one tier above. The S tier is deliberately not fully solvable by any current
model; score it by fraction of criteria met.

## Layout

```
benchmarks/
  README.md            ← you are here
  S-tier/  S01 … S10
  A-tier/  A01 … A10
  B-tier/  B01 … B10
  C-tier/  C01 … C10
  D-tier/  D01 … D10
  E-tier/  E01 … E10
```
