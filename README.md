# AI-Assisted Answer Sheet Evaluation System

A web application that helps teachers evaluate student answers consistently. A teacher
creates an exam with reference answers, enters student answers, and the system scores
each answer by checking it against the reference facts. The teacher can then review and
finalize every mark.

> **Status (December 2026):** the app runs locally with Docker Compose against a hosted
> Supabase project. It is **not deployed anywhere yet**; the deployment plan is in
> [section 14](#14-deployment-plan-not-live-yet). Day-to-day work happens on the
> `pre-production` branch (see [section 5](#5-branches-and-environments)).

This README is for **team development**: how to run the project, how the pieces fit
together, and how to avoid the problems that usually cost time.

---

## 1. Technology stack

| Part             | Technology                                                        |
| ---------------- | ----------------------------------------------------------------- |
| Frontend         | React + Vite                                                      |
| Backend          | Django + Django REST Framework, served by Gunicorn                |
| Database         | PostgreSQL hosted by **Supabase** (there is no local database)    |
| Authentication   | **Supabase Auth** (email + password); Django verifies the tokens  |
| Local environment| Docker + Docker Compose (two services: `frontend`, `backend`)     |
| Version control  | Git + GitHub                                                      |

---

## 2. Architecture

```text
 Browser
   │
   ▼
 React + Vite frontend (localhost:5173)
   │  1. sign up / sign in
   ├───────────────────────────────►  Supabase Auth  (passwords, sessions, tokens)
   │
   │  2. API calls with  Authorization: Bearer <access token>
   ▼
 Django REST API (localhost:8000)
   │  verifies the token, finds the teacher, runs the business logic
   │
   │  3. Django ORM over a TLS connection (Supabase "session pooler")
   ▼
 Supabase PostgreSQL
```

How one request flows through the backend:

```text
config/urls.py            "api/" → evaluation/api/urls.py
evaluation/api/urls.py    picks a view class
evaluation/authentication.py   verifies the Supabase token → who is this teacher?
evaluation/api/views.py   checks permissions, validates input with a serializer
evaluation/api/serializers.py  validates / shapes the JSON
evaluation/models.py      tables as Python classes (the ORM)
evaluation/services/asag/ the grading engine (called by the evaluation views)
```

Important rules:

- The browser never talks to the database. It only talks to Supabase Auth and to Django.
- Django never sees passwords. Supabase Auth owns passwords, sessions and logout.
- Every teacher only sees their own data: queries are filtered by the logged-in teacher.

### The grading engine

`evaluation/services/asag/` scores an answer by splitting the reference answer into
facts, finding the student sentence that best matches each fact, and classifying the
match as supported, missing or contradicted.

- With `sentence-transformers` installed it uses SBERT similarity and an NLI model.
- **Without it, it falls back to a keyword/synonym matcher.** `backend/requirements.txt`
  does **not** currently include `sentence-transformers` or `torch`, so the Docker image
  runs the fallback. The log line `Using fallback embedding matcher` confirms this.
  Treat the fallback as a development stand-in, not as the final grading engine.

---

## 2b. Security defaults

These are enforced in code and covered by tests:

- `DEBUG` is **off** unless `DJANGO_DEBUG=true` is set explicitly, and `DJANGO_SECRET_KEY`
  is **required** (the app refuses to start without it).
- Every API view requires a logged-in user by default. Tokens must have a valid
  signature, the expected issuer (`<SUPABASE_URL>/auth/v1`), the audience
  `authenticated`, and the `exp`, `sub`, `aud` and `iss` claims. `DEBUG` never relaxes this.
- Missing, invalid or expired tokens return `401`.
- Responses are JSON only. Each user is limited to 240 requests per minute, and the
  grading endpoints to 20 per minute (`429` when exceeded).
- Database tables must not be reachable through Supabase's public API; see
  [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md) ("Lock down the database") for the
  one-time SQL to run on every Supabase project.

---

## 3. Project structure

```text
AI-Assisted-Answer-Sheet-Evaluation-System/
├── backend/
│   ├── manage.py
│   ├── requirements.txt
│   ├── config/                   settings.py, urls.py, wsgi.py
│   └── evaluation/               the only Django app
│       ├── models.py             tables (Teacher, Examination, Question, ...)
│       ├── migrations/           history of table changes
│       ├── authentication.py     Supabase token verification
│       ├── api/                  urls.py, views.py, serializers.py
│       ├── services/asag/        grading engine
│       └── tests.py
├── frontend/
│   ├── package.json / package-lock.json
│   └── src/
│       ├── lib/                  api.js (API helper), supabase.js, router.jsx
│       ├── pages/                Login, Dashboard, CreateExam, Students, Results, ...
│       ├── components/           Navbar, PageHeader, NotificationCenter, ...
│       └── layouts/              MainLayout
├── docs/SUPABASE_SETUP.md        Supabase dashboard setup and lock-down
├── backend.Dockerfile
├── frontend.Dockerfile
├── docker-compose.yml
├── .env.example                  template; copy to .env (never commit .env)
└── README.md
```

---

## 4. Prerequisites

- Git
- Docker with the Compose plugin (Docker Desktop, or Docker Engine on Linux)
- A Supabase project (free tier is fine): see [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md)

```bash
git --version
docker --version
docker compose version
```

On Linux, `docker` must work without `sudo`. If you see `permission denied ... docker.sock`:
`sudo usermod -aG docker $USER`, then log out and back in.

---

## 5. Branches and environments

| Branch           | Purpose                                                                   |
| ---------------- | ------------------------------------------------------------------------- |
| `main`           | Last known-good version. Do not merge half-finished work here.            |
| `pre-production` | Integration branch: everything is merged and tested here before `main`.   |
| feature branches | One small change each, created **from `pre-production`**.                 |

Use a **separate Supabase project for each environment** (for example `answer-sheet-preprod`
and, later, a production one). Never point experiments at production data.

---

## 6. First-time setup

1. **Clone and switch to the working branch**

   ```bash
   git clone https://github.com/code-with-me-an/AI-Assisted-Answer-Sheet-Evaluation-System.git
   cd AI-Assisted-Answer-Sheet-Evaluation-System
   git checkout pre-production
   ```

2. **Prepare Supabase** (once per project): follow
   [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md) to enable email sign-in and collect
   the project URL, the publishable key and the database connection string.

3. **Create your `.env`** (in the repository root, next to `docker-compose.yml`)

   ```bash
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # use the output as DJANGO_SECRET_KEY
   ```

   Edit `.env` and replace every placeholder. Check that nothing was left behind:

   ```bash
   grep -n "YOUR-\|replace-with\|USER:PASSWORD" .env      # should print nothing
   git status                                              # .env must NOT be listed
   ```

4. **Build and start**

   ```bash
   docker compose up --build -d
   docker compose ps
   ```

5. **Create the tables** (the first time, and whenever migrations are added)

   ```bash
   docker compose exec backend python manage.py migrate
   ```

6. **Lock the tables down** (new Supabase projects only): run the SQL from
   [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md), "Lock down the database".

7. **Open the app:** <http://localhost:5173> (frontend) and <http://localhost:8000> (API).
   Sign up with an email address Supabase is allowed to send to (see the Supabase doc).

---

## 7. Environment variables

Docker Compose reads `.env` from the repository root and passes each service only the
variables listed under its `environment:` in `docker-compose.yml`.

| Variable                        | Used by  | Required | Notes                                                          |
| ------------------------------- | -------- | -------- | -------------------------------------------------------------- |
| `VITE_SUPABASE_URL`             | frontend | yes      | Public. `https://<project-ref>.supabase.co`                    |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | frontend | yes      | Public by design. **Never** the secret / service-role key.     |
| `VITE_API_URL`                  | frontend | no       | Default `http://localhost:8000`                                |
| `DATABASE_URL`                  | backend  | yes      | **Secret.** Supabase *Session pooler* URI                      |
| `DATABASE_SSLMODE`              | backend  | no       | Default `require`                                              |
| `SUPABASE_URL`                  | backend  | yes      | Token verification keys and issuer are derived from this       |
| `DJANGO_SECRET_KEY`             | backend  | yes      | **Secret.** Long random string; no default                     |
| `DJANGO_DEBUG`                  | backend  | no       | Default `false`. Use `true` only for local debugging           |
| `DJANGO_ALLOWED_HOSTS`          | backend  | no       | Comma-separated. Default `localhost,127.0.0.1`                 |
| `CORS_ALLOWED_ORIGINS`          | backend  | no       | Comma-separated frontend origins. Default `http://localhost:5173` |
| `SUPABASE_JWT_AUDIENCE`         | backend  | no       | Default `authenticated`                                        |
| `SUPABASE_JWT_SECRET`           | backend  | legacy   | **Secret.** Only for old projects that still sign with HS256   |
| `SUPABASE_JWKS_URL`, `SUPABASE_JWT_ISSUER` | backend | no | Derived from `SUPABASE_URL`; override only if needed       |

Rules:

- Anything starting with `VITE_` ends up **inside the browser bundle**. Never give a secret a `VITE_` name.
- Never commit `.env`, database passwords, JWT secrets or Supabase secret / service-role keys.
- Vite reads `VITE_*` values when it starts (dev) or builds (production), not at runtime in the browser.

---

## 8. Daily commands

| Task                                | Command                                                      |
| ----------------------------------- | ------------------------------------------------------------ |
| Start in the background             | `docker compose up -d`                                       |
| Stop                                | `docker compose down`                                        |
| Status                              | `docker compose ps`                                          |
| Follow backend logs                 | `docker compose logs -f backend`                             |
| Follow frontend logs                | `docker compose logs -f frontend`                            |
| Run migrations                      | `docker compose exec backend python manage.py migrate`      |
| Create a migration after model edits| `docker compose exec backend python manage.py makemigrations`|
| Run the tests                       | `docker compose exec backend python manage.py test`         |
| Django system check                 | `docker compose exec backend python manage.py check`        |

### What to run after which change

| You changed...                                    | Run                                          |
| ------------------------------------------------- | -------------------------------------------- |
| Python code or Django settings                    | `docker compose restart backend` (Gunicorn does **not** auto-reload) |
| Frontend code                                     | nothing (Vite reloads by itself)             |
| `.env` or `docker-compose.yml`                    | `docker compose up -d --force-recreate`      |
| `requirements.txt`, `package.json`, a Dockerfile  | `docker compose up -d --build`               |

`docker compose restart` does **not** re-read `.env`; a container's environment is fixed
when it is created. Use `--force-recreate` after editing it.

There is no database container, so `docker compose down -v` is not needed for resets.
To reset data, use the Supabase dashboard of your own development project.

The Django admin site is not installed, so `createsuperuser` does not exist in this project.

---

## 9. Running the tests

```bash
docker compose exec backend python manage.py test
```

Tests use a throw-away in-memory SQLite database; they never touch Supabase. The two
`Could not load SentenceTransformer / CrossEncoder` lines are expected while the ML
libraries are not installed (see "The grading engine").

---

## 10. Backend notes

- Change a model in `evaluation/models.py` → `makemigrations` → commit the generated file
  in `evaluation/migrations/` → `migrate` on every database that should get the change.
  Never edit or delete a migration that others have already applied.
- Authorization uses the verified token, never an ID sent by the browser. A teacher row
  is created automatically on the first signed-in request.
- Every new view inherits "login required" and the per-user rate limit. Expensive views
  should also set `throttle_scope = 'grading'` (see `api/views.py`).
- Database connections are reused for up to 5 minutes (`conn_max_age=300`); opening a
  fresh connection to Supabase costs more than a second from a laptop.
- Gunicorn prints one access line per request with its duration, for example
  `POST /api/auth/profile/ HTTP/1.1 200 0.62s`.

## 11. Frontend notes

- All API calls go through `frontend/src/lib/api.js`, which attaches the Supabase token.
- The Vite server started by Docker Compose is a **development** server. A production
  deployment serves the static output of `npm run build` instead.
- Add dependencies with `npm install <package>` inside `frontend/`, then commit both
  `package.json` and `package-lock.json` and rebuild the image (`up -d --build`).

---

## 12. Git workflow

```bash
git checkout pre-production
git pull
git checkout -b fix/short-description        # or feature/short-description
# ... edit, then test:
docker compose exec backend python manage.py test
git status                                   # .env must NOT be listed
git add <the files you changed>              # avoid "git add ."
git commit -m "Describe the change"
git push -u origin fix/short-description
```

Open a pull request **into `pre-production`**, merge it, then `git checkout pre-production && git pull`.
Promote `pre-production` to `main` only when the whole deployment has been checked.

Good commit messages say what changed: `Return 401 instead of 500 for missing tokens`,
`Reuse database connections for 5 minutes`. Avoid `fix`, `update`, `changes`, `final`.

If a real secret is ever committed, treat it as leaked: **rotate it first** (new database
password, new keys), then worry about cleaning the history.

---

## 13. Troubleshooting

| Symptom                                              | Likely cause / fix                                                                  |
| ---------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `DATABASE_URL must be set` or `DJANGO_SECRET_KEY must be set` | Variable missing from `.env`, or you ran compose from the wrong folder. Then `up -d --force-recreate`. |
| `password authentication failed`                     | Wrong database password in `DATABASE_URL` (special characters must be URL-encoded). |
| `Tenant or user not found`                           | Project paused, wrong pooler host, or username without the project ref. Copy host and username from Supabase **Connect → Session pooler** (the `aws-<n>` number in the host can change). |
| API returns `500` with no details                    | `DEBUG` is off on purpose. Read the real error: `docker compose logs --tail 50 backend`. |
| API returns `401` after signing in                   | Token rejected: check `SUPABASE_URL`, and whether the project uses legacy HS256 (needs `SUPABASE_JWT_SECRET`). |
| Browser shows a CORS error                           | Add the frontend origin to `CORS_ALLOWED_ORIGINS`, then `up -d --force-recreate`.   |
| Code change has no effect                            | Backend: `docker compose restart backend`. Dockerfile / requirements: rebuild.      |
| "Email address not authorized" on sign-up            | Supabase's built-in email sender only delivers to your own team; see the Supabase doc. |
| Supabase logs show `pg_pgrst_no_exposed_schemas` errors, or `curl` to the REST API returns `PGRST002` | Expected when the Data API is disabled. Harmless. |
| First request after a restart takes 2-4 seconds      | Each worker opens its first database connection and loads signing keys. Normal.     |
| `permission denied ... docker.sock`                  | Add your user to the `docker` group (section 4).                                    |

---

## 14. Deployment plan (not live yet)

Frontend, backend and database are deployed **separately**, so one failing does not take
down the others. They stay in this one repository; each platform deploys one folder.

| Part     | Planned host                  | Notes                                                              |
| -------- | ----------------------------- | ------------------------------------------------------------------ |
| Frontend | Vercel                        | Root directory `frontend`, build `npm run build`, set the three `VITE_*` variables. |
| Backend  | Render (Docker web service)   | Uses `backend.Dockerfile`; variables are entered in the dashboard, not a file. |
| Database | Supabase (separate project)   | One project per environment.                                       |

Before anything goes online:

- [ ] `DJANGO_DEBUG` unset or `false`; a fresh `DJANGO_SECRET_KEY` for that environment
- [ ] `DJANGO_ALLOWED_HOSTS` and `CORS_ALLOWED_ORIGINS` set to the real domains
- [ ] Supabase **Site URL** and **Redirect URLs** set to the deployed frontend address
- [ ] Custom SMTP configured in Supabase (the built-in sender only emails your own team)
- [ ] Production container images: no Vite dev server, no source bind mounts, non-root user
- [ ] Choose the backend region next to the database region; decide how to run the ML models
- [ ] `docker compose exec backend python manage.py check --deploy` reviewed
- [ ] Database lock-down SQL applied and verified

---

## 15. Known issues (to fix before production)

- The ML libraries are not installed, so the grading engine runs the keyword fallback.
- Re-evaluating an exam overwrites marks a teacher already reviewed, and the AI mark and
  the teacher's final mark are not stored separately.
- A teacher row can be linked to a Supabase account by matching email without checking
  that the email is verified. Keep "Confirm email" enabled in Supabase.
- The dashboard runs many queries per request, and the frontend calls
  `/api/auth/profile/` several times per page load.
- Input size limits are missing on some request fields.

---

## 16. Team rules

1. Run the project with Docker Compose.
2. Never commit secrets; check `git status` before every commit.
3. Work on a branch created from `pre-production`; one issue per branch.
4. Add dependencies to `package.json` / `requirements.txt`, then rebuild; do not install packages by hand inside containers.
5. Run the tests before opening a pull request.
6. Keep this README and `docs/SUPABASE_SETUP.md` up to date when architecture, environment variables, Docker setup or the deployment changes.
