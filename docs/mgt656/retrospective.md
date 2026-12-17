# Retrospective

## What went well

We shipped a working rider app — predictions, crowding, alerts, calendars,
accessibility — and kept it honest: riders who leave when we say make their bus
92% of the time, up from 49% once we started measuring. Two habits did most of
the work. First, one written guide (`AGENTS.md`) that everyone and every agent
follows, so fixes became rules instead of war stories. Second, measuring before
building: the accuracy audits turned "our predictions feel off" into filed,
numbered findings; the fixes were small pull requests with the evidence
attached; and when the trailing-bus idea failed its replay, it failed cheaply —
a tooling pull request (#225) and an issue closed as not planned (#213), not a
rule shipped to riders.

## What we'd do differently

Check real data at the real pace from the first sprint, not the third: the
five-minute recorded polls hid what riders actually see, and every one of the
mocked-green bugs (#135, #129, #132, #137) was caught only by replaying real
data. Merge earlier in the day near deadlines — twice we pushed the promote
into the evening, and one promote raced CI and failed for a 46-second reason.
And give scheduled jobs the database-budget rule (touch hourly, at most) before
the first job lands, not after the free tier nearly paid for it. Last, say early
what we add over the official Yale shuttle app, where riders see it: the same
live buses, plus when to leave for each event, our own predictions checked
every night, an AI whose times are checked against the live data, and the stops
and detours the feed misses. Our home page only said that in the final week
(#274).

## How working with AI agents changed

In Sprint 1 the agents were eager and wrong: one matched `team.yaml` names to
accounts by list order and swapped two people, and we learned to verify every
fact an agent hands us at its source. By Sprint 2 the agents wrote most of the code,
and our job became review — with real data, not just the mocked tests they
pass. Sprint 3 made the loop explicit: every PR says what the agent produced
and what a person changed or rejected, and those lines fed the sprint reports.
By Sprint 4 the agents ran the whole pipeline — file issues with evidence,
fix, review, merge, promote, verify on production — inside guardrails we
built for exactly that: CI gates, a promote workflow that self-verifies, and
teammate review before anything merges. The shift that mattered: agents went
from producing code we checked, to producing *measurements* we argued with —
the best decision of the sprint (not shipping the trailing-bus rule) is one
no one on the team would have caught in review alone.
