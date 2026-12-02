# Sprint 3: the calendar MVP

**Goal:** our MVP. A rider connects their calendar by its ICS address
([#25](https://github.com/vchen017/project-yale-shuttle/issues/25)), the site
plans each class and event as a trip
([#26](https://github.com/vchen017/project-yale-shuttle/issues/26)), and the
when-to-leave page says when to leave for each one
([#8](https://github.com/vchen017/project-yale-shuttle/issues/8)), alongside
the rest of the AI notification flow
([#11](https://github.com/vchen017/project-yale-shuttle/issues/11)).

## What shipped

- **The calendar MVP:** connecting a calendar
  ([#125](https://github.com/vchen017/project-yale-shuttle/pull/125)), a trip
  plan for every event and the when-to-leave page
  ([#126](https://github.com/vchen017/project-yale-shuttle/pull/126),
  [#127](https://github.com/vchen017/project-yale-shuttle/pull/127)), shown as
  a calendar with each trip on a map
  ([#151](https://github.com/vchen017/project-yale-shuttle/pull/151)), where a
  rider can ask the trip agent about a trip
  ([#150](https://github.com/vchen017/project-yale-shuttle/pull/150)).
  Calendars connect as riders share them: `webcal://` links from Apple
  Calendar ([#216](https://github.com/vchen017/project-yale-shuttle/pull/216)),
  and big Google calendars, which no longer time out
  ([#222](https://github.com/vchen017/project-yale-shuttle/pull/222)).
- **The AI notification flow:** an hourly job that sends the agent's
  notifications for riders' upcoming trips
  ([#142](https://github.com/vchen017/project-yale-shuttle/pull/142)), a setup
  checklist on the notifications page
  ([#145](https://github.com/vchen017/project-yale-shuttle/pull/145)), and an
  hourly check that the AI answers
  ([#179](https://github.com/vchen017/project-yale-shuttle/pull/179)). Alerts
  reach the riders who need them: a rewritten prompt, with its stay-quiet rule
  held in code ([#202](https://github.com/vchen017/project-yale-shuttle/pull/202)), an
  alert for the last bus that gets a rider there, even an hour early
  ([#207](https://github.com/vchen017/project-yale-shuttle/pull/207)), and at
  the end of service
  ([#218](https://github.com/vchen017/project-yale-shuttle/pull/218)), and
  riders with little or no room always told
  ([#224](https://github.com/vchen017/project-yale-shuttle/pull/224)).
- **The AI, measured:** an evaluation set tested against bad answers and
  outages ([#141](https://github.com/vchen017/project-yale-shuttle/pull/141)),
  now 26 cases, scored against the real model
  ([#200](https://github.com/vchen017/project-yale-shuttle/pull/200)) and on
  real recorded trips
  ([#221](https://github.com/vchen017/project-yale-shuttle/pull/221)), and the
  AI's track record on its real alerts on the accuracy dashboard
  ([#210](https://github.com/vchen017/project-yale-shuttle/pull/210),
  [#217](https://github.com/vchen017/project-yale-shuttle/pull/217)).
- **A "Leave by" riders can trust:** the pages and the AI share one
  prediction, the corrected live countdown
  ([#166](https://github.com/vchen017/project-yale-shuttle/pull/166)); "Leave
  by" keeps a few minutes to spare, refitted nightly
  ([#168](https://github.com/vchen017/project-yale-shuttle/pull/168)); the
  accuracy dashboard tracks how often riders make their bus
  ([#167](https://github.com/vchen017/project-yale-shuttle/pull/167)); and the
  when-to-leave page opens with the next trip, live
  ([#169](https://github.com/vchen017/project-yale-shuttle/pull/169)); and the
  board's footnote now says the same in one line
  ([#170](https://github.com/vchen017/project-yale-shuttle/pull/170)). On
  recorded buses, riders who leave when we say now make their bus 92% of the
  time, up from 49%. "There by" keeps a cushion too
  ([#176](https://github.com/vchen017/project-yale-shuttle/pull/176)), and
  buses 30+ minutes away are timed by the history where it agrees with the
  feed ([#186](https://github.com/vchen017/project-yale-shuttle/pull/186)).
- **On phones:** a tab bar, and a Home Screen app that opens at your next
  trip ([#180](https://github.com/vchen017/project-yale-shuttle/pull/180)),
  and following your bus once you've left
  ([#171](https://github.com/vchen017/project-yale-shuttle/pull/171)).
- **Also:** help choosing where to get off during a detour
  ([#129](https://github.com/vchen017/project-yale-shuttle/pull/129)), sharing
  a live trip ([#146](https://github.com/vchen017/project-yale-shuttle/pull/146)),
  a trip page that leads with one answer
  ([#132](https://github.com/vchen017/project-yale-shuttle/pull/132),
  [#134](https://github.com/vchen017/project-yale-shuttle/pull/134)), jobs that
  start on time ([#130](https://github.com/vchen017/project-yale-shuttle/pull/130)),
  the step-free filter and the accessible van
  ([#208](https://github.com/vchen017/project-yale-shuttle/pull/208)),
  crowding from real riders' reports only on the next trip card and in the AI
  ([#182](https://github.com/vchen017/project-yale-shuttle/pull/182)), the
  night shuttle's real hours
  ([#175](https://github.com/vchen017/project-yale-shuttle/pull/175)), a
  browser test of the when-to-leave page in CI
  ([#172](https://github.com/vchen017/project-yale-shuttle/pull/172)),
  `technical.md` ([#143](https://github.com/vchen017/project-yale-shuttle/pull/143)),
  audit fixes
  ([#135](https://github.com/vchen017/project-yale-shuttle/pull/135) to
  [#138](https://github.com/vchen017/project-yale-shuttle/pull/138),
  [#219](https://github.com/vchen017/project-yale-shuttle/pull/219)), six
  smaller fixes
  ([#193](https://github.com/vchen017/project-yale-shuttle/pull/193) to
  [#196](https://github.com/vchen017/project-yale-shuttle/pull/196),
  [#198](https://github.com/vchen017/project-yale-shuttle/pull/198),
  [#199](https://github.com/vchen017/project-yale-shuttle/pull/199)), and a
  rule we measured and didn't ship: answering from the bus behind a stuck
  countdown, which the recorded polls showed wouldn't help riders
  ([#225](https://github.com/vchen017/project-yale-shuttle/pull/225)).

## What works on staging and production

As of Dec 2, production runs the same code as staging, promoted through
the promote workflow
([run](https://github.com/vchen017/project-yale-shuttle/actions/runs/46924532465)):
everything from Sprint 2, plus connecting a calendar, including `webcal://`
links and big Google calendars, the when-to-leave calendar with each trip's
map and the live next trip, asking the trip agent about a trip, following
your bus, detour badges, shared live trips, the step-free filter with the
accessible van, and on phones a tab bar and a Home Screen app. The rider
grader account has a demo calendar, so its when-to-leave page always has
trips to show.

## Working with our agents

Our detour badges ([#129](https://github.com/vchen017/project-yale-shuttle/pull/129))
passed every mocked test, and our agent's replay of the recorded polls, at
their five-minute pace, found nothing wrong. Replayed at the pace riders
load the page, every two minutes, the routes' usual loops and garage runs
showed 35 false detours in 12 days. A nightly job that learns each route's
usual shapes fixed it. What we changed: `AGENTS.md` now asks for every push
to be checked against real data, at the pace the code really runs
([#140](https://github.com/vchen017/project-yale-shuttle/pull/140),
[#144](https://github.com/vchen017/project-yale-shuttle/pull/144)). The same
habit later showed that riders following our own "Leave by" made their bus
only 49% of the time (#153).

## Backlog changes for Sprint 4

Six stories planned for Sprint 4 shipped in this sprint: #153, #155, #156
and #157, with [#14](https://github.com/vchen017/project-yale-shuttle/issues/14)
folded into #157, better predictions for buses 30+ minutes away
([#154](https://github.com/vchen017/project-yale-shuttle/issues/154)), and
testing the AI's alerts on real recorded trips
([#158](https://github.com/vchen017/project-yale-shuttle/issues/158)). So did
five of the seven stretch ideas: the hourly AI check
([#159](https://github.com/vchen017/project-yale-shuttle/issues/159)), the
browser test ([#160](https://github.com/vchen017/project-yale-shuttle/issues/160)),
the AI's track record on real alerts
([#162](https://github.com/vchen017/project-yale-shuttle/issues/162)),
following your bus ([#163](https://github.com/vchen017/project-yale-shuttle/issues/163))
and the phone app ([#164](https://github.com/vchen017/project-yale-shuttle/issues/164)).
Sprint 4 keeps getting production ready for the A/B run
([#47](https://github.com/vchen017/project-yale-shuttle/issues/47)), deleting
a rider's calendar data ([#9](https://github.com/vchen017/project-yale-shuttle/issues/9)),
deciding what to do with the stuck-countdown rule after its measurement
([#213](https://github.com/vchen017/project-yale-shuttle/issues/213)), and our
report, retrospective and checklist
([#45](https://github.com/vchen017/project-yale-shuttle/issues/45),
[#48](https://github.com/vchen017/project-yale-shuttle/issues/48),
[#51](https://github.com/vchen017/project-yale-shuttle/issues/51)). Making the
long waits better ([#118](https://github.com/vchen017/project-yale-shuttle/issues/118))
closed as measured: nothing beat the shipped predictor. In the backlog wait
the real stops ([#54](https://github.com/vchen017/project-yale-shuttle/issues/54))
and two stretch ideas: limiting how often a rider can ask the AI
([#161](https://github.com/vchen017/project-yale-shuttle/issues/161)) and
asking it in your own words
([#165](https://github.com/vchen017/project-yale-shuttle/issues/165)).
