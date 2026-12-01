# Working on Yale Shuttle

This guide is for everyone on the team and for our AI coding agents. Agents:
read all of it before you change anything, and follow it.

Yale Shuttle is a Django app for Yale shuttle riders: arrival predictions,
crowding, service alerts, and an AI that tells you when to leave. It's our
MGT 656 team project. The course's rules are in
[project-requirements](https://github.com/yale-mgt-656-fall-2026/project-requirements),
and issue #51 tracks every requirement.

## Starting an issue

1. On the issue's GitHub page, click **Create a branch** under "Development",
   so the branch and its pull request link to the issue. Move the card to
   In Progress on the [board](https://github.com/users/vchen017/projects/1).
2. Tell your agent: *"Read AGENTS.md, then do issue #N in
   vchen017/project-yale-shuttle. Meet every acceptance criterion, follow its
   'How it connects' notes, add tests that mock outside services, and open a
   pull request using the template."*
3. Read what it wrote before you open the pull request. It's your work, and the
   description asks what you changed or rejected.

## Run it

Python 3.12, with [uv](https://docs.astral.sh/uv/):

```sh
uv venv && uv pip install -r requirements.txt
export DJANGO_DEBUG=1   # local only: SQLite and a throwaway secret key
.venv/bin/python manage.py migrate
SEED_ADMIN_PASSWORD=pick-one SEED_RIDER_PASSWORD=pick-another .venv/bin/python manage.py seed
.venv/bin/python manage.py runserver
```

Tests: `DJANGO_DEBUG=1 .venv/bin/python manage.py test`. The browser test
(`e2e/`) is skipped until you install `requirements-dev.txt`, then run
`.venv/bin/python -m playwright install chromium-headless-shell` and
`.venv/bin/python -m e2e.assets` once (on macOS 13, add `E2E_CHANNEL=chrome`
to use your installed Chrome instead). Lint:
`uvx ruff check --fix .` (the rules are in `ruff.toml`). CI runs the linter and
the tests against PostgreSQL on every pull request, and checks that the
migrations match the models. GitHub won't merge until all of them pass.

Your laptop runs the app on SQLite, but CI and the servers use PostgreSQL. When
tests pass locally and fail in CI, that difference is the usual cause, so avoid
database-specific tricks. SQLite also ignores `max_length`, which PostgreSQL
enforces: size text fields for the longest real value, and use that value in a
test.

## Where code goes

| Folder | What's in it |
|---|---|
| `config/` | Settings, all read from environment variables, and the main URL list |
| `accounts/` | The user model (`accounts.User`), sign-up and log-in |
| `abtest/` | The graded A/B test page and its stats. Leave it alone unless an issue says otherwise |
| `core/` | The home page, the error pages and the `seed` command |
| `templates/` | All HTML. Every page extends `base.html` |
| `core/static/core/app.css` | Our Yale-blue styles, on top of Bootstrap 5 |
| `docs/mgt656/` | Course docs: `team.yaml`, sprint reports, `technical.md` |

Each new feature area gets its own Django app, so we don't edit the same files
or create clashing migrations:

| App | Owner | What goes in it |
|---|---|---|
| `transit` | Vivian, then Ishita | The live Downtowner feed (#36) and the next-buses page (#24) |
| `history` | Ayush | The imported shuttle history (#22), our predictions (#23), riders' missed-bus reports (#6) and the accuracy dashboard (#17) |
| `alerts` | Ishita | Service alerts (#13, #20) |
| `crowding` | Ishita | Riders' crowding reports, and crowding now and by time of day (#12) |
| `places` | Ishita | Riders' saved places: Home and favourites (#7) |
| `calendars` | Vivian | Riders' connected calendars and their imported events (#25), and the trip plans behind the when-to-leave page (#26) |
| `accessibility` | Ishita | Step-free travel: which routes and buses need no steps (#15) |
| `detours` | Ayush | Detour detection: the samples it folds and the routes' usual off-path hours (#55) |
| `buildings` | Austin | Yale buildings by the names riders use, for the trip search (#98) |
| `notifications` | Vivian | Browser push: riders' devices and sending to them (#27), the trip-notification job (#29), and asking the trip agent from the when-to-leave page (#148) |
| `assistant` | Austin | The AI feature (#37, #28) |
| `jobs` | Vivian | The scheduled-job runner and its run log (#40). Each app's own jobs go in its `jobs.py` |
| `sharing` | Vivian | Live trips a rider shares with a friend: the link, its page and stopping it (#10) |

Later areas, such as trips and crowding, get new apps the same way. Only change
another app's code or migrations when your issue says to, and tell its owner.

## Rules

- **Check facts instead of guessing.** Look up names, IDs, URLs and course
  rules at their source. If you have to assume something, say so in the pull
  request. Review data files like `docs/mgt656/team.yaml` as closely as code:
  in Sprint 1 an agent matched names to GitHub accounts by list order and
  swapped two.
- **Time zones.** The site shows Eastern time (`TIME_ZONE` is
  `America/New_York`, with `USE_TZ` on), but the Downtowner feed and the
  recorded history are in UTC. Use `django.utils.timezone.now()`, never
  `datetime.now()`, and keep every datetime time-zone aware: stored in UTC,
  shown in Eastern.
- **Settings and secrets come from environment variables**, read in
  `config/settings.py`. Keys, passwords and connection strings never go in the
  repo, tests or fixtures.
- **Tests never reach the outside world.** Mock the Downtowner feed, OpenRouter,
  push services (`notifications.push.webpush`) and anything else on the
  network. The course checks this.
- **Test against real data, not only mocks.** Mocked tests prove the logic,
  not that it survives our data, and every one of these bugs passed its mocks:
  a malformed feed answer that would have been a 500 on four pages (#135);
  buses going to or from the garage that looked like 23 false detours when
  replayed over the recorded polls (#129); a 23-minute ride on a short trip
  that only showed against the live feed (#132); a crowding refresh that
  deleted samples an admin had removed (#137). Before every push, including
  fixes after a review, think about the real data the code will meet, and say
  what you checked in the description or in your reply to the review:
  - the **live feed**: missing fields, wrong types, stale positions, buses off
    their path at the start and end of service, routes and stops that changed;
  - the **recorded history**: gaps, partly imported days, data from before a
    route or stop changed;
  - **rows people changed**: moderated reports, saved places, anything an
    admin or rider edited or removed.

  Where you can, run the change against the live feed (the tests stay
  mocked) or replay it over the recorded polls, and write down what you saw.
  If you couldn't, say that. A pass on mocks alone is not "works".
  `manage.py import_history --since YYYY-MM-DD` loads the recorded polls
  (buses, ETAs, route status) into your local database. It takes minutes a
  day, so a few days is usually enough.

  Make the check one someone else can repeat:
  - **Match the pace the code really runs.** A page that reads the feed on
    every visit can see a bus every minute or two, but the recorded polls are
    5 minutes apart, so a replay of the polls can miss what visitors would
    see. Watch the live feed at the real pace too, or say what the replay
    can't show.
  - **Say how to rerun it:** the command or script, and the dates you used,
    so a reviewer gets the same numbers. Reviews that cite real data do the
    same.
  - **When a review reports a result from real data, rerun that case** before
    you push a fix, and reply with what you got.
- **Answers riders can act on, at any hour.** Check what the code says at
  night, on weekends, at the start and end of service, and when no bus is
  running. Then it should say so, not predict a wait. Anything about a later
  time, like tonight's event or tomorrow's class, uses the routes that run
  then, not the ones running now (`calendars.plans.routes_running_at`). Never
  show a time that has already passed, or a bus the rider can't walk to in
  time.
- **Input as riders really give it.** Test with what calendars and phones
  actually send: full addresses the way Google, Apple and Outlook write them
  ("986 Chapel St, New Haven, CT 06510, USA"), `webcal://` links, and empty or
  very long fields. A common piece, like the city, state or ZIP code, must
  never make a match on its own.
- **The LLM is called from the server only**, through OpenRouter, with the key
  in `OPENROUTER_API_KEY`. Never from browser JavaScript.
- **Scheduled jobs** go in your app's `jobs.py`, with `@job(schedule=...)` and the
  same cron line in `.github/workflows/jobs.yml` (see `jobs/registry.py`). Make
  them safe to run late, twice, or after a skipped run. Touch the database
  hourly at most: Neon stays awake 5 minutes after each use, and its free plan's
  100 compute hours a month cover staging and production together, so a job
  every 5 minutes would use them up and suspend both databases.
- **Nothing lasting on local disk or in memory.** Data goes in the database.
  The servers' disks are wiped on every deploy, and their memory, Django's
  cache included, whenever they restart or sleep (Render's free plan sleeps
  after 15 quiet minutes). Each process also has its own cache: there's no
  shared `CACHES` setting.
- **Pages answer in a second or two.** Render's free plan runs the site as one
  gunicorn worker, which stops a request after 30 seconds, and nobody else
  gets a page while it runs. Time anything that reads a lot of history, or a
  big download like a calendar, against real data. If it's slow, do the work
  in a scheduled job and have the page show the saved result.
- **`render.yaml` changes Render as soon as it's on `main`.** Render syncs the
  Blueprint, so a service added there is created when it merges. Everything
  stays on free plans: no cron jobs or paid services (scheduled work goes in
  `jobs.yml`). Keep `/healthz` answering 200 over plain HTTP, since Render's
  health checks use it.
- **Schema changes are migrations**, committed with the code that needs them.
  Keep them safe for the previous version to run against, so a rollback works:
  add tables and nullable columns freely, and remove or rename things in a
  later pull request.
- **New packages** go in `requirements.txt` with an exact version (`name==1.2.3`).
- **Pages** extend `templates/base.html`, use Bootstrap 5 and our Yale-blue
  styles, and work on a phone and a desktop. Reuse what's there so new pages
  match: forms use `BootstrapFormMixin` from `accounts/forms.py` and the
  `templates/registration/_fields.html` partial, which shows errors properly,
  and icons come from Bootstrap Icons (`<i class="bi bi-...">`), already loaded
  in `base.html`.
- **Users:** point to them with `settings.AUTH_USER_MODEL`. Admin-only pages
  check `is_staff`.
- **Demo data:** if graders need data to see your feature, add a `demo.py` to
  your app with `seed(accounts, stdout)` (see `alerts/demo.py`). The `seed`
  command runs it on every deploy, so it must be safe to run twice and leave
  alone anything an admin has changed since. Put dated demo data at fixed
  Eastern times on the coming days, not at times relative to the deploy, so
  it's still there whenever graders look. Never add A/B test visits: the
  graded A/B run counts every visit.
- **Don't break what graders use.** The seed command manages the two grader
  logins (`admin@example.com` and `rider@example.com`), so leave them alone.
  Never change A/B test data, except deleting our own visits right before the
  graded run (#47). Production is updated only through the promote step (#34),
  and nobody changes it during the A/B run.
- **Small pull requests:** one issue each.

## Done means

- Every acceptance criterion in the issue is met.
- Tests cover it, with outside services mocked, and they pass.
- You checked it against real data (see Rules) after your last change, and the
  pull request says what you saw, or why you couldn't.
- Any migrations are included.
- Your branch has the latest `main` merged in, and the tests pass after it.
  Reread any config file the merge touched (`render.yaml`, settings,
  workflows): git can put a line in the wrong block without a conflict.
- The description matches the code. If the approach changes during review,
  update the description, and the issue's acceptance criteria if they change.
- It works in a phone-sized and a desktop-sized window.
- The pull request uses the template: `Closes #N`, what the AI produced, what
  you changed or rejected, and how you tested it.
- A teammate approved it. GitHub asks all of us automatically, and one approval
  is enough.
- After merging, it works on staging, https://yale-shuttle-staging.onrender.com,
  which redeploys from `main` within about a minute.
- The team update (below) is posted in our team chat.

## When you finish

Agents: after opening the pull request, end with a short message the person can
paste into our team WhatsApp, in a code block. Write it in their voice, casual
and lowercase, in at most five lines:

- what's done, with the pull request link
- who it unblocks, or what comes next
- anything a reviewer should look at
- "working with the AI": one thing that worked or didn't, and what you changed,
  if there was one. The sprint report's "working with your agents" section
  needs these

For example:

```
opened the PR for the live shuttle feed: https://github.com/vchen017/project-yale-shuttle/pull/NN
it caches for 30 seconds and says when the feed is down instead of crashing
ishita, once it's merged you can start the next-buses page. can someone review?
working with the AI: its first tests called the real feed, so i had it mock the feed instead
```

## Deadlines and sprint reports

- Every deadline is 11:59 PM ET, and graders check `main` and staging right
  after. Don't merge code in the last few hours before a deadline, and check
  staging after every merge.
- Each sprint report needs one concrete thing that worked or didn't with our AI
  agents, and what we changed. The "working with the AI" lines in our team
  updates are where whoever writes the report finds them.

## Data sources

- **The live Downtowner feed** at https://yale.downtownerapp.com:
  `routes_routes.php?inactive=true`, `routes_stops.php`, `routes_buses.php`,
  `routes_eta.php?stop=<id>` and `routes_announcements.php`. Go through the
  `transit` helper (#36) rather than calling it directly.
- **The recorded history:** a snapshot every 5 minutes since Oct 26, 2026, in
  [downtowner-recorder](https://github.com/vchen017/downtowner-recorder), under
  `data/<UTC date>/`. Its README describes each CSV's columns, and
  `data/gaps.csv` lists the polls that are missing. Our database gets it once
  a day (the `import_history` job, 4:17 AM Eastern), so during the day its
  newest rows are hours old. Anything about right now reads the live feed; the
  history is for patterns.
- **Yale buildings** for the trip search come from our own list,
  `buildings/data/buildings.json`, matched by the names riders use (#98).
  **Other addresses** come from [Photon](https://photon.komoot.io), a free
  search over OpenStreetMap data. Riders' browsers ask it directly
  (`core/static/core/place-search.js`), because it refuses requests from our
  Render servers. `transit/places.py` matches our stops.
- **Feed quirks we've found** in the recorded data:
  - Route short names aren't unique: "BW" is both Blue – Weekend Daytime
    (route 4) and Blue West (route 16). Always identify routes by their
    numeric `id`.
  - A bus's position can be minutes old. Compare its `lastUpdate` with the
    current time before trusting it (#58).
  - The official routes aren't always right. The evening Blue also drives the
    daytime Blue's northern loop, and moved stops appear only in notices, not in
    the stop list (both in #54).
  - Routes and stops change during the term, for example on Nov 13 (#57).
