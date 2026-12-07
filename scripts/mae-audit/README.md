# MAE audit scripts (#229)

Read-only scripts that measure our bus-arrival prediction error on the
recorded polls, and try to beat the shipped blend with alternative
selectors. Each one mirrors `history.predictions.evaluate()`'s scoring loop
(same holdout, same stride, same functions), so their "ours" numbers are
directly comparable to `python manage.py evaluate_predictions`.

They were written during the December 4 audit that produced issue #229, and
vendored here so anyone can rerun the measurements — the AGENTS.md rule:
make the check one someone else can repeat.

## Running them

They read the local development database and call nothing on the network:

```sh
DJANGO_DEBUG=1 .venv/bin/python manage.py import_history --since 2026-11-14
DJANGO_DEBUG=1 .venv/bin/python scripts/mae-audit/eval_audit.py
DJANGO_DEBUG=1 .venv/bin/python scripts/mae-audit/eval_cf_grid.py
DJANGO_DEBUG=1 .venv/bin/python scripts/mae-audit/eval_cf_grid2.py
DJANGO_DEBUG=1 .venv/bin/python scripts/mae-audit/eval_cf_grid3.py
```

(On Windows: `.venv\Scripts\python.exe`.) Each scores tens of thousands of
held-out queries in seconds to a few minutes. They write nothing.

Reproduced on December 6 against the local database (polls imported through
Dec 5): all four print the table below unchanged — shipped 13.14 vs
official 13.51, n=47,104 on Nov 14–30, and every selector family lands
where it did on December 4.

## What each one measures

| script | question |
|---|---|
| `eval_audit.py` | The shipped blend scored in full: MAE by actual-wait regime and countdown bucket, signed bias, branch shares, worst route-stop pairs, selector counterfactuals. |
| `eval_cf_grid.py` | Selector families the blend never tries: UP (trust history on mid-countdown disagreement), BLENDFAR (weighted far-out blend), RECENCY (corrections fitted on the current network only). |
| `eval_cf_grid2.py` | Does lowering `MIN_CALIBRATION_SAMPLES` help thin routes, and how big is the deep-tail capture ceiling really? |
| `eval_cf_grid3.py` | ALPHA (a train-fitted blend weight on disagreement queries) and GHOST (flag a bus whose countdown slid backward since the last poll — and measure the flag's precision). |

## What we found (December 4, polls Nov 14–30, 47,104 held-out queries)

| family | idea | overall MAE | verdict |
|---|---|---|---|
| shipped (`_blended`, #154) | both ≥30 agree → history | **13.14** | baseline |
| recency corrections (fit since Nov 13) | drop pre-change residuals | 13.15 | no-op (fit is stable) |
| MIN_CALIBRATION_SAMPLES 20→5 | per-route corrections for thin routes | 13.14 | no-op (every key has 850+ samples) |
| UP: trust history when cd<30, history≥40/50/60 | catches ghost buses | 13.32–13.53 | deep tail 30.6→29.2 but 5–15 regime 4.5→6.3 |
| BLENDFAR / FLOOR | weighted w·ours+(1−w)·history at cd≥30 | 13.16–13.45 | flat |
| GHOST flag | countdown slid backward vs prev poll | 13.82–13.96 | flag precision 17% (countdowns revise upward routinely) |
| ALPHA per-bucket blend, train-fitted | learned weight on disagreement queries | 13.58 | train gain doesn't transfer; ≤5 bucket 1.4→4.4 |

**Why nothing wins:** about 30% of all absolute error sits in 8.4% of
queries — the ghost subset (seen countdown 0–10, actual wait 25+, n=3,971,
ours MAE 46.6 where history gets 22.5). But every observable separator
measured has precision too low to net-positive: history≥40 predicts
actual≥25 only 45–51% of the time; the backward-slide flag 17%. At ~50%
precision both the hit and the miss cost the same, so every switch family
lands 13.1–14.0.

**The ceiling:** a perfect per-regime selector scores ~11.1. Getting there
requires separating ghost buses from features the app only has at LIVE
pace — watching a bus vanish between page refreshes — which the 5-minute
recorded polls cannot even measure. That is #225 territory: closed
not-planned because the rule false-fires imminently. Issue #229 documents
that for pure MAE the recorded data offers no better selector; reopening
anything live-pace is a team call with an unmeasurable-by-replay risk.

## Caveats

- **Numbers move with the window.** These were measured on Nov 14–30 so
  every query is on the post-Nov-13 network; `evaluate_predictions`'s
  default 28-day window crossed the Nov 13 route change until early
  December, which inflates it (that's where an old 22.88 came from). From
  about Dec 8 the 28-day window is post-change only, and the two agree.
- **The polls are 5 minutes apart; riders see fresher countdowns.** A page
  that reads the live feed answers from a countdown newer than the replay's
  7-minute-aged poll, so real-world error is likely better than any number
  here can show (#229).
- Reproducibility notes per script are in each file's docstring. The
  original scratch copies (and the older `audit_eval.py` dashboard-vs-
  production comparison) live outside the repo.
