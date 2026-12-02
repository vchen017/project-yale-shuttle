# Sprint 4: ready for the A/B run

**Goal:** harden what riders see and get production ready for the graded A/B
run: the Nov 30 audit's findings fixed
([#211](https://github.com/vchen017/project-yale-shuttle/issues/211) to
[#215](https://github.com/vchen017/project-yale-shuttle/issues/215)), the AI's
alerts tested against real recorded trips
([#158](https://github.com/vchen017/project-yale-shuttle/issues/158)), a rider
who just missed the bus told what happened
([#223](https://github.com/vchen017/project-yale-shuttle/issues/223)),
production ready
([#47](https://github.com/vchen017/project-yale-shuttle/issues/47)), and our
report, retrospective and checklist
([#45](https://github.com/vchen017/project-yale-shuttle/issues/45),
[#48](https://github.com/vchen017/project-yale-shuttle/issues/48),
[#51](https://github.com/vchen017/project-yale-shuttle/issues/51)).

## What shipped

- **The audit's findings, fixed:** calendar links as Apple Calendar sends them
  (`webcal://`) now connect
  ([#216](https://github.com/vchen017/project-yale-shuttle/pull/216)); the
  notification agent scores its decision against the arrival closest to when
  the bus is really due, so a bunched pair no longer hides the bus it should
  warn about
  ([#217](https://github.com/vchen017/project-yale-shuttle/pull/217)); a clamp
  refuses the invented "next bus" that appeared behind a route's last recorded
  arrival and would have held the last-good-bus alert
  ([#218](https://github.com/vchen017/project-yale-shuttle/pull/218)); and the
  polish sweep — an SSRF guard on calendar fetches, an index the ETA sort
  needed, dedupe of the date helpers
  ([#219](https://github.com/vchen017/project-yale-shuttle/pull/219)).
- **The AI's alerts, tested on real trips:** the trip-notification agent's
  evaluation set now runs against real recorded trips, not only hand-built
  ones ([#221](https://github.com/vchen017/project-yale-shuttle/pull/221),
  [#158](https://github.com/vchen017/project-yale-shuttle/issues/158)).
- **Telling late riders:** when the bus they waited for already passed, the
  trip page says so instead of counting down a bus that is gone
  ([#224](https://github.com/vchen017/project-yale-shuttle/pull/224),
  [#223](https://github.com/vchen017/project-yale-shuttle/issues/223)).
- **A big calendar connects** instead of timing out on connect
  ([#220](https://github.com/vchen017/project-yale-shuttle/pull/220)).
- **Measured before built:** the trailing-bus rule from the audit's
  ghost-countdown finding was built as described, replayed over 585,000
  recorded polls (Nov 14 – Dec 1, 138,575 held-out queries) and watched
  against the live feed at 45-second pace — and it cannot meet its acceptance:
  the share of ≤5-minute answers showing a bus that never comes does not move
  (0.61), because the feed revises those countdowns *after* any answer a page
  could give. We shipped the replay tooling and closed the issue with the
  evidence instead of wiring a rule that would cross away from buses dwelling
  at the curb ([#225](https://github.com/vchen017/project-yale-shuttle/pull/225),
  [#213](https://github.com/vchen017/project-yale-shuttle/issues/213)).

## What works on staging and production

As of Dec 2, production runs the same commit as staging (`7b1b17b`, promoted
through the promote workflow,
[run](https://github.com/vchen017/project-yale-shuttle/actions/runs/46924532465)):
everything from Sprint 3 plus the audit fixes, the real-trip evaluation set,
the late-rider message and the big-calendar fix. The A/B page and `/ecc1032/stats`
answer on production, and the promote workflow's own checks (login, the A/B
page, its stats) passed after the deploy.

## Working with our agents

The trailing-bus rule (#213) is the sprint's story. The agent's rule and its
18 mocked tests were green, and a replay over the recorded polls at their
five-minute pace confirmed the audit's 46% ghost rate. But watching the live
feed at the pace riders hit the page — 45 seconds, the eight busiest stops —
showed the real number is about 28%, and the "frozen" buses were usually
*dwelling* at the stop: crossing on them would tell riders to wait while a bus
sits at the curb. So the acceptance criterion was unmeetable and we closed the
issue with the measurement instead of shipping the rule. What we changed:
`AGENTS.md`'s real-data rule ("match the pace the code really runs") is now
also how we *close* research issues — a replay any teammate can rerun counts
as the deliverable, and the rejected wiring stays on a branch for whoever
re-scopes. A second, smaller lesson: our promote workflow failed once because
it fired 46 seconds after a merge, before CI had registered on the merge
commit; the rerun after CI went green worked, and we now wait for CI on `main`
before promoting.

## Backlog changes

Still open for this sprint's end (Dec 11): deleting a rider's calendar data
([#9](https://github.com/vchen017/project-yale-shuttle/issues/9), Vivian),
the real stops behind moved stops
([#54](https://github.com/vchen017/project-yale-shuttle/issues/54)), and two
stretch AI ideas ([#161](https://github.com/vchen017/project-yale-shuttle/issues/161),
[#165](https://github.com/vchen017/project-yale-shuttle/issues/165)). The A/B
reset and the bot's run (#47) follow the announced window after this report is
submitted. Of sprint 3's seven stretch ideas, #162 shipped with #217 and the
rest stay parked in the backlog.
