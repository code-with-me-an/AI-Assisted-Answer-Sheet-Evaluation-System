# Supabase setup: authentication, database and lock-down

This project uses Supabase for two things only: **Auth** (sign-up, sign-in, tokens) and a
hosted **PostgreSQL** database. React never receives database credentials. Django keeps
the API, authorization, business logic and the ORM.

```text
React ──sign in──► Supabase Auth
React ──Bearer access token──► Django REST API ──ORM (session pooler)──► Supabase PostgreSQL
```

Use **one Supabase project per environment** (for example `answer-sheet-preprod` for
testing and a separate one for production). Menu names in the dashboard change from time
to time; if a label below differs slightly, look for the closest match.

---

## 1. Dashboard settings (per project)

### Authentication

1. **Authentication → Sign In / Providers → Email**
   - Email provider: **enabled** (the app only uses email + password).
   - Allow new users to sign up: **enabled**.
   - **Confirm email:** keep it **on** for anything shared with other people. With it on,
     a user must click an emailed link before signing in. Turning it off is acceptable
     only on a private test project, because it lets anyone register with any address
     (see "Known limitation" below).
2. **Authentication → URL Configuration**
   - **Site URL:** the frontend address (`http://localhost:5173` locally).
   - **Redirect URLs:** add every frontend address that may receive the confirmation link
     (`http://localhost:5173/**`, later the deployed frontend). If the Site URL is wrong,
     the confirmation link opens a page that does not exist (the account is still confirmed).
3. **Emails / SMTP**
   - Supabase's built-in email sender is for testing: it only delivers to addresses that
     belong to your Supabase organization and is heavily rate-limited. Signing up with any
     other address fails with "Email address not authorized".
   - Before real teachers use the app, configure a **custom SMTP provider** under the
     Authentication email settings.

### Keys and connection details

1. **Project URL** (`https://<project-ref>.supabase.co`) and the **publishable key**
   (starts with `sb_publishable_`; the legacy `anon` key also works): **Project Settings →
   API Keys** or the **Connect** button. These two go to the frontend and are public by design.
2. **Database connection string:** **Connect → Session pooler**. Use this one and not the
   direct connection: the direct host is IPv6-only, and many networks (including some home
   and campus connections) have no IPv6. The session pooler works over IPv4 and suits a
   long-running server. The URI looks like:

   ```text
   postgresql://postgres.<project-ref>:<password>@<pooler-host-from-Connect>:5432/postgres
   ```

   **Copy the host from the Connect dialog; never type it.** Pooler hosts look like
   `aws-<n>-<region>.pooler.supabase.com`, but the number `<n>` is a cluster index that
   cannot be derived from the region, and a region can have more than one cluster. A wrong
   host or a username without `.<project-ref>` produces `Tenant or user not found`.

   Replace the password placeholder with your database password. Use letters and digits
   only when generating it; characters like `@` or `#` must be URL-encoded inside the URI.
3. **Never** copy the secret / service-role key into this project. Django does not need it.
4. **Token signing:** current projects sign tokens with a private key, and Django verifies
   them with the project's public key set (JWKS, derived from `SUPABASE_URL`). Only a
   *legacy* project that still signs with a shared secret needs `SUPABASE_JWT_SECRET`
   (**Project Settings → JWT Keys**). If every request returns `401` after signing in,
   this is the first thing to check.

---

## 2. Environment variables

Copy `.env.example` to `.env` in the repository root and replace every placeholder.
Docker Compose loads this file; Git ignores it.

Frontend (public, ends up in the browser bundle):

```dotenv
VITE_SUPABASE_URL=https://<project-ref>.supabase.co
VITE_SUPABASE_PUBLISHABLE_KEY=sb_publishable_...
VITE_API_URL=http://localhost:8000
```

Backend (secret):

```dotenv
DATABASE_URL=postgresql://postgres.<project-ref>:<password>@<pooler-host-from-Connect>:5432/postgres
DATABASE_SSLMODE=require
SUPABASE_URL=https://<project-ref>.supabase.co
DJANGO_SECRET_KEY=<long random string>
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
CORS_ALLOWED_ORIGINS=http://localhost:5173
```

Generate the secret key with `python3 -c "import secrets; print(secrets.token_urlsafe(50))"`.

- `SUPABASE_JWKS_URL` and `SUPABASE_JWT_ISSUER` are derived from `SUPABASE_URL`.
  `SUPABASE_JWT_AUDIENCE` defaults to `authenticated`.
- `SUPABASE_JWT_SECRET` stays unset unless the project uses legacy HS256 signing.
- Never put `DATABASE_URL`, a password, a JWT secret or a service-role key in a `VITE_` variable.
- After editing `.env`, run `docker compose up -d --force-recreate`; a plain restart keeps the old values.

---

## 3. Database migrations

Run migrations against the configured Supabase database, not a local container (there is
no database container):

```bash
docker compose up --build -d
docker compose exec backend python manage.py migrate
docker compose exec backend python manage.py check
```

A second `migrate` should print `No migrations to apply.` Expect tables named
`evaluation_*` plus `django_migrations` in the `public` schema.

---

## 4. Lock down the database (do this for every new project)

Tables created by Django migrations live in the `public` schema. Supabase can expose that
schema through an automatic public REST API (the **Data API**), and the publishable key in
the frontend is enough to call it. Django reaches the database over its own private
connection, so none of this affects Django. We close the public route in three layers.

1. **Disable the Data API** if your project offers the setting (**Project Settings → Data API**).
   The frontend only calls `supabase.auth.*`; it never queries tables through Supabase.
   Auth is a separate service and keeps working.
2. **Enable Row Level Security and remove API permissions.** In **SQL Editor → New query**, run:

   ```sql
   DO $$
   DECLARE t record;
   BEGIN
     FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public'
     LOOP
       EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
     END LOOP;
   END $$;

   REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
   REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;

   ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
   ```

3. **Verify** (run each query separately):

   ```sql
   SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public' ORDER BY 1;
   ```

   Every row must show `rowsecurity = true`.

   ```sql
   SELECT table_name, grantee, privilege_type FROM information_schema.role_table_grants
   WHERE table_schema = 'public' AND grantee IN ('anon', 'authenticated');
   ```

   This must return **zero rows**. Then run `docker compose exec backend python manage.py migrate`
   again to confirm Django still connects.

**Whenever a migration creates a new table,** repeat the first statement of step 2 (RLS)
and re-run the verification. The `ALTER DEFAULT PRIVILEGES` lines already keep new tables
closed to the API roles, but RLS has to be enabled for them again.

**Expected noise:** with the Data API disabled, the Supabase Postgres logs repeat
`schema "pg_pgrst_no_exposed_schemas" does not exist` about twice a minute, and a request to
`<project-url>/rest/v1/...` returns `PGRST002`. This is documented Supabase behavior, not
a fault, and does not affect Django.

---

## 5. Authentication and profile synchronization

The browser signs up and signs in with `supabase.auth.signUp` and
`supabase.auth.signInWithPassword`. The API helper (`frontend/src/lib/api.js`) attaches the
current access token as `Authorization: Bearer <token>` to every call.

For each request, Django (`evaluation/authentication.py`) accepts the token only if:

- its signature verifies: with the project's public keys (ES256 / RS256, fetched from the
  JWKS endpoint) or, for legacy projects, with `SUPABASE_JWT_SECRET` (HS256);
- the issuer equals `<SUPABASE_URL>/auth/v1` and the audience equals `authenticated`;
- the `exp`, `sub`, `aud` and `iss` claims are all present and the token has not expired.

Anything else returns `401`. `DEBUG` never relaxes these checks. The user ID and email come
from the verified claims; the browser can never supply them.

**Teacher profiles.** `POST /api/auth/profile/` creates or updates a `Teacher` row keyed by
`supabase_user_id`. The row is also created automatically on the first signed-in API call,
so a valid account does not get `403` for lacking a profile. A `403` happens only if the
token has no email address. Every query is scoped to the logged-in teacher.

**Known limitation.** If a legacy `Teacher` row exists with the same email and no Supabase
ID, the first account that presents that email claims it. The code does not check that the
email is verified, so keep **Confirm email** enabled and review historical rows before
inviting users. Tightening this is on the to-do list.

---

## 6. Running outside Docker (optional)

Export the backend variables from section 2 in your shell, then:

```bash
cd backend
python manage.py migrate
python manage.py runserver
```

`manage.py test` needs no database variables; it uses an in-memory SQLite database.

---

## 7. Security rules

- Supabase Auth owns passwords, sessions and logout.
- Django verifies every token signature and never decodes unsigned tokens.
- React only has the project URL and the publishable key.
- Ownership comes from the verified user (`request.user.teacher`), never from request data.
- Keep `.env` private. Never commit the database URL or password, a JWT secret, or a
  secret / service-role key. If one is ever committed, rotate it immediately.
- Use a separate Supabase project for each environment.

---

## 8. Troubleshooting

| Symptom | Check |
| --- | --- |
| `401` on every call after signing in | `SUPABASE_URL` correct? Legacy HS256 project (needs `SUPABASE_JWT_SECRET`)? Backend logs show the status of each request. |
| `Tenant or user not found` | The pooler could not match host + username to a project. Check, in this order: the project is not paused (dashboard says Healthy); the host equals the one in **Connect → Session pooler** (the `aws-<n>` number can change); the username is `postgres.<project-ref>`. The password is rarely the cause. |
| `password authentication failed` | Wrong password, or special characters not URL-encoded. |
| Timeouts / host not found | You copied the direct connection instead of the **Session pooler** string. |
| "Email address not authorized" | Built-in sender only emails your own team; use your own address or configure SMTP. |
| Confirmation link opens a dead page | Fix **Site URL** / **Redirect URLs** (section 1). |
| `PGRST002` from the REST API | Expected when the Data API is disabled (section 4). |
