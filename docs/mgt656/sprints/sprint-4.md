# Sprint 4: ready for the A/B run

**Goal:** get production ready for the graded A/B run
([#47](https://github.com/vchen017/project-yale-shuttle/issues/47)), delete a
rider's calendar data
([#9](https://github.com/vchen017/project-yale-shuttle/issues/9), Austin),
and write our report, retrospective and checklist
([#45](https://github.com/vchen017/project-yale-shuttle/issues/45),
[#48](https://github.com/vchen017/project-yale-shuttle/issues/48),
[#51](https://github.com/vchen017/project-yale-shuttle/issues/51)).

## What shipped

*Draft as of Dec 2: sprint 4 starts Dec 3, so nothing has shipped in its
window yet — the team fills this section through the Dec 11 submission. The
work merged Dec 1–2, on issues the board keeps in Sprint 3, is in the Sprint
3 report: the audit fixes
([#216](https://github.com/vchen017/project-yale-shuttle/pull/216) to
[#219](https://github.com/vchen017/project-yale-shuttle/pull/219)), the
real-trip evaluation
([#221](https://github.com/vchen017/project-yale-shuttle/pull/221)), the
alert changes ([#224](https://github.com/vchen017/project-yale-shuttle/pull/224)),
the big-calendar fix ([#222](https://github.com/vchen017/project-yale-shuttle/pull/222)),
and the trailing-bus measurement
([#225](https://github.com/vchen017/project-yale-shuttle/pull/225)).*

## What works on staging and production

As of Dec 2, production runs the same commit as staging (`7b1b17b`, promoted
through the promote workflow,
[run](https://github.com/vchen017/project-yale-shuttle/actions/runs/46924532465)):
everything in the Sprint 3 report's staging-and-production list, the audit
fixes, the real-trip evaluation set and the big-calendar fix included. The
A/B page and `/ecc1032/stats` answer on production, and the promote
workflow's own checks (login, the A/B page, its stats) passed after the
deploy. Re-check this paragraph against production before submitting.

## Working with our agents

The sprint's opening story is the trailing-bus rule (#213), measured Dec
1–2. The agent's rule and its 18 mocked tests were green, and a replay over
the recorded polls at their five-minute pace confirmed the audit's 46% ghost
rate. But watching the live feed at the pace riders hit the page — 45
seconds, the eight busiest stops — showed the real number is about 28%, and
the "frozen" buses were usually *dwelling* at the stop: crossing on them
would tell riders to wait while a bus sits at the curb. So the acceptance
criterion was unmeetable and we closed the issue with the measurement (not
planned, Dec 2) instead of shipping the rule. What we changed:
`AGENTS.md`'s real-data rule ("match the pace the code really runs") is now
also how we *close* research issues — a replay any teammate can rerun counts
as the deliverable, and the rejected wiring stays on a branch for whoever
re-scopes. A second, smaller lesson: our promote workflow failed once because
it fired 46 seconds after a merge, before CI had registered on the merge
commit; the rerun after CI went green worked, and we now wait for CI on `main`
before promoting.

## Backlog changes

Still open for this sprint's end (Dec 11): deleting a rider's calendar data
([#9](https://github.com/vchen017/project-yale-shuttle/issues/9), Austin),
the real stops behind moved stops
([#54](https://github.com/vchen017/project-yale-shuttle/issues/54)), and two
stretch AI ideas ([#161](https://github.com/vchen017/project-yale-shuttle/issues/161),
[#165](https://github.com/vchen017/project-yale-shuttle/issues/165)). The A/B
reset and the bot's run (#47) follow the announced window after this report is
submitted. Five of sprint 3's seven stretch ideas shipped in sprint 3
(#159, #160, #162 with #210, #163, #164); the last two are #161 and #165
above.
