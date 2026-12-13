# VET Coordinator - web version (early build)

Multi-tenant web app: many schools, one deployment, one PostgreSQL database.
A cluster layer lets a volunteer see bus numbers (counts only) across schools.

## Run it locally with Docker (recommended)
Needs Docker Desktop. The stack is the web app plus PostgreSQL; the database is not exposed to the network and the app
connects as a limited role (not a superuser, cannot bypass row-level security).
1. `cp .env.example .env` and fill in the two database passwords (and the Google/Microsoft keys). `.env` is git-ignored.
2. `docker compose up --build`   (first run builds the image and creates the database)
3. In another terminal: `docker compose exec web python manage.py seed_demo`
4. Invite yourself: `docker compose exec web python manage.py invite_user --email you@example.com --role editor --school "Demo College A" --base-url http://localhost:8000`
   and open the link it prints. Always use `localhost`, not `127.0.0.1` (the registered redirect addresses use `localhost`).
5. Tests: `docker compose exec web python manage.py test`
Stop with Ctrl+C; `docker compose down -v` also deletes the local database.

## Run it locally without Docker
1. PostgreSQL running, with a database/user named `vetweb` (see `DB_*` env vars in config/settings.py).
2. `pip install -r requirements.txt` (Django, psycopg, django-allauth)
3. `python manage.py migrate`
4. `python manage.py seed_demo`   (SYNTHETIC data only - invented schools and students)
5. `python manage.py runserver`   then sign in at http://localhost:8000
   - `bus.volunteer` (cluster coordinator), `a.editor` / `a.viewer` (School A). Password printed by seed_demo.
6. `python manage.py test`        (102 tests, including database-level isolation, sign-in and import tests)

## How tenancy works (two locks)
1. App lock: every school-owned table has a `school` column, read via `Model.objects.for_school(school)`.
   Form dropdowns are limited to the user's own school, so a forged POST cannot link to another school's rows.
2. Database lock (PostgreSQL row-level security, migration 0002): every school table has a FORCED policy that only
   lets a row through when `school_id` equals the session setting `app.school_id`. Middleware (core/tenancy.py) sets it
   from the signed-in user for each request and clears it afterwards. No setting = no rows and no writes. So even an
   unfiltered query, or raw SQL, only sees one school. The app must never connect as a superuser or BYPASSRLS role
   (a test checks this).
- The Django admin site deliberately does NOT list students, enrolments, providers, courses, offerings, campuses or audit
  entries, so the platform operator cannot casually browse school data.
- Bus numbers for a cluster are gathered school by school (each in its own database context) and only the counts are kept.
- Cluster coordinators have no school; every student/enrolment page returns 403 for them.
  The bus page is built from COUNTS (core/bus.py), never student rows, and only for schools that opted in.

## Sign-in with Google and Microsoft
STATUS: the code is finished and tested against simulated sign-ins (33 SSO tests). It has NOT yet been registered with
Google or Microsoft, so no real sign-in has happened yet. Until you add the keys below, the login page shows only the
development password form.

Rules: invite-only (nobody can create an account by signing in). The first sign-in links a Google/Microsoft identity to
an existing user, via a one-time invitation link (either provider) or, Google only, an exact verified-email match to an
ordinary (non-admin) user. Microsoft is never matched on email, because Microsoft email addresses aren't verified.
After linking, sign-in uses the provider's stable account id. Password sign-in is development-only
(off unless DEBUG or VET_ALLOW_PASSWORD_LOGIN=1). The admin site still uses a password: put it behind 2FA/IP limits.

To invite someone: `python manage.py invite_user --email jo@school.edu.au --role editor --school "School name"`
(roles: editor, viewer, cluster; use --cluster for a cluster coordinator). Send them the link it prints.

Register the app (once per environment; use your real domain in the redirect URIs):
1. Google: console.cloud.google.com > new project > APIs & Services > OAuth consent screen (External, app name, support
   email) > Credentials > Create OAuth client ID > Web application. Authorised redirect URI:
   `https://YOUR-DOMAIN/accounts/google/login/callback/` (add `http://localhost:8000/accounts/google/login/callback/` for dev).
   Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.
2. Microsoft: entra.microsoft.com > App registrations > New registration > supported account types "Accounts in any
   organizational directory (Multitenant)" > Redirect URI (Web) `https://YOUR-DOMAIN/accounts/microsoft/login/callback/`.
   Certificates & secrets > New client secret. Set MICROSOFT_CLIENT_ID (Application/client ID), MICROSOFT_CLIENT_SECRET
   (the secret VALUE) and leave MICROSOFT_TENANT as `organizations` (work/school accounts only).
   Expect some school IT teams to require an administrator to approve the app before staff can use it.
3. Test with a real Google account and a real Microsoft school account before inviting any school.

## Importing a desktop-app workbook
Editors use **Import** in the top bar: upload the desktop app's .xlsx, read the preview (new / updated / unchanged counts,
before-and-after for changed fields, row-numbered problems), then confirm. Rules: adds and updates only, never deletes;
records are matched by real-world identity (provider name, course code, student number, offering = course+provider+
campus+day+session, enrolment = student+offering+year of study); a blank cell never overwrites an existing value;
any invalid row blocks the whole import; archived enrolments are skipped; units, results, notes and attendance aren't in
the web version yet and are reported as skipped. The most recent import can be undone (blocked if later records depend
on it; fields edited since are left alone). Files: no macros, 5 MB, zip-bomb check, never evaluates formulas.
Waiting previews hold student details, so they expire after 60 minutes and are emptied once applied or cancelled.
Try it with invented data: `python manage.py make_demo_workbook --out demo.xlsx`, then upload it as an Editor.
Code: core/importer.py (engine), core/views.py (import_* views), core/test_import.py.

## Two-step sign-in (authenticator app)
After Google/Microsoft sign-in, VET Coordinators and platform admins must also type a 6-digit code from an authenticator
app (Google/Microsoft Authenticator, Authy ...). First sign-in shows a QR code to scan, then ten one-time recovery codes
(shown once). A coordinator can tick "Require it for all staff at my school" under **Security** (reason required, logged);
anyone else may switch it on for themselves. Until the code is passed a person can reach only the 2-step pages and
Sign out; every new sign-in asks again. A code works once, five wrong tries lock the check for five minutes, secrets are
encrypted in the database (set `VET_2FA_KEY` to use your own key, otherwise it is derived from `DJANGO_SECRET_KEY`;
changing either makes existing authenticator setups unreadable, so people would need a reset), recovery codes are stored
only as keyed hashes. Lost phone and no recovery codes: a VET Coordinator resets a colleague under Staff & access > Change access > Two-step
sign-in (reason required, logged; not for themselves or another coordinator). For a coordinator or platform admin:
`python manage.py reset_2fa --email person@school.vic.edu.au`. Either way they set it up again at next sign-in. It is ON by default whenever `DJANGO_DEBUG=0` (switch with `VET_REQUIRE_2FA=0/1`; `check
--deploy` warns if it is off). Code: core/twofactor.py, tests core/test_twofactor.py.

## Clearing the demo data before real use
`python manage.py clear_demo_data` shows what would be removed (the three Demo Colleges, their seeded logins, bus.volunteer
and the Demo Cluster) and deletes nothing. Add `--yes` to delete, and `--create-school "Your School Name"` to leave one
empty school ready for the first VET Coordinator (`invite_user`) and the workbook import. It only ever touches the seeded
demo data: it stops, with nothing deleted, if a demo college has a login seed_demo did not create, or the Demo Cluster
holds another school. Under Docker: `docker compose exec web python manage.py clear_demo_data` (needs a second terminal
while `docker compose up` is running). If the person building the app signed up under a demo college, add `--move-login their@email` (with `--create-school`) to keep that one login and move it into the new school; any other real login still stops the command. Code: core/management/commands/clear_demo_data.py, tests in core/test_clear_demo.py.

## Administrator access log
Everything a platform administrator does is written to a separate, append-only log (Django admin > Admin access log, read-only):
administrator sign-ins, every request to the admin site (path only, never the query string, which can hold a student's name),
and every audited server command (`offboard_school`, `clear_demo_data`, `reset_2fa`, `invite_user` ...) with the reason given.
It is separate from each school's change log, which schools can see. Updates, deletes and truncates are refused by database
triggers (migration 0031). Limits: it records what goes through the application, not someone connecting straight to the
database; for that, turn on database audit logging (pgaudit) and host login logging at the hosting provider. A database
owner could still drop the trigger, so ship the log off the server for real use. Code: core/adminlog.py, core/management/audited.py.

## Taking a school off the platform
`python manage.py offboard_school --school "Name" --reason "Contract ended" --export /safe/place/name.zip` writes a zip of
every table as CSV (file mode 0600, a sha256 manifest, read back and checked) and only then deletes the school and
everything linked to it. Without `--confirm-name "Name" --yes` it is a dry run that lists counts and deletes nothing.
`--no-export` skips the zip (needs the reason to say why). The run is recorded in the administrator access log. Backups
taken earlier keep the school's data until they expire, so tell the school how long that is. Code: core/offboarding.py.

## Cross-school guard
Postgres foreign-key checks bypass row-level security, so a row in one school could be made to point at another school's
student by id. Migration 0032 adds a trigger on each of the 23 school-to-school links that refuses the write when the two
rows belong to different schools. `core/test_cross_school_guard.py` checks every link is covered by comparing against
`pg_trigger`, so a new link without a trigger fails the tests. If you add a model with a foreign key to another
school-owned model, add it to LINKS in a new migration.

## Automatic tests (CI) and staging
`.github/workflows/tests.yml` runs on every push and pull request once the repository is on GitHub: a real PostgreSQL 16
with the same limited database role as production (not a superuser, cannot bypass row-level security), `manage.py check`,
`makemigrations --check`, `check --deploy --fail-level WARNING` with production settings, then the whole test suite on
Python 3.12 and 3.13, plus a known-vulnerability scan of the libraries. `.github/dependabot.yml` opens weekly pull requests
for library and Action updates. To make it a gate, in GitHub: Settings > Branches > require the `test` checks before merging.

Staging runs the app the way production will (gunicorn, `DJANGO_DEBUG=0`, HTTPS through a Caddy proxy, two-step sign-in on)
with demo data only:

    cp .env.staging.example .env.staging        # fill in three made-up values; never commit this file
    docker compose -p vetstaging -f docker-compose.staging.yml --env-file .env.staging up --build
    docker compose -p vetstaging -f docker-compose.staging.yml exec web python manage.py seed_demo
    # then open https://localhost:8443 (accept the browser's certificate warning)
    docker compose -p vetstaging -f docker-compose.staging.yml down -v      # delete it all

It has its own project name, containers and database volume, so the development stack is untouched.

### A realistic demo school (real courses, invented students)
`seed_realistic_demo` makes ONE school, "Demo College Geelong", with real public course information and invented students:
The Gordon (RTO 3044) as provider with its East Geelong and Geelong City campuses, six real qualifications (22614VIC, 22682VIC,
SIT20421, SHB20216, SHB30121, HLT33021) with their real units of competency and nominal hours, 165 invented students (first
and second year, some withdrawn, VASS ticks, scored and unscored paperwork) and realistic unit results. Student emails end in
`.example` and USIs start with `DEMO`, so none can be real. Where every unit code and hour comes from, and the two units that
could not be independently confirmed, is written at the top of `core/demo_realistic_data.py`.

    docker compose -p vetstaging -f docker-compose.staging.yml exec web python manage.py seed_realistic_demo --password 'a-long-private-password'

It refuses to run twice for the same school name and refuses a short password. Never load real student data into a demo school.

### Practice copy on AWS (Lightsail, Sydney)
`docker-compose.aws.yml` runs the staging stack on the AWS practice server, reachable at the server's own address over HTTPS
with a certificate Caddy makes for itself (one browser warning). **Demo data only.** The server's firewall must allow port 443
from the coordinator's own internet address only. On the server:

    cd ~/vet-web
    printf 'POSTGRES_ADMIN_PASSWORD=%s\nVET_DB_PASSWORD=%s\nSTAGING_SECRET_KEY=%s\nSERVER_ADDRESS=%s\n' "$(openssl rand -hex 16)" "$(openssl rand -hex 16)" "$(openssl rand -hex 32)" "<the server's address>" > .env.aws && chmod 600 .env.aws
    docker compose -p vetaws -f docker-compose.aws.yml --env-file .env.aws up -d --build
    docker compose -p vetaws -f docker-compose.aws.yml exec web python manage.py seed_realistic_demo --password '<a long private password>'

The secrets are generated on the server and never shown. `.env.aws` is ignored by git and Docker.

Pilot logins (username + random password, demo school only) for a few colleagues to try the practice site:

    docker compose -p vetaws -f docker-compose.aws.yml --env-file .env.aws exec web python manage.py add_demo_logins

It prints five logins once (two VET Coordinators, an assistant principal, a head of senior school and a VASS administrator; change
them with `--roles`). It refuses any school without "Demo" in its name. Each person sets up two-step sign-in on first use.

## Getting a new school started
A new school's VET Coordinator sees a "Getting started" panel at the top of the dashboard: turn on two-step sign-in,
bring in the students (workbook import), invite a colleague. Each step ticks itself from what is really in the school's
records (never from a stored flag), only that school's records count, and only coordinators see it. The coordinator can hide
it (the one stored value is the school setting `setup_dismissed`). A plain-language **Guide** page (link at the bottom of the
left menu) explains roles, the change log, two-step sign-in and leaving, for every signed-in person. Code: core/onboarding.py,
templates home.html and guide.html, tests core/test_onboarding.py.

## Subscriptions (invoiced)
Schools are invoiced; nothing is charged from the app. Each school has a plan (trial, paid, complimentary), a last-covered
date and a note (e.g. an invoice number), set by the platform administrator in the admin site (Schools) or with
`python manage.py set_plan --school "Name" --plan paid --ends 2027-12-31 --note "Invoice 0001" --reason "Paid"` (a reason is
required; with no options it only shows the current state; `--no-end` removes the end date; every run is in the administrator
access log). What the date means (core/plan.py, Melbourne time): no end date = never restricted; the last 14 days = the
coordinator sees a renewal reminder; up to 30 days after the end = grace, everything works and the reminder gets stronger;
after that the school is read-only: signing in, viewing, printing and downloading still work, any change (every POST except
sign-out, two-step and invite pages) is refused with an explanation, and nothing is deleted. Renewing (setting a later end
date) reopens it immediately. A new school has no end date until you set one, so set one when you onboard a trial.
Tests: core/test_plan.py.

## Production environment variables
`DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY` (50+ random characters; the app refuses the default), `DJANGO_ALLOWED_HOSTS`,
`DJANGO_CSRF_TRUSTED_ORIGINS` (https://your.domain), `DB_*` (the app refuses the default password), `VET_BEHIND_PROXY=1`
only when behind a proxy that sets X-Forwarded-Proto, `VET_HSTS_SECONDS` (default one year; use 0 until you are sure about
HTTPS), `VET_REQUIRE_2FA` (default on), `VET_2FA_KEY`. The app never sends email.

## Known limits of the current lock
- The database role must stay NOSUPERUSER NOBYPASSRLS (docker/db-init.sh does this); a superuser role would skip row-level security.

## Not done yet (do before real data)
- Real Google/Microsoft registration (see above).
- Australian-region hosting, encrypted backups with a tested restore, error monitoring.
- Privacy impact assessment, data processing agreement, independent security review.
- Run `DJANGO_DEBUG=0 python manage.py check --deploy` and clear everything it lists.
Never load real student data into dev or demo databases.

## Staff & access

Each person has a **role**, and optionally per-person tweaks (features switched on beyond the role, or off). The
definitions live in `core/permissions.py`; a new area of the app adds its feature there.

| Role | What they get |
|---|---|
| VET Coordinator | Everything, including inviting staff and choosing what each person can do |
| Assistant principal | Read-only access to everything except student notes |
| Head of senior school | Can look at everything including all student notes, but doesn't need to be involved. Read-only |
| Timetable | Students, enrolments, and when and where classes happen. Read-only |
| Fees | Student records and who does what and where, but not when. Read-only |
| Operations manager | Bus breakdowns and course breakdown (how many students per course). Numbers only |
| VASS administrator | Students and enrolments, and a printable VASS sheet to mark by hand. Can't change anything |

What people can *see* is split into students, enrolments (what and where), the course breakdown (numbers only),
days and sessions (when), bus breakdowns, notes and the change log; what they can *change* is split into records, notes, the VASS check-off,
imports and settings. A feature that needs another brings it along (changing records means seeing them).

The school's **VET Coordinator** manages their own staff on the **Staff & access** page: invite by email (the app
shows a one-time link to send; it never emails), change role or features, deactivate. Every change needs a reason
and appears in the change log. Nobody can change their own access, staff management can't be ticked on for
anyone who isn't a VET Coordinator, and staff of other schools can never be seen or changed. A coordinator can
appoint another coordinator (for example to cover leave).

### Changing what a role includes

On **Staff & access → Roles**, the VET Coordinator can change what each role includes *for their school only*
(for example, let Fees also see bus breakdowns). The change applies to everyone in that role, including people
invited later; per-person tweaks still sit on top of it. It needs a reason, is logged with what was added or
removed, and **Back to standard** restores the built-in bundle. The VET Coordinator role itself can't be changed.
Stored as one `RoleSetting` row per school and role (row-level security applies); saving a bundle equal to the
standard one deletes the row.

### Releasing a new feature

New features never appear on their own. When a release adds one, every school's coordinator sees "New features
ready to switch on" on the People tab, chooses which roles get it (the coordinator always does) and gives a reason.
Until then it is hidden from everyone at that school, and a per-person tweak can't grant it. To ship a feature:

1. add it to `CAPABILITY_GROUPS` and `ROLE_PRESETS` in `core/permissions.py` (the presets are what the screen
   pre-ticks as the recommendation);
2. add it to `GATED` with a `name` and `blurb`. Do this for every new feature, because schools that have customised
   a role would otherwise not gain it and others would gain it silently;
3. write the access tests, and add the RLS migration if it needs a new table.

Switching on is stored in `School.enabled_features` and written to the change log as a "feature release".

### The VASS double check

Nobody except the VET Coordinator edits or ticks anything. The VASS administrator enters data in VASS itself, so
in this app they only **print a VASS sheet** (sidebar: *VASS sheet (print)*): every active enrolment not yet
entered, grouped by course and provider, with a box to mark by hand, a "Problem?" column and signature lines. They
hand it back and the VET Coordinator opens **Check off VASS**, ticks the same enrolments and presses one button.
That changes only the "entered in VASS" tick and writes one change-log entry per enrolment ("Entered in VASS
(checked against printed sheet)"). Printing a sheet is logged too, so a paper copy can be tied to a date.
Features: anyone who can see enrolments gets the sheet; `confirm_vass` (the tick) is the VET Coordinator's, and a
coordinator may still grant it to someone. The per-row tick button on the Enrolments list needs the same feature.

### Unit results

A **release** the coordinator switches on (Staff & access → People → "New features ready to switch on"); until then it
is hidden from everyone at that school and the importer skips the unit and result sheets. It covers two features:
`view_results` (Assistant principal, Head of senior school and VASS administrator by default, read-only) and
`edit_results` (VET Coordinator only).

* **Units of competency** belong to a course offering (code, name, core or elective, order, hours). They sit under
  *Providers & Courses → Units of competency*, with an **Add multiple units** table (blank rows ignored; a half-filled
  row or repeated code stops the save and names the row). A unit with results entered can't be deleted, and neither can
  an enrolment that has results (set it to Withdrawn instead).
* **Enrol a student and choose their units**: core units pre-ticked, electives a choice, units they already have shown
  as "Already". A unit result row existing means the student is doing that unit; a blank result means not resulted yet.
* **Enter results** by unit (down the class) or by student. Codes are C, N, W or blank (typing S counts as C). No reason
  is needed (the school chose that) but every save is one change-log entry with each before and after. Changing a
  result that was already ticked as entered in VASS puts it back on the VASS sheet.
* **VASS results double check**, like the enrolment one: the VASS administrator prints *VASS results sheet* (every
  entered result not yet ticked, with the VASS code: C is written S) and marks it by hand; the VET Coordinator then uses
  *Check off results* (tick all in a group, untick any with a problem). Ticking and printing are logged.
* **Importer**: reads `UnitsOfCompetency` and `UnitResults` from the desktop workbook (results on archived enrolments are
  skipped, S is read as C, a blank never overwrites). After an import every result shows as "not yet in VASS", so tick
  the ones already entered once using the check-off page.

### VASS tracking and the funding report

**No USIs.** This system deliberately holds no Unique Student Identifiers (removed on 12 December 2026, migration `0040_remove_student_usi`). There is no field, page or report for them, and if a school's student list has a USI column it is dropped as the file is read, before anything is stored. A backup made before that date may still contain the column; restoring one ignores it.

Two more releases (each off until the coordinator switches it on): **VASS tracking** (`view_vass`, with `edit_vass`
for the coordinator) and the **Funding report** (`view_funding`). They need Unit results to be useful: both depend on
it, so a school without it sees only the parts that don't use units. Assistant principal and Head of senior school get
both for reading, the VASS administrator gets VASS tracking for reading, nobody else does by default.

* **Changed since it was entered.** Every enrolment now records the date it was ticked as entered in VASS
  (`vass_entered_date`). Once entered, anything that changes what VASS should hold puts it straight back on the VASS
  sheet and the check-off with the reason: withdrawn (the sheet then says "withdraw in VASS"), reinstated, moved to
  another offering, year of study changed, a unit added or removed. Reasons pile up until it is ticked again. An
  enrolment that was never entered collects no reasons. Older ticks with no date count as entered. This lives in
  `Enrolment.save()` and in signals on unit rows (`core/models.py`), so every way of changing data is covered.
  Importing a workbook does not flag units as added or removed (`units_not_tracked`). An untick with no reason (undo)
  goes back to "not yet" and drops the date. Enrolments also have **Scored / Unscored** now (importer column `scored`).
* **VASS status** (`/vass/status/`): each active enrolment with its units (how many it has of those set up), whether
  its core units are all linked ("Ready", "Missing 2 of 3 core units", "No units set up") and whether it is in VASS;
  filters for not entered and not ready; print; Excel download (logged).
* **VASS deadlines** (`/vass/deadlines/`): dates the coordinator enters each year (VCAA's change, so none is built in),
  optionally for Scored or Unscored only and one VE classification. For each: results required (every core unit plus each
  elective the student is doing), results entered, who is missing, overdue or days to go. Edits and deletes need a reason.
* **Funding report** (`/funding/`): by class, each student's units, hours enrolled and hours completed (units with a C),
  whether it is in VASS, and a blank Match column in the Excel download for checking against the provider's and VASS's
  records. Classes with no results for 56 days (or ever) are flagged, and units with no nominal hours are listed, because
  hours drive the report. Hours only: nothing turns hours into credits or dollars.
* Not carried over from the desktop app: "publish today's reports" to a folder (people with the right role now open the
  live pages and download Excel instead).

If a school's only VET Coordinator leaves, platform support appoints a replacement:

    python manage.py invite_user --email new.person@school.vic.edu.au --role editor --school "School name"
    python manage.py set_user_active --email old.person@school.vic.edu.au --off --reason "Left the school"

The second step is recorded in that school's change log as made by platform support.

### Withdrawals, no-course students, year rollover and the archive

One more release (`view_lifecycle`, with `manage_rollover` for the coordinator). Off until switched on; assistant
principal and Head of senior school get read-only access by default. It replaces the desktop app's withdraw dialog,
year-end clean-up and archive.

* **Withdraw** (button on the student page and the enrolments list): needs a date and a reason. It marks the enrolment
  Withdrawn, adds a student note ("Mine", with who was contacted) and, if it had been entered in VASS, puts it back on the
  VASS sheet as "withdraw in VASS". The ordinary edit form refuses to set Withdrawn without a date and reason.
* **Withdrawals** (`/withdrawals/`): every withdrawal, optionally between two dates, with whether VASS needs telling
  ("Was never in VASS", "Withdraw in VASS", "Withdrawn in VASS on ..."); Excel download (logged). Includes students
  since archived.
* **Students with no course** (`/students/no-course/`): never enrolled, or only withdrawn. The coordinator can archive
  each, with a reason from a fixed list.
* **Archive** (`/archive/`): archived students and enrolments with the reason and date, and a Restore button. Archived
  rows are hidden from every list, count, search and report, but nothing is deleted, so history is kept. An archived
  student's number can't be reused, importing a workbook can't bring archived enrolments back, and a row for an archived
  student is refused with a message to restore them first.
* **Roll into next year** (`/rollover/`, coordinator only): one row per live enrolment with a default (Year 12 and
  second-years finish, withdrawn students leave, everyone else continues into the next year of study) that can be
  changed to another class and year, "leave" with a reason, or "keep". Review first (nothing is saved), then confirm
  with a reason. Old enrolments are archived, new ones created with no units or results and not yet in VASS, students
  whose enrolments have all ended are archived, and the change log gets one "year rollover" entry listing everything.
* **Rules that protect history:** only one live enrolment per student, class and year (archived ones don't count);
  classes, courses, providers and campuses with any enrolment, archived included, can't be deleted.

### Fees checklist

Another gated release (`view_fees`, with `tick_fees`): the invoice department's list. One row per active enrolment with
Student ID, Student, Year level, Provider and Course (never when classes run, so the Fees role needs no schedule access),
sorted provider, course, student so it lines up with an invoice. Filter by provider or "not yet organised", print it, or
download it as Excel (same columns plus "Fees Organised" with a tick; the download is logged).

* **Ticking** happens in the app: the Fees role (and the VET Coordinator) tick students whose fees are organised and press
  Save. This is the one thing the Fees role may change. Each save is logged with who ticked or unticked whom; only rows
  that were on the page are touched. Assistant principals and the Head of senior school can look but not tick.
* A tick belongs to one enrolment, so a student who carries on into next year starts unticked (a new invoice). The desktop
  app's daily file that preserved ticks is replaced by this: the ticks live in the database.
* If the school ever charges for buses, the Fees role would need to see the bus run; that is a deliberate extra switch,
  not built in.

### Timetable, bus runs, class lists and the enrolment schedule

One more gated release (`view_timetable`, with `view_roster`), plus a **Print reports** page that lists every report a
person may open.

* **Weekly timetable** (`/timetable/`, `view_timetable`): every class with a day set, Monday to Friday then school-timetable
  and online classes, AM before PM, with its active student count and whether it needs a bus (a non-local provider on a
  weekday). Counts only (no names). Excel download.
* **Bus runs by timeslot** (`/timetable/bus-runs/`): for each day and session, the number of *different* students
  travelling (someone in two classes at the same time counts once and the slot says how many were double-booked), by
  destination and class. External classes with active students but no weekday are listed as "not counted" so the totals are
  never quietly short. Names show for everyone who has bus runs (so the Operations manager sees who is travelling), but
  never contact details. People with the email feature get an "Email these students" link on each slot and class.
* **Class lists** (`/roster/classes/`, `view_roster`): active students in each class, one class or all, to print; Excel
  download of all of them.
* **Enrolment schedule** (`/roster/schedule/`): where each active student should be, and when. Also needs `view_schedule`;
  someone who can see class lists but not "when" gets no day or session anywhere.
* Timetable, Assistant principal and Head of senior school get both; the Operations manager gets the timetable and bus runs
  only; Fees gets neither. All downloads are logged. Withdrawn and archived students are never counted or listed.

### Email students and parents

Another gated release (`send_email`, coordinator only unless the school gives it to other roles when releasing it). Modelled
on the desktop app's email screen (`core/emailing.py`, page `/email/`):

* **Choose who:** individual students (with a find-as-you-type list), a class, a provider, a course, a year level, a day of
  study, a bus timeslot, or all active students; optionally 1st or 2nd year only; students, parents or both. Groups use
  active enrolments only. The page shows how many students and addresses, lists who has no address, and can show the names.
  The bus-run pages link straight into this with the class or timeslot already chosen.
* **Write and hand over:** subject, message and (optionally) your Gmail address if you are signed in to several Google
  accounts. "Prepare the email" gives an Open in Gmail button and an Open in mail program button, everyone in bcc, and a
  box of addresses to copy. A group too big for one link is split into several drafts under the link-length limits.
* **Never sent from here.** The app stores no mail password and sends nothing; you press Send in your own mail.
* **Always worked out on the server:** the addresses come from the school's own students in the database, never from the
  browser, so a tampered page can't email anyone else. Subject and message are encoded, not injected into the link.
* **Record:** optional note on each student ("Emailed student and parents: subject", source "Mine", contacted flags), and one
  change-log entry per prepared email that says the group, subject and counts but never the addresses.

### Results from provider PDFs and provider code mappings

Another gated release (`import_results`, coordinator only unless the school gives it to other roles; needs Unit results on).
Modelled on the desktop app's PDF import (`core/pdf_parsers.py`, `core/pdf_results.py`, `core/pdfimport.py`; pages
`/results/pdf/` and `/results/mappings/`):

* **Three layouts:** iVET "Student Progress", The Gordon "VETDSS Term Progress Report" and Integrity "Assessment Progress
  Report". You choose the provider and the kind of report; a PDF that is not that layout is refused with a plain reason
  rather than guessed at. Several PDFs can be uploaded at once and a bad one never stops the good ones.
* **Preview first, nothing saved:** counts of units to add, results to change (old to new), unchanged, left alone, and rows
  needing attention, with the specific reason for each (course not set up, unit not in the class's list, student not on the
  list or not enrolled, two students with that name, conflicting duplicates). Rows are matched again at the moment you
  confirm, so a mapping or unit fixed in between is picked up.
* **Code mappings (config, not code):** what each provider's words mean (C, N, W or blank) is kept per school and provider.
  Words with no meaning yet are listed in the preview with a box to say what they mean (or skip); they are remembered next
  time. The mappings page lists, adds, changes and deletes them; changing or deleting needs a reason and is logged, and a
  change affects the next import only.
* **Safety rules:** a blank meaning never wipes a result already recorded; a unit the student isn't recorded as doing is
  added (and flags an entered enrolment for VASS "Unit added"); a changed result un-ticks "entered in VASS" as for any edit;
  results written by an import are marked "PDF import". Only one preview waits at a time; cancelling or replacing it empties
  the rows (which hold student names). The PDF files themselves are read in memory and never stored (size, page and
  type limits apply).
* **Not ported:** the desktop app's optional AI-assisted reading, because it would send student data to an outside service.
* New dependency: `pdfplumber` (rebuild the Docker image).

### Sidebar

The left menu is grouped under six collapsible headings (Records, Classes & attendance, Results, VASS & funding, Year, email &
reports, Admin) plus the Dashboard. The heading for the page you are on is open and the rest are closed; a heading with
nothing in it for you is not shown. Which link sits under which heading is in `core/context.py` (`NAV_GROUP`) and
`core/templates/core/base.html`.

### Attendance roll

Another gated release (`view_attendance` to look, `take_attendance` to take and correct; coordinator only for taking unless the
school gives it to others). Modelled on the desktop app's class roll (`core/attendance.py`; pages under `/attendance/`):

* **Class roll:** pick a class (listed per year of study, Monday to Friday, AM before PM) and a date. Everyone starts as
  Present; change only the exceptions (Absent, Late, Left early, with an optional note) and save once. Opening the same class
  and date again edits that roll in place (one record per student per date). Dates in the future are refused. Only active
  students in that class and year can be rolled, however the form is edited.
* **Percentage:** Present, Late and Left early count as attended, only Absent counts against. A student with no roll taken has
  no percentage (shown as "no rolls yet" or a dash), never 0%, because the at-risk report relies on that.
* **Where it shows:** each class's page lists the rolls taken (with a reason-required Remove), each student's page has an
  attendance panel with recent absences, and the Attendance report lists every student lowest first with Print, an "under %"
  filter and an Excel download (logged). It also appears on the Print reports page.
* **Log and safety:** each saved roll writes one change-log entry (class, date, counts and who changed); saving a roll with no
  differences writes nothing. An archived enrolment's attendance is archived with it, and an enrolment with attendance cannot be
  deleted (withdraw it instead). The table has the same school-separation lock as the rest.

### Flags

Another gated release (`raise_flags`, with `manage_flags` for the VET Coordinator; roles chosen at release). Modelled on the
desktop app's flags (`core/flags.py`; page `/flags/`):

* **Raising:** anyone with the feature who can see a record can flag it with a short note (up to 500 characters): a student
  (button on their page), or an enrolment, provider, course, campus, offering or unit (a Flag link on each row of those lists,
  shown to people who can't edit them). You cannot flag a record you couldn't see, and a flag never changes the record. A flag
  never shows when a class runs, and you can't flag the same record twice while the first is unanswered (or have more than
  50 unanswered).
* **Answering:** the coordinator sees every open flag on the Flags page and on the dashboard (a banner, plus a count beside the
  menu item), with a link to the record, and answers each with Changed or Not changed and an optional reason. Answering is
  once only.
* **Seeing the answer:** the person who raised it sees the outcome on their Flags page and dashboard, and "Got it" clears it
  from their list for good. People only ever see their own flags (the coordinator sees all). Raising and answering are in the
  change log, and a flag survives the record being deleted (its link just disappears).

### At-risk students

Another gated release (`view_at_risk`, with `edit_at_risk` for changing the levels; read-only for the Assistant principal and
Head of senior school by default). Modelled on the desktop app's report (`core/at_risk.py`, `core/school_settings.py`; page
`/at-risk/`):

* **Three rules**, one row per student per class listing every reason: attendance under 70%; attendance under 80% with an
  academic or behavioural concern note from the last 10 weeks; no results at all while classmates in the same class have some.
  Attendance is only judged after 3 rolls, and "no roll taken" is never read as 0%. Withdrawn and archived students are left out.
* **The school's own levels** are kept on the school (a validated settings record that falls back to the standard levels for
  anything missing or wrong). The coordinator changes them on "Change the levels", with a reason; each change is logged as
  old to new, and "Put back the standard levels" is one button.
* **Notes stay private:** the concern-note reason and the concern column are only worked out for people who can see student
  notes. Everyone else sees the attendance and results reasons only, so the report can't be used to find out that a note exists.
* A "Students at risk" card on the dashboard counts students (not rows), and the report has Print and a logged Excel download.

### Scored VET paperwork

Another gated release (`view_scored`, read-only; the coordinator updates the dates by editing the enrolment). Modelled on the
desktop app's Scored VET check (`core/scored.py`; page `/scored-vet/`):

* **Who is listed:** every active enrolment in a course marked as having a scored sequence, plus anyone marked Scored in any
  course. **What is still needed:** scored not decided -> "Decide scored or unscored"; unscored with no signed consent form ->
  "Consent form needed"; scored with no verified assessment plan -> "Assessment plan to verify"; scored in a course that isn't
  marked as scored -> "Course not marked as scored"; otherwise Complete.
* **Dates:** enrolments gained "Consent form signed on" and "Assessment plan verified on" (on the enrolment form, with the
  usual reason, and read from those columns when importing a desktop workbook). The scanned forms themselves are not stored here.
* The page shows outstanding items by default (or everyone), grouped by provider and class, with Print and a logged Excel
  download, and appears on the Print reports page.

### Fill in student emails

Another gated release (`fill_emails`, coordinator only unless given to other roles). Modelled on the desktop app's Phase 47
(`core/email_pattern.py`; page `/students/emails/`):

* **The pattern** is a setting kept on the school: placeholders `{surname}`, `{first}`, `{initial}`, `{yy}`, `{yyyy}` and `{id}`
  (for example `{surname}{initial}{yy}@school.vic.edu.au` gives smithsonm28@school.vic.edu.au for a student finishing in 2028),
  an optional "cut surnames to N letters", and the school year (year levels roll over from November). With no saved pattern
  one is worked out from the most common domain among addresses already on file.
* **Check before use:** the page shows how well the pattern reproduces the addresses already on file (matches out of compared,
  and where it differs), so you can adjust it before filling anything.
* **Suggestions** are listed for students with no student email only, flagged where a pattern is known to slip (hyphenated or
  two-part surnames, two students given the same address, an address already used, no year level). Flagged rows start unticked;
  each address can be edited by hand.
* **Safety:** an address already on file is never replaced (checked in the page and again in the database update), a duplicate
  or malformed address is refused, only students of this school can be reached, a reason is required, and one change-log entry
  lists every address filled. "Remember this pattern" is logged old to new.

### Dashboard: classes with no recent results

A card on the dashboard (for people with the Funding report) counts classes with active students whose provider has sent no
result for 8 weeks, or ever, and links to the funding report, which lists them.

## Starter lists, RTOs and quick unit entry (stage 12)
A new school shouldn't have to type its courses or units.

* **Starter lists** (`LibraryCourse`, `LibraryRto`, `LibraryProvider`) are shared, hold only course codes/names and RTO names/codes, and carry no
  school or student details (no `school` column, by design). They are built from the 2027 VDSS list in `core/library_data.py`,
  loaded by migration 0034 and refreshed with `python manage.py load_library` (adds and updates, never removes, never touches
  a school's own copies). Codes that looked doubtful were left out on purpose; the note at the top of that file lists them.
* **Add courses from the list** (Courses page) and **Add RTOs from the list** (RTOs page): the school ticks what it uses and
  gets its OWN copy (`Course` / `Rto`) that it can rename or delete. Ticking never changes something it already has.
* **RTO vs provider.** The RTO is whose qualification it is (e.g. Collarts); the provider is where the class is delivered
  (e.g. Bellarine). `CourseOffering.rto` is optional and sits on the offering, so one provider can deliver under several
  RTOs. `Rto` is school-owned: row-level security plus a same-school guard (migration 0035). The desktop-workbook import
  doesn't carry RTOs yet and leaves an offering's RTO alone.
* **Paste a list of units** (Units page): paste `CODE name` lines (or tab-separated code, name, Core/Elective, hours), check the
  preview, save. Any line that can't be read stops the whole save and names the line. **Copy units from another offering**
  copies codes, names, types and hours (not results or enrolments) and skips units the target already has.
  Both need Unit results switched on and edit-records.
* Code: core/library.py, core/library_data.py, core/management/commands/load_library.py; tests core/test_library.py.
* **Providers** (delivery places such as Bellarine Secondary College) have their own starter list, `LibraryProvider` (migration
  0036), and an "Add providers from the list" button on the Providers page. "City" and "East Campus" are Gordon campuses,
  not providers, so they aren't listed.

## Uploading a student list from any school system (stage 12c)

The upload page shows a small example of a finished list (made-up people), and the downloadable template has an "Example" sheet beside the empty "Students" sheet. The example is never uploaded.
**Students page, Upload a student list** (also on the dashboard and the Getting started checklist). Any Excel (.xlsx) or CSV
export works, so there is no reader per school system (Compass, Sentral, Synergetic, TASS, Xuno, Daymap, CASES21, a VASS download ...).

1. The file is read (heading row found even under a title row; CSV in UTF-8 or Windows encoding, comma, semicolon or tab).
2. The columns are **guessed from their headings** (student number, surname, first name, year level, parent/guardian email,
   student email). The school confirms or fixes each with a dropdown. The choice is remembered (it is kept on the school's
   last upload) and used next time.
3. Rows are cleaned with the same rules as the workbook import, then handed to the **same preview, confirm, history and undo**:
   nothing is saved until confirmed, any bad row blocks the whole upload and names its row, it only adds and updates, a blank
   never overwrites, students are matched by student number. "Year 11", "Yr 11" and "11" all read as 11.
4. Whole-school exports include years 7 to 9: those rows are **skipped and counted** (not errors). Only years 10 to 12 are imported.

A header-only template can be downloaded from the upload page. Code: core/studentimport.py; tests core/test_studentimport.py.
Needs the `import_data` feature (the coordinator and editors). The desktop-workbook import is still there for its own workbooks.


## Class lists summary (stage 12f)

The top of Reports > Class lists shows how many students are at each provider (providers at the school itself first, marked "at our school") and how many are in each class under it, plus the school total. A student in two classes at the same provider is counted once on the provider line. The summary always shows every class; the class picker only narrows the lists below it. Code: `provider_summary` in core/schedules.py.

## Starter providers and "Delete all" (stage 12g)

The starter provider list now includes iVET and The Gordon (The Gordon is also in the RTO list as Gordon Institute of TAFE, so its campuses can hang off a provider). Migration 0037 adds them to the shared list; a school still ticks the ones it wants.

Each list page (students, providers, RTOs, courses, campuses, offerings, units, enrolments) has a **Delete all…** button for the VET Coordinator only (the `manage_users` feature, plus edit rights). It opens a page that lists exactly what would go, including what hangs off those records (all providers also removes their offerings and the enrolments in them), and needs a reason and the word DELETE typed. It covers the whole school's records of that kind, archived ones included, ignores any list filter, never reaches another school (Postgres row-level security as well as the school filter), clears the matching import-undo details, and writes one audit line with who, why and how many. Code: core/bulkdelete.py, tests in core/test_bulkdelete.py.

## Providers, suburbs and bus numbers (stage 12h)

A provider needs a **suburb** (unless it is marked Local, meaning the class is at your own school and nobody travels). A campus, such as The Gordon's City and East Campus, can have its own suburb; if it doesn't, it uses the provider's. The bus numbers build themselves from those: each place is "provider - campus (suburb)", so no cluster destination is needed. Providers without a suburb still appear, flagged "no suburb set", so no students are lost from the count. Places typed with different capital letters or spacing line up in a cluster's view. If a cluster has agreed destination names, a provider or campus can still be matched to one and that name is used instead; the Bus destination box only appears for schools whose cluster has destinations. "Add providers from the list" asks for a suburb (or At our school) for each ticked provider. Code: `place_of` in core/bus.py, `ProviderForm` in core/forms.py.

## Printouts (stage 12i)

Brought over from the desktop app's printing. Every printout now has a header (school name, report title, date, who printed it) and a **Print with sign-off** option that adds the Completed by / Verified by / Signature / Date block; both come from core/templates/core/base.html and the shared core/templates/core/_print_buttons.html (a test fails if any page has a bare Print button without the sign-off option). New: **Results by class** (Reports page; every active student against every unit in a class, core/printouts.py), a **Printable summary** for each student (courses, results and attendance only: never staff notes, contact details or change history), Print on Students with no course and Course breakdown, and a **change log** with a date range, kind-of-record filter, Print and Excel download (the download is itself logged). Not brought over, on purpose: PDF export and preview (the browser's Print does both), "Publish today's reports" (people have their own logins), provider and course lookups, and per-school logo and colours (before the second school).

## Branding (stage 12j)

Each school can make the system look like itself: **Settings > Branding** (VET Coordinator only, the `manage_school` feature) takes a tagline, a logo (PNG or JPEG, up to 400 KB, 16 to 3000 pixels a side) and two colours, with ready-made sets, a live preview, Remove logo and Go back to the standard look. The school's name, logo and tagline replace the product name at the top of the menu, the colours restyle the menu, buttons and links, the browser tab names the school, and every printout's header carries the logo, name and tagline (with a **Print without letterhead** button for pre-printed paper). Colours are checked so text stays readable (the main colour behind the menu's light text, the accent behind white button text; link text is darkened as needed). Logos are judged by their contents, never their name, SVG and other formats are refused (they can carry code), and the picture is served only to signed-in people at the same school with nosniff and a locked-down content policy. A school that sets nothing keeps the standard look. The logo lives in the school's own `core_branding` row (row-level security like every other school table), is logged without the picture itself, and is handed back as base64 text when a school leaves. Code: core/branding.py, tests in core/test_branding.py.

## Backup (stage 13a)

The school's VET Coordinator (only) can press **Back up now** at the bottom of the dashboard, or **Back up my data**
in the Admin menu. They choose a password (12 characters or more, typed twice) and the browser downloads one file,
`<School>-backup-<date>.vetbackup`, to keep in the school's Drive.

* The file holds exactly what `offboard_school` hands back: one CSV per table plus a manifest of row counts and
  SHA-256 checksums, for that school only. Passwords and two-step secrets are never in it.
* It is locked in `core/backup.py`: scrypt turns the password into a key, and the zip is sealed with AES-256-GCM
  (the header is authenticated, so a wrong password or a damaged file is refused). Nothing about the password is
  stored, so a forgotten password means an unreadable backup.
* Every download is written to the change log ("backup data: password-locked backup downloaded (N records)"),
  never with the password. The dashboard shows when the last one was made and turns amber after 7 days.
* The backup also carries the school's own settings and switched-on features (`school_settings.json`).

Tests: `core/test_backup.py`.

## Restore from a backup (stage 13b)

**Back up my data > Restore from a backup** (VET Coordinator only) loads a `.vetbackup` file into the signed-in school,
but only when that school is empty: it never merges or overwrites, so it can't damage live records.

* Every table comes back with its original record numbers (so notes, flags, results and the change log still point at
  the right records), the school's settings and switched-on features, and its change log (entries already there
  aren't doubled). Counters are moved past the restored numbers so new records can't collide.
* Passwords and two-step secrets are never in a backup. Staff in the file are matched by email to existing accounts
  (the person restoring keeps their own working sign-in); anyone else is put back as an account with no sign-in, to be
  invited again from Staff & access. Nobody comes back as an administrator whatever the file says; an email that
  already belongs to another account isn't taken over.
* All or nothing: wrong password, damaged file, an unknown newer table, a link to a missing record or a record number
  another school already holds all leave the school exactly as it was (`core/restore.py`).
* To start over from a backup, an administrator empties the school first:

      docker compose exec web python manage.py reset_school_data --school "Saint Ignatius College" --reason "why"
      docker compose exec web python manage.py reset_school_data --school "Saint Ignatius College" --reason "why" \
          --confirm-name "Saint Ignatius College" --yes

  This removes every record but keeps the school row, its people and their sign-ins, its switched-on features and its
  change log (and adds a "reset" entry). Make and check a backup first; there is no undo.
* Limit: a backup restores into the system it came from, or a rebuilt one with no other school's records using the same
  record numbers. Moving one school's backup into a busy shared system with colliding numbers is refused, not forced.

Tests: `core/test_restore.py` (round trip over all 20 school tables, refusals, staff, the reset command).
