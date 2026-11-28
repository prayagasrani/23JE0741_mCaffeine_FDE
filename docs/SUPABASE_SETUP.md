# Setting up Supabase (database + auth + file storage)

About 15 minutes. Free tier, no card. Supabase's menus move occasionally: if a label below doesn't match exactly, look for the nearest equivalent.

## 1. Create the project

1. Go to https://supabase.com and sign in (GitHub login is easiest).
2. **New project.**
   - Name: `po-desk`.
   - **Database password:** click *Generate a password* and **save it somewhere now**. You need it in step 2 and it isn't shown again (you can reset it later under Database settings).
   - Region: **Mumbai (ap-south-1)** if offered, or the closest one.
   - Plan: Free.
3. Wait 1–2 minutes until the project shows as ready.

## 2. Database connection string → `DATABASE_URL`

1. Click **Connect** at the top of the project page.
2. Choose the **Session pooler** string, not "Direct connection". The direct one is IPv6-only, and Render can't reach it.
3. It looks like this:
   `postgresql://postgres.abcdxyz:[YOUR-PASSWORD]@aws-0-ap-south-1.pooler.supabase.com:5432/postgres`
4. Replace `[YOUR-PASSWORD]` with the database password from step 1. **Remove the square brackets too.**
   - If the password contains `@ : / ? # %`, URL-encode those characters (e.g. `@` → `%40`). A generated password is usually letters and digits only.

## 3. API keys → `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_KEY`

1. Open **Project Settings → API Keys** (or **Data API**). The **Project URL** looks like `https://abcdxyz.supabase.co`. That is `SUPABASE_URL`.
2. Then the keys. Either kind works with the app:
   - **Legacy tab ("Legacy API Keys")**: `anon` → `SUPABASE_ANON_KEY`, and `service_role` → `SUPABASE_SERVICE_KEY`.
   - **New keys**: `sb_publishable_…` → `SUPABASE_ANON_KEY`, and `sb_secret_…` → `SUPABASE_SERVICE_KEY`.
3. The service/secret key can do anything in your project. Keep it only in `.env` and in Render. Never paste it into chat, code or git.

## 4. Auth settings

1. Go to **Authentication → Sign In / Providers** (sometimes **Authentication → Providers / Settings**).
2. **Email** provider: leave it **enabled**.
3. **Allow new users to sign up: turn it OFF.** Only the app creates users, through the admin API, and that still works with sign-ups off.

You don't need to create users by hand. The app creates `creator1@podesk.example.com`, etc. itself, already confirmed, using `SEED_PASSWORD`.

## 5. File storage bucket

1. Go to **Storage → New bucket**.
2. Name it `po-pdfs`.
3. **Public bucket: OFF** (private).
4. Optional: file size limit 5 MB; allowed MIME type `application/pdf`.

## 6. Put it in `.env`

Open `.env` in this folder and replace these lines. Keep the existing `SECRET_KEY` and `SEED_PASSWORD`, and keep `APP_ENV=development` on your laptop. "production" only works over https.

```
APP_ENV=development
DATABASE_URL=postgresql://postgres.<ref>:<db-password>@aws-0-<region>.pooler.supabase.com:5432/postgres
AUTH_PROVIDER=supabase
STORAGE_BACKEND=supabase
SUPABASE_URL=https://<ref>.supabase.co
SUPABASE_ANON_KEY=<anon or sb_publishable key>
SUPABASE_SERVICE_KEY=<service_role or sb_secret key>
SUPABASE_BUCKET=po-pdfs
OCR_ENABLED=true
```

## 7. Check it

```powershell
.venv\Scripts\python scripts\check_supabase.py
```

You want three `PASS` lines. The script never prints keys or passwords, so it's safe to paste its output into the chat.

| If you see | Fix |
|---|---|
| `Database … password authentication failed` | Wrong DB password in `DATABASE_URL`, or the `[ ]` brackets were left in. |
| `Database … could not translate host name` / timeout | You copied the Direct connection string; use the **Session pooler** one. |
| `Auth … Supabase rejected SEED_PASSWORD` | These users were created earlier with another password. Delete them under Authentication → Users and run again. |
| `Auth … access token did not verify` | Older project that signs tokens with a shared secret: copy **JWT Secret** (Project Settings → JWT / API) into `SUPABASE_JWT_SECRET`. |
| `Storage … not reachable` / 400 / 404 | Bucket name isn't exactly `po-pdfs`, or the service key is wrong. |
| `WARNING: bucket is PUBLIC` | Storage → bucket settings → make it private. |

Then restart the app and log in as `creator1` with your `SEED_PASSWORD`. The users and POs now live in Supabase. You can see them under **Table Editor** and **Authentication → Users**.

## 8. Keep it alive

Free projects pause after about a week with no activity. Until the review is over, open the app or the Supabase dashboard every few days. If it paused, click **Resume project** in the dashboard.
