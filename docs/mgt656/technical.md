# Technical notes

## Technical-challenge items

### 1. CI and CD (Delivery)

Every change is checked before it merges, staging deploys itself, and
production changes only when we decide to promote a commit that staging has
already run.

- **CI:** every pull request and push to `main` runs Ruff (lint) and the test
  suite against PostgreSQL 17, and checks that the migrations match the models.
  Branch protection on `main` requires that job and one approval, admins
  included. Files: `.github/workflows/ci.yml`, `ruff.toml`.
- **CD to staging:** Render redeploys `yale-shuttle-staging` on every merge to
  `main`. Files: `render.yaml`, `build.sh`.
- **Promotion to production:** the "promote to production" workflow deploys
  one commit that is on `main` and passed CI, through Render's deploy hook, then
  waits until production's `/healthz` reports that commit and checks the log-in
  and A/B pages. Production never deploys on merge. Files:
  `.github/workflows/promote.yml`, `core/views.py` (`healthz`).
- **Safe failures and rollback:** a failed build or migration leaves the
  previous deploy serving; a version that can't answer `/healthz` never goes
  live; rolling back means promoting the previous good commit. See "When a
  deploy goes wrong" in the README.
- **Pull requests:** [#63](https://github.com/vchen017/project-yale-shuttle/pull/63) (production's own database and the promote
  step, for [#34](https://github.com/vchen017/project-yale-shuttle/issues/34)) and [#67](https://github.com/vchen017/project-yale-shuttle/pull/67) (Ruff on every pull request, and how
  to roll back, for [#38](https://github.com/vchen017/project-yale-shuttle/issues/38)).
- **See it working:** any pull request's Checks tab; the Actions tab's
  "promote to production" runs; and `/healthz` on
  [staging](https://yale-shuttle-staging.onrender.com/healthz) and
  [production](https://yale-shuttle.onrender.com/healthz), which show the
  commit each one runs.

### 2. An evaluation set for the AI (AI)

A fixed set of trips with the decisions we expect from the notification LLM,
run like tests: in CI with the LLM mocked, and by hand against the real model
([#39](https://github.com/vchen017/project-yale-shuttle/issues/39), growing
the set from [#37](https://github.com/vchen017/project-yale-shuttle/issues/37)).

- **The set:** `assistant/evals.py` holds 26 example trips, each with the
  decision we expect and the answer a good model would give. They cover buses
  on time, buses running late, tight trips, routes with no prediction, and the
  live feed being down (with our prediction, and with nothing at all). Each
  case is graded as notify, stay quiet, or "either is fine" for judgment calls.
  Whatever the model says, any notification must come before the rider has to
  leave for the stop, and no notification is allowed when there is no arrival
  time to time it by.
- **In CI (LLM mocked):** `assistant/test_evalset.py`, `tests.py` and
  `test_agent.py` check that the set is big enough and covers every situation,
  that every case is turned into the request we mean to send (including
  "the feed is unavailable" and "no prediction" in words, never blank), that
  each case's good answer passes through both the one-shot decision and the
  tool-using agent, and that fourteen kinds of malformed answer and five kinds
  of failure (a timeout, no route, an HTTP 500, a rate limit, a dropped
  connection) become "don't notify" for every case without crashing. No test
  reaches the network.
- **Against the real model:** `OPENROUTER_API_KEY=... python manage.py
  evaluate_assistant` runs the same cases through OpenRouter and prints
  PASS/FAIL per case and how many decisions match (`--agent` runs them through
  the tool-using agent instead). An unreachable model is reported as an error,
  not scored as a decision, so an outage can't look like a result.
- **Real recorded trips** ([#158](https://github.com/vchen017/project-yale-shuttle/issues/158)): `evaluate_assistant --replay` also asks the
  model about real trips from the recorded history (`assistant/replay.py`): moments a
  rider could have asked, on the days the accuracy dashboard holds out, with the
  arrival times the feed and our predictions gave then. Only the rider's deadline
  and walk are made up, from fixed values around the bus's real arrival, so every
  run replays the same trips. It reports the **on-time rate** of the alerts (the
  bus reached the stop no earlier than the rider's planned arrival, give or take 2
  minutes, as the dashboard scores the trip-watch alerts) and how many of the
  riders the real bus left under 15 minutes were **told**. Run it after loading
  history: `python manage.py import_history --since 2026-11-21`, then
  `OPENROUTER_API_KEY=... python manage.py evaluate_assistant --replay --since
  2026-11-21 --until 2026-12-02 --trips 30` (add `--agent` for the agent). The
  invented set also has four overnight cases (midnight to 6 AM, including a
  prediction that points at the next evening's bus) and fails any message that
  writes a time without AM or PM, like "15:47". The replay's own tests use a small
  fixture history and a mocked model.
- **Pull requests:** [#66](https://github.com/vchen017/project-yale-shuttle/pull/66) (the one-shot decision, [#37](https://github.com/vchen017/project-yale-shuttle/issues/37)),
  [#115](https://github.com/vchen017/project-yale-shuttle/pull/115) (the tool-using agent, [#28](https://github.com/vchen017/project-yale-shuttle/issues/28)) and [#141](https://github.com/vchen017/project-yale-shuttle/pull/141) (the
  22-case set and its tests, [#39](https://github.com/vchen017/project-yale-shuttle/issues/39)).
- **See it working:** any pull request's Checks tab runs the set with the LLM
  mocked; `evaluate_assistant` runs it against the real model.
- **Scores** (`openai/gpt-4o-mini`, the site's model; each run is recorded with its
  date, the model (`OPENROUTER_MODEL`) and the score):

  | Date | Prompt | One-shot | Agent |
  |---|---|---|---|
  | Nov 29, 2026 | first | 12 of 22 | 16 of 22 |
  | Nov 29, 2026 | numbered rules, room figure, 12-hour times, quiet rule held in code ([#201](https://github.com/vchen017/project-yale-shuttle/issues/201)) | **22 of 22** | **21 of 22** |
  | Dec 1, 2026 | same prompt, on the 26-case set (four overnight cases, AM/PM check) ([#158](https://github.com/vchen017/project-yale-shuttle/issues/158)) | **26 of 26** | 22 of 26 |
  | Dec 1, 2026 | same prompt, alert times moved and riders with little room told in code ([#223](https://github.com/vchen017/project-yale-shuttle/issues/223)) | **26 of 26** | **26 of 26** |

  Real recorded trips (Dec 1, 2026, same model; 30 trips from Nov 21, 24 and 30,
  `evaluate_assistant --replay --since 2026-11-21 --until 2026-12-02`, with `--agent`
  for the agent row). The last row is a stand-in that always alerts 10 minutes
  before the time to leave, to show what the feed's own times allow:

  | | Alerts | On time | Riders who needed telling that were told |
  |---|---|---|---|
  | One-shot | 19 | 58% (11 of 19) | 86% (12 of 14) |
  | Agent | 14 | 57% (8 of 14) | 64% (9 of 14) |
  | Always alert | 30 | 63% (19 of 30) | 100% (14 of 14) |

  After the fix in [#223](https://github.com/vchen017/project-yale-shuttle/issues/223) (same model, same command, same 30 trips, plus a run on 60):

  | | Trips | Alerts | On time | Told, of those who needed it |
  |---|---|---|---|---|
  | One-shot | 30 | 18 | 56% (10 of 18) | 93% (13 of 14) |
  | Agent | 30 | 16 | 62% (10 of 16) | 86% (12 of 14) |
  | One-shot | 60 | 30 | 60% (18 of 30) | 85% (23 of 27) |
  | Agent | 60 | 29 | 59% (17 of 29) | 85% (23 of 27) |

  The agent went from 64% told to 86% on the same 30 trips. The misses left are
  riders the feed and our prediction said had room, whose real bus came sooner than
  shown: of the 27 who needed telling in the 60 trips, 22 had a shown time that
  already said under 15 minutes, and the AI tells all of those (the code does, when
  the model says no). The other 5 are errors in the arrival times, not the AI's. The
  on-time rate did not move: it is set by those times.

  Fresh trips, not used to find or fix anything (Dec 1, 2026): the 60 trips above were
  the ones the fix was built on, so 45 more were drawn from the same held-out days
  (Nov 21, 24 and 30), excluding those 60, with every deadline moved 3 minutes. The
  fix did not carry over as well as the numbers above suggest:

  | | Trips | Alerts | On time | Told, of those who needed it |
  |---|---|---|---|---|
  | One-shot | 45 | 17 | 71% (12 of 17) | 75% (15 of 20) |
  | Agent | 45 | 19 | 79% (15 of 19) | 80% (16 of 20) |
  | Always alert | 45 | 45 | 87% (39 of 45) | 100% (20 of 20) |

  So 75 to 80% told is the number to quote, not 85 to 93%. Nov 27, the one other held-out
  day, has no ETA rows in the recorded data, so no unseen day was available. Rerun:
  draw trips with `replay.replayed_cases(...)`, drop those in the first 60.
  The always-alert row is higher on both columns, so an AI that says "no" is costing
  riders: the prompt still talks the model out of alerts for riders who needed one.

  Before #223, read: the on-time rate is set mostly by how right the arrival times are, not by the
  AI, so it can't beat the always-alert row by much; 30 trips and 14 to 19 alerts
  also leave a wide margin. What the AI controls is who gets told, and that is where
  it falls short. The agent missed 5 of the 14 riders who needed telling: in one the
  model put the alert after the rider's deadline for a late bus and our check refused
  it, and in four it chose to stay quiet with 4 to 10 minutes of real room. The same
  refusal caused 3 of its 4 misses on the invented set. The one-shot prompt missed 2,
  both riders the real bus left four minutes, where the feed's time had shown more room.

  What the first run missed: the model stayed quiet when a rider should be told
  (a bus after the deadline, or five minutes before it), notified riders with an
  hour or more to spare, and wrote times like "09:32". The new prompt gives it the
  minutes from the bus to the deadline, worked out in code, with numbers for when
  to notify, and asks for "9:32 AM". The rider-with-room-to-spare rule is also
  held in code, as the leave-by rule already was, because the model kept
  ignoring it. An hour to spare only counts as plenty when the bus after this
  one would still get the rider there: weekend daytime Blue runs one bus about
  once an hour, so there the bus an hour early is often the last good one. The
  tools tell the model when the next bus comes, from the feed or, when it
  lists no later bus, from the recorded gaps between buses
  ([#203](https://github.com/vchen017/project-yale-shuttle/issues/203)). The one agent miss is a late bus where the model put its alert
  after the rider's deadline, which our check refuses.
  **Read these with care:** the prompt was tuned while looking at these same 22
  cases, so the score is optimistic. The real test is the recorded trips from
  [#158](https://github.com/vchen017/project-yale-shuttle/issues/158).

### 3. Scheduled jobs (Backend)

The jobs that keep the app current without anyone clicking: trip
notifications, calendar refreshes, and loading new shuttle history, each run
recorded and safe to repeat ([#40](https://github.com/vchen017/project-yale-shuttle/issues/40)).

| Job | When (Eastern) | What it does |
|---|---|---|
| `import_history` | daily, 4:17 AM | loads the recorder's latest shuttle history ([#22](https://github.com/vchen017/project-yale-shuttle/issues/22)) |
| `record_usual_shapes` | daily, 4:41 AM | learns the hours when each route's buses usually leave their drawn path, like evening loops and the walk to the garage, so the detour warning skips those hours ([#55](https://github.com/vchen017/project-yale-shuttle/issues/55)) |
| `fit_calibration` | daily, 5:29 AM | refits how far off the feed's countdowns run, which our predictions correct for |
| `score_accuracy` | daily, 5:53 AM | scores our predictions for the accuracy dashboard ([#17](https://github.com/vchen017/project-yale-shuttle/issues/17)) |
| `refresh_calendars` | hourly, at :41 | re-reads riders' connected calendars ([#25](https://github.com/vchen017/project-yale-shuttle/issues/25)) |
| `check_ai` | hourly, at :43 | asks the AI agent about a fixed test trip, and fails if it doesn't answer ([#159](https://github.com/vchen017/project-yale-shuttle/issues/159)) |
| `notify_trips` | hourly, at :45 | watches trips in the next 2 hours and sends the AI agent's notifications ([#29](https://github.com/vchen017/project-yale-shuttle/issues/29)) |

- **Where they run:** on GitHub's machines, against production's database:
  `.github/workflows/jobs.yml`, free for a public repo. GitHub starts
  scheduled runs hours late or not at all: 8 to 9 hours late in November 2026.
  So the job clock (`.github/workflows/clock.yml`, `jobs/clock.py`) keeps time
  instead. Each clock run stays up about 5 hours, starts each cron line's run
  in its minute, then queues the next clock run, handing it the first minute
  it didn't keep, so a run that starts late catches up instead of skipping a
  start ([#189](https://github.com/vchen017/project-yale-shuttle/issues/189)).
  GitHub's own schedule stays as the backup, and steps aside while the clock
  is working.
- **Handling failure:**
  - Every run is recorded with its start, end, trigger and summary or
    traceback. A failed job also fails its workflow run in the Actions tab.
  - Runs of the same job never overlap: a unique constraint on unfinished runs
    makes a second one step aside.
  - Every job is safe to run late, twice, or after a skipped run.
  - Jobs refuse to run new code against a database that's missing one of its
    migrations.
  - To keep within Neon's free plan, they touch the database hourly at most.
- **Main files:**
  - `jobs/registry.py` (the `@job` decorator)
  - `jobs/runner.py` and `jobs/models.py` (running and recording)
  - `jobs/management/commands/run_job.py`
  - `jobs/clock.py` and each app's `jobs.py`
  - the two workflows
- **Pull requests:**
  - [#69](https://github.com/vchen017/project-yale-shuttle/pull/69): the runner, run log and daily import
  - [#124](https://github.com/vchen017/project-yale-shuttle/pull/124): scoring in a few bulk reads
  - [#125](https://github.com/vchen017/project-yale-shuttle/pull/125): the calendar refresh
  - [#129](https://github.com/vchen017/project-yale-shuttle/pull/129): the usual-shapes job for detours
  - [#130](https://github.com/vchen017/project-yale-shuttle/pull/130): the job clock
  - [#142](https://github.com/vchen017/project-yale-shuttle/pull/142): trip notifications
- **See it working:** `/admin/` → Scheduled jobs lists every run, and "job
  clock" under what started it marks an on-time run. Also the Actions tab's
  "scheduled jobs" and "job clock" runs, and `python manage.py run_job --list`.

### 4. Per-user AI usage limits (AI)

Each rider can send the AI trip agent 10 questions an hour from the
when-to-leave page, so one rider can't use up our OpenRouter credits
([#161](https://github.com/vchen017/project-yale-shuttle/issues/161)).

- **The limit:** every question that goes to the AI is saved with its rider and
  time. Once a rider has sent 10 in the last 60 minutes, the 11th isn't sent,
  and the page says "You've asked the AI 10 times in the last hour: ask again
  at 10:26 PM", with Try again. The hour rolls: each question stops counting an
  hour after it was asked. The time shown is when the oldest of the ten does,
  rounded up to the next minute, so asking at that time always works.
- **What counts:** only questions that reach the model.
  - A saved answer shown again (the same event, asked about within 5 minutes)
    doesn't count, and a rider over the limit still sees it.
  - A question with nothing to ask about is given back: no Home saved, no bus
    to catch, the live feed down, or an event that has started or is too far
    off.
  - Trip notifications and the hourly `check_ai` job are the site's own calls,
    so they don't count against any rider.
- **Handling failure:**
  - The counts are in the database, not in memory, so a deploy, a restart or
    Render's sleep doesn't reset them.
  - Each rider's questions are checked one at a time (PostgreSQL locks their
    user row), so two sent at once, from a double tap or two tabs, can't both
    slip under the limit.
  - A question the model failed on (a timeout, an error, or an answer that made
    no sense) still counts, since it may have cost credits.
  - With no OpenRouter key set, the page says the site isn't set up to reach
    the AI, and nothing counts.
- **Admins:** `/admin/` → AI questions lists every question with its rider and
  time, filtered by rider ("By user") or date. Questions can't be added or
  edited there, and riders can't open it.
- **Tests:** 14 in `notifications/test_ask_limit.py`, with the model and the
  feed mocked: the 10th question goes to the AI and the 11th doesn't; the limit
  lifts as questions turn an hour old; the time shown is never too early; each
  rider has a limit of their own; saved answers, given-back questions, failed
  questions and a missing key count as described above; the page shows the
  message with and without JavaScript; and only admins see the admin page.
- **Against real data** (Dec 8, 2026, 10:15 PM, with the live feed, the demo
  rider, and nine questions saved 10 to 50 minutes earlier; the model was
  stubbed, so nothing went to OpenRouter): the 10th question was answered from
  the live night Blue in 0.4 seconds, the 11th was refused in under 0.1 seconds
  with "ask again at 10:26 PM", and the admin page listed all 10. How it was run
  is in [#247](https://github.com/vchen017/project-yale-shuttle/pull/247).
- **Main files:** `notifications/ask.py` (`start` and `ask_again_at`),
  `notifications/models.py` (`AgentAsk`), `notifications/admin.py`, and
  `notifications/migrations/0006_agent_asks.py`.
- **Pull request:** [#247](https://github.com/vchen017/project-yale-shuttle/pull/247)
  (the limit and its admin page, for [#161](https://github.com/vchen017/project-yale-shuttle/issues/161)).
- **See it working:** `/admin/` → AI questions on
  [staging](https://yale-shuttle-staging.onrender.com/admin/) or
  [production](https://yale-shuttle.onrender.com/admin/), and When to leave
  once a rider has asked 10 times in an hour.

### 5. Structured LLM output that drives app behavior (AI)

The trip agent never answers in free text that we pass along. It answers in a
fixed JSON shape, and code checks that answer and acts on it: it decides
whether a rider is alerted, times the push the trip-notification job sends, and
fills in the verdict the when-to-leave page shows
([#37](https://github.com/vchen017/project-yale-shuttle/issues/37),
[#28](https://github.com/vchen017/project-yale-shuttle/issues/28),
[#29](https://github.com/vchen017/project-yale-shuttle/issues/29)).

- **The shape:** exactly three keys. `notify` is true or false. `notify_at` is
  an ISO 8601 time with a UTC offset, or null when not notifying. `message` is
  plain text of at most 160 characters, empty when not notifying. Anything
  else is refused: other or missing keys, wrong types, a time with no offset or
  that isn't a time, a message that is empty or too long. A model that answers
  in prose after using its tools is asked once more with the tools off, which
  turns on OpenRouter's JSON mode.
- **What the app does with it:**
  - The trip-notification job holds the decision and sends the push at
    `notify_at`, waking for it. One that falls due before the job's next run
    is sent at once.
  - The when-to-leave page shows it as "Alert at 9:42 AM", "Alert now" or "No
    alert right now", with the notification it would send and what it checked
    ([#148](https://github.com/vchen017/project-yale-shuttle/issues/148)).
- **Held in code, not left to the model:**
  - A `notify_at` after the time to leave or the rider's deadline is moved to
    10 minutes before the earlier of the two
    ([#223](https://github.com/vchen017/project-yale-shuttle/issues/223)).
  - "Don't notify" for a rider the bus leaves under 15 minutes, or who will be
    late, becomes an alert built from the arrival times (#223).
  - "Notify" for a rider with an hour or more to spare is held back, unless
    our prediction is 10 or more minutes later than the feed's time, or the
    bus after theirs comes too late
    ([#201](https://github.com/vchen017/project-yale-shuttle/issues/201)).
  - "Notify" with no arrival time to go by is refused.
- **Typed questions** ([#165](https://github.com/vchen017/project-yale-shuttle/issues/165)):
  the answer to a rider's own question is a JSON object with one key,
  `answer`. Before the card shows it, every clock time in it has to be within
  a minute of one the tools gave the model or one the rider wrote. Otherwise
  the card says "Couldn't answer: its answer named a time the live bus times
  don't". A rider types a question or taps one of three ready ones ("Will I
  make it if I leave now?", "When's the bus after this one?", "Is the bus
  running late?"), about any trip in the next two hours
  ([#260](https://github.com/vchen017/project-yale-shuttle/issues/260),
  [#264](https://github.com/vchen017/project-yale-shuttle/issues/264)) or,
  once it's past "Leave by", about the bus the card follows
  ([#261](https://github.com/vchen017/project-yale-shuttle/issues/261)).
- **Handling failure:** an answer that doesn't fit counts as "don't notify",
  since a missing alert is better than a wrong one. A rider who asked sees
  "Couldn't answer" with the reason instead of a "no" the model never gave.
  The same goes for an outage or a model that runs past 90 seconds.
- **Tests:**
  - `assistant/test_evalset.py` runs each of 14 kinds of malformed answer
    through every one of the 26 cases, both through the one-shot decision and
    through the agent, and every one becomes "don't notify" without crashing.
  - `assistant/test_agent.py` covers the rules held in code above.
  - For typed questions, `assistant/test_question.py` has 15 tests, and the
    eval set has 7 typed-question cases (`evals.QUESTION_CASES`): when to
    leave, the rider's own time, the feed down, no prediction, the bus after,
    across midnight, and off topic. Through the agent with the model mocked,
    each good answer is shown and each of 11 bad ones is refused: a made-up
    bus time, the wrong half of the day, a time from a tool that had nothing to
    give.
- **Against real data:**
  - On 45 recorded trips it hadn't seen, the decisions this JSON carries
    alerted 75 to 80% of the riders whose real bus left them under 15
    minutes (item 2).
  - On the live feed on Dec 11, 2026, a typed question was answered "Leave by
    9:52 AM for the 9:53 AM bus". An answer naming a bus 7 minutes after the
    real one was refused. Rerun it with `scripts/ask-the-ai/live_check.py`
    ([#251](https://github.com/vchen017/project-yale-shuttle/pull/251)).
- **Main files:** `assistant/decide.py` (`REPLY_FORMAT`, `parse_answer`,
  `settle`, `must_tell`, `plenty_of_room`), `assistant/agent.py` (`converse`
  and `_decision`), `assistant/question.py`, `notifications/trips.py`
  (`send_due`) and `notifications/ask.py`.
- **See it working:** log in as the rider on
  [staging](https://yale-shuttle-staging.onrender.com/when-to-leave/) or
  [production](https://yale-shuttle.onrender.com/when-to-leave/). The home
  page's AI strip leads to the next trip
  ([#266](https://github.com/vchen017/project-yale-shuttle/issues/266)). On
  When to leave, "Ask the AI trip agent" shows the decision, and the box on
  the next trip card (above the map on a phone) takes a typed or one-tap
  question.

## Testing strategy

- Django `TestCase` tests for each app, run with `python manage.py test`. CI runs
  them against PostgreSQL on every pull request.
- The A/B test page is tested over HTTP the way a browser uses it: each visitor
  keeps their variant, one impression per visitor, at most one click, the
  CSRF-protected form, the 50/50 split, and `preferred` chosen by click rate.
  Clearing our own visits before the graded run (#47) is tested too:
  `reset_abtest` deletes nothing without `--yes`, and the tests run its
  workflow's script to check it deletes only once someone types the site's
  name.
- The seed command is tested for being safe to rerun, for refusing to run
  without passwords, for creating each app's demo data (#46) without undoing an
  admin's changes, and for never adding A/B test visits.
- The main rider workflows run end to end through Django's test client
  (`core/test_rider_workflows.py`): signing up and landing on the stops map,
  turning notifications on and sending a test, logging out, logging back in,
  and a wrong password.
- One journey runs in a real browser (`e2e/`, #160): headless Chromium,
  driven by Playwright, against Django's live test server, so the page's
  JavaScript runs. A rider logs in, opens When to leave, sees the next trip
  with its map drawn by MapLibre, asks the AI trip agent, and sees its answer
  arrive through the page's own polling. The model and the feed are mocked
  on the server; in the browser, Bootstrap and MapLibre come from copies
  checked against the hashes the templates pin (`python -m e2e.assets`), the
  map's style is a stand-in without tiles, and any other outside request is
  refused: anything but the icon font fails the test. Breaking the page's
  polling makes it fail. CI installs the browser and runs it with every pull
  request.
- When the shuttle feed is slow, down or answers garbage, every page still
  loads, because none waits on the feed; the map's data answers 503 and the
  map says live data is unavailable. Requests time out after 5 seconds.
  Answers are reused for 30 seconds at most, so once the feed goes down,
  riders never see old times as if they were live. Stale bus positions get
  their own warning in
  [#58](https://github.com/vchen017/project-yale-shuttle/issues/58).
- Every outside service is mocked: the Downtowner feed
  (`transit.downtowner.urlopen`), OpenRouter (`assistant.openrouter.urlopen`),
  push services (`notifications.push.webpush`), riders' calendar addresses
  (`calendars.ical.urlopen`) and the recorder's GitHub reads
  (`history/sources.py`). Running the whole suite with outbound connections
  blocked finds none. The prediction evaluation (`evaluate_predictions`)
  runs entirely on imported history.
- CI, on every pull request: Ruff; a check that every model change has a
  migration; every migration applied to an empty PostgreSQL database; then all
  the tests against PostgreSQL 17.
- Scheduled jobs: the runner, registry and `run_job` are tested against the
  database. A test checks that every job's cron line is in `jobs.yml` and that
  every line starts a job. The job clock runs on a fake clock: each line in its
  minute, the hand-over to the next clock run, and never past its time limit.
- Real recorded data, not only mocks (AGENTS.md, #139): changes to
  predictions, detours and scoring are checked by replaying the recorder's
  history. For example, the accuracy scoring was measured on 20,145 real
  queries before and after #124.
- Not tested automatically:
  - The rest of the browser JavaScript (the notification switch, the trip
    search, the shared trip's page) and real push delivery. We check those by
    hand, in a phone-sized and a desktop-sized window, before each submission.
  - The real model's answers. They cost money and vary from run to run, so
    `evaluate_assistant` runs them by hand.
  - The workflows themselves (CI, promotion, the jobs, the clock, and the A/B
    reset beyond its confirm check). They only run on GitHub, so we watch
    their first runs in the Actions tab after each change.
