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

- **Riders' data in their hands:** a Settings and my data page, linked from
  Me, where riders can disconnect their calendar, which removes its address
  and every imported event, or delete their account and everything tied to
  it, after confirming their password
  ([#233](https://github.com/vchen017/project-yale-shuttle/pull/233)). The two
  grader logins can't be deleted.
- **The stops buses really serve:** admins record the stops a route serves
  that the feed leaves out, moved stops with a note, and closed stops, and the
  map, the next-buses page and trip plans all use them. A stop that isn't on
  the official route says so, with our estimate from the bus's position.
  `suggest_stop_corrections` finds leads in the recorded history: 440 in nine
  recorded days between Oct 26 and Dec 7. Many are only roads two routes
  share, so riders see such a stop only once someone has ridden the bus there
  and ticked **confirmed**
  ([#236](https://github.com/vchen017/project-yale-shuttle/pull/236)). Plans
  for tonight's events now use the routes and corrections in force at the
  event's hour. Before, a 9 PM event checked in the afternoon could only plan
  on routes running at both times: for a rider on Whitney Ave, a 29-minute
  walk to the Purple West Campus shuttle, or no ride at all
  ([#240](https://github.com/vchen017/project-yale-shuttle/pull/240)).
- **Faster trips:** the trip page and the when-to-leave plans board where the
  trip arrives soonest, not only where the walk is shortest
  ([#242](https://github.com/vchen017/project-yale-shuttle/pull/242)), and get
  off where the ride plus the walk arrives soonest
  ([#239](https://github.com/vchen017/project-yale-shuttle/pull/239)), each
  only when it saves 2 minutes or more. In 150 recorded polls with random
  pairs of Yale buildings, a faster stop to get off at existed in 43 (29%),
  saving a median 9 minutes by the feed's countdowns. On the live feed on the
  night of Dec 8, Evans Hall to Sterling Memorial Library moved to board at
  Orange / Pearl instead of the Whitney stop, 23 minutes sooner by the feed's
  countdowns.
- **A limit on AI questions:** each rider can send the AI 10 questions an
  hour, so one rider can't use up our OpenRouter credits. The 11th says when
  to ask again, and admins see each rider's use
  ([#247](https://github.com/vchen017/project-yale-shuttle/pull/247)). It's
  the "per-user AI usage limits" item on the course's AI list.
- **Ask the AI in your own words:** on the next trip card, a rider can type a
  question about that trip, like "Will I make it if I leave now?", and the
  trip agent answers it with the same tools and live data. Every clock time in
  the answer has to be one the live data or the rider gave, or the card says
  it couldn't answer, and each question counts toward the hourly limit. On the
  live feed on Dec 11, it answered "Leave by 9:52 AM for the 9:53 AM bus" and
  refused an answer naming a bus 7 minutes after the real one
  ([#251](https://github.com/vchen017/project-yale-shuttle/pull/251)).
- **Accuracy at the pace riders see:** every prediction riders are shown, on
  the next-buses board and through the AI's tool, is recorded and scored each
  night against the buses' recorded arrivals, and the accuracy dashboard shows
  that live-pace score above the replay's
  ([#231](https://github.com/vchen017/project-yale-shuttle/pull/231)). We also
  measured whether the ghost buses behind our worst misses can be told apart
  from what the app sees. They can't
  ([#229](https://github.com/vchen017/project-yale-shuttle/issues/229)), and
  the scripts are in the repo so anyone can rerun the measurement
  ([#232](https://github.com/vchen017/project-yale-shuttle/pull/232)).
- **Polish and fixes:** flash messages in their Bootstrap colors, from one
  shared partial
  ([#235](https://github.com/vchen017/project-yale-shuttle/pull/235)). A
  comment in that partial showed as text on every page until the same
  evening's fix, which adds a test that fails if the partial ever shows text
  with no messages
  ([#245](https://github.com/vchen017/project-yale-shuttle/pull/245)). Sixteen
  tests that called the real shuttle feed, most since the faster-trip changes,
  now stub it, as the course requires
  ([#243](https://github.com/vchen017/project-yale-shuttle/pull/243),
  [#246](https://github.com/vchen017/project-yale-shuttle/pull/246)).

*Work merged Dec 1–2, on issues the board keeps in Sprint 3, is in the
Sprint 3 report.*

## What works on staging and production

As of Dec 11, production and staging run the same code: promoted through the
promote workflow on Dec 11
([run](https://github.com/vchen017/project-yale-shuttle/actions/runs/48809091893)),
then again after the day's last code change
([#254](https://github.com/vchen017/project-yale-shuttle/pull/254)), with
everything in the Sprint 3 report and everything above. `/healthz` reports
each deploy's commit. Later commits on
`main` only change these docs. `/ecc1032/stats` answers on production, and the
promote workflow's own checks (login, the A/B page, its stats) passed after the
deploy.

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

From the sprint's starting list, deleting a rider's data
([#9](https://github.com/vchen017/project-yale-shuttle/issues/9)), the real
stops ([#54](https://github.com/vchen017/project-yale-shuttle/issues/54)) and
the AI question limit
([#161](https://github.com/vchen017/project-yale-shuttle/issues/161)) shipped.
Added during the sprint, and all shipped: the live-pace score
([#230](https://github.com/vchen017/project-yale-shuttle/issues/230)), the
ghost-bus measurement
([#229](https://github.com/vchen017/project-yale-shuttle/issues/229)),
corrections at the plan's hour
([#237](https://github.com/vchen017/project-yale-shuttle/issues/237)), the two
faster-trip rules
([#238](https://github.com/vchen017/project-yale-shuttle/issues/238),
[#241](https://github.com/vchen017/project-yale-shuttle/issues/241)), and the
flash-message colors and their fix
([#234](https://github.com/vchen017/project-yale-shuttle/issues/234),
[#244](https://github.com/vchen017/project-yale-shuttle/issues/244)).

Asking the AI about a trip in your own words
([#165](https://github.com/vchen017/project-yale-shuttle/issues/165)), a
stretch idea, shipped on the last day. With it, all seven of sprint 3's
stretch ideas have shipped: five in sprint 3 (#159, #160, #162 with #210,
#163, #164), and #161 and #165 in this one. The A/B reset and the bot's run
(#47) follow the announced window after this report is submitted.
