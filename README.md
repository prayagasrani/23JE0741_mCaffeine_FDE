# PO Desk: Purchase Order intake and approval (PEP Brands FDE assignment)

**Admission number:** 23JE0741 · **Name:** Prayag Asrani

**Live URL:** https://two3je0741-mcaffeine-fde.onrender.com · Health: https://two3je0741-mcaffeine-fde.onrender.com/health
(Render free tier sleeps when idle, so the first request can take 30–60 s.)

| Login (username or email) | Role | Why it exists |
|---|---|---|
| `creator1` / `creator1@podesk.example.com` | Creator | Raises POs |
| `creator2` / `creator2@podesk.example.com` | Creator | Shows that creators can't see each other's POs |
| `approver1` / `approver1@podesk.example.com` | Approver | Decides POs |
| `lead1` / `lead1@podesk.example.com` | Creator + Approver | Shows that nobody can approve their own PO |

All four share the password `Po-k-OA3ksmP0zl` (test accounts only).

## What works

- **Core A:** login through **Supabase Auth** (it stores and checks the passwords); roles kept in our own `users` table; DRAFT → SUBMITTED → APPROVED/REJECTED → resubmit, all enforced on the server; append-only action history (who, what, DB server time, remark).
- **Core B:** Docker app on Render, Postgres on Supabase, PDFs in a **private** Supabase Storage bucket opened through 5-minute signed links, `/health` that checks the DB, friendly error pages with a reference id, request logs with timestamps, secrets only in env vars.
- **Part 1 L1 and L2 both work.** Header, total and every line item come from digital PDFs into an editable form and table. All 5 checks run on the server and block submit.
- **Optional OCR challenge: done.** Sample 4 is read with Tesseract, including its different template, and goes through the same checks.

Results on the sample files (full JSON in [`outputs/`](outputs/), produced by `scripts/extract_samples.py`):

| File | Method | PO no. / date / vendor | Lines | Printed vs calculated | Outcome |
|---|---|---|---|---|---|
| sample_1_digital | text layer | PO-2026-001 / 2026-11-15 / ABC Industries | 5 (wrapped description joined) | ₹2,54,200 = ₹2,54,200 | all checks pass |
| sample_2_mismatch | text layer | PO-2026-003 / 2026-11-20 / XYZ Cosmetics LLP | 3 | ₹1,42,500 ≠ ₹1,24,500 | **PO maths fails**, total highlighted, submit blocked |
| sample_3_resent | text layer | PO-2026-001 / "15 Nov 2026" → 2026-11-15 | 5 | match | **upload refused (409): "PO number PO-2026-001 already exists"** |
| sample_4_garbled | OCR | PO-2026-005 / 2026-11-22 / Green Leaf Naturals | 4 (Sr. column, Rs.) | ₹1,91,400 = ₹1,91,400 | passes, with an "OCR: verify every value" warning |
| sample_4 with OCR off | none | – | – | – | "can't be read automatically (text layer is garbled, 24% normal characters)"; empty form for manual entry |

## Run locally

```bash
python -m venv .venv && .venv/Scripts/activate      # (Linux/macOS: source .venv/bin/activate)
pip install -r requirements-dev.txt
cp .env.example .env    # fill in: DATABASE_URL=sqlite:///./local.db, STORAGE_BACKEND=local, SEED_PASSWORD=..., SECRET_KEY=...
uvicorn app.main:app --reload        # http://localhost:8000 ; tables + 4 users are created on startup
pytest -q                            # 60 tests: parsing, checks, every rule in section 3, Supabase Auth (fake server)
```
Locally, `AUTH_PROVIDER=local` (bcrypt in our own table) lets everything run offline. Production uses `AUTH_PROVIDER=supabase`.
To run the tests on a real Postgres instead of SQLite, set `TEST_DATABASE_URL` to an **empty** database. The suite has passed on PostgreSQL 16.
For OCR locally, install Tesseract (`apt install tesseract-ocr`, `brew install tesseract`, or `scoop install tesseract` on Windows). Without it, scans fall back to manual entry.

## Deploy (all free tiers, no card)

1. **Supabase project** (step-by-step guide: [docs/SUPABASE_SETUP.md](docs/SUPABASE_SETUP.md)):
   - Copy the *Session pooler* connection string (Connect → Session pooler) into `DATABASE_URL`.
   - From Project Settings → API, copy the project URL, the `anon` key and the `service_role` key.
   - Under Storage, create a **private** bucket called `po-pdfs`.
   - Under Authentication → Sign In / Providers, **turn off "Allow new users to sign up"**. Only the app creates users. Anyone who signs up anyway gets no access, because they have no role row.
2. **Check it from your machine:** put those values in `.env` with `AUTH_PROVIDER=supabase` and `STORAGE_BACKEND=supabase`, then run `python scripts/check_supabase.py`. It creates the tables and the 4 users, signs each user in through Supabase Auth, and round-trips a PDF through the private bucket. You should see three `PASS` lines.
3. **Render:** New → Blueprint → this repo (uses `render.yaml` + `Dockerfile`). Fill in `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_KEY` and `SEED_PASSWORD`. Render generates `SECRET_KEY`.
4. Open `/health`. It should say `{"status":"ok","database":"ok"}`. Log in as `creator1`.

Supabase pauses free projects after about a week without activity; resume it from the dashboard.

## Architecture and request journey

```
Browser (HTML pages) ──┐
                       ├──>  FastAPI app on Render (Docker)  ──>  Supabase Auth      (passwords, login tokens)
curl / Postman (API) ──┘              │                      ──>  Supabase Postgres  (users, POs, line items, history)
                                      │                      ──>  Supabase Storage   (private bucket with the PDFs)
                                      │
                                      └──>  logs  ──>  Render log viewer

Opening a PDF:  browser ──> app checks permission ──> app returns a signed link (valid 5 min) ──> browser loads the PDF from Storage
```

- The browser and the API both talk only to the app. They never reach the database or storage directly.
- The app is the only place where login, roles and approval rules are checked.

**What happens when a creator clicks "Upload":**
1. **Browser → backend:** `POST /pos/upload` (multipart) with the session cookie.
2. **Authentication:** at login the app sent the password to Supabase Auth, got back a signed token, matched the Supabase user id to our `users` row, and set a signed session cookie. On this request the cookie gives that user id, and the user is reloaded from the DB. API callers may instead send the Supabase access token as `Authorization: Bearer …`; its signature, expiry, audience and issuer are checked. No session means 401 or a redirect to login. A user without the Creator role gets 403.
3. **Validation:** the file must be at most 5 MB (otherwise 413) and must start with `%PDF-` (otherwise 415).
4. **Extraction, in memory:** pdfplumber reads the text layer. A readability test decides whether that text is real. If it is, the parser fills the fields. If it isn't, OCR runs (or the method becomes "none"). See below.
5. **Duplicate check:** if the PO number already exists, the upload stops here with 409 and nothing is stored.
6. **Backend → storage:** the PDF is uploaded to the private bucket under a random key (`pos/<uuid>.pdf`).
7. **Backend → database:** one transaction inserts the PO (status DRAFT), its line items, and a `CREATED` history row. The UNIQUE constraint on `po_number` is the final guard. If two identical uploads race, the loser gets 409 and its stored file is deleted.
8. **Response:** a 303 redirect to `/pos/<id>`. That page re-runs the checks on the stored values, highlights failing fields, and shows how the PO was read.

## Readable vs unreadable PDFs ([`app/extraction/readability.py`](app/extraction/readability.py))

Counting characters is not enough, because sample 4 has hundreds of them and they are garbage. The text is treated as readable only if **all three** of these hold:
1. **At least 90% normal characters** (ASCII letters and digits, ₹, common punctuation). Sample 4 has 24%.
2. **At least 60% word-like tokens** (letters with a vowel, SKU-like codes, numbers).
3. **At least two PO words** such as *purchase, order, total, qty, vendor, amount*. This catches scrambled text that uses normal letters.

If any test fails, the PDF is unreadable. The user is told why, and gets an empty form. It is never filled with garbage.

**OCR, the optional challenge ([`app/extraction/pdf.py`](app/extraction/pdf.py)):**
- OCR only runs when the text layer fails the readability test. Each page is rendered at 300 dpi with pypdfium2, then read by Tesseract (`--psm 3`), which gives word boxes.
- The OCR text must pass the same readability test, then goes through the same parser and the same checks.
- Word positions let one parser handle both templates. Sample 4 has labels *above* their values ("Purchase Order No." over "PO-2026-005"), and the value is found as the segment directly below the label.
- An OCR'd PO always shows a "verify every value" warning and lists any low-confidence numeric words.

**Where OCR fails:**
- It confuses similar characters: in a test it read the GSTIN with `O2…` instead of `02…`.
- It drops digits. In page-segmentation mode 6, Tesseract dropped the "450" quantity entirely, and that line then failed the row pattern.
- It struggles with skewed or low-contrast phone photos and handwriting.

The maths checks are the safety net: a misread digit in a quantity, price or total almost always breaks qty × price = line total, or the sum of lines = PO total. A misread PO number or vendor is not caught by maths, which is why OCR results always carry the warning.

## Authentication: Supabase Auth ([`app/supabase_auth.py`](app/supabase_auth.py), [`app/security.py`](app/security.py))

- **Supabase Auth owns the passwords.** Login calls `POST /auth/v1/token?grant_type=password`. Supabase checks the password (stored bcrypt-hashed on their side) and returns a signed JWT. Our database never sees or stores a password.
- **Our `users` table owns the roles.** Each row is linked to its Supabase user by `auth_user_id`. A valid Supabase login with no row here gets **403 "no access"**, so public sign-ups can't get in even if sign-ups are left on.
- **Test users are created by the app** through the admin API (`service_role` key, server-side only), already confirmed, on startup or by `scripts/check_supabase.py`. Existing passwords are never overwritten.
- **Tokens are verified locally.** We use Supabase's published signing keys (JWKS), or `SUPABASE_JWT_SECRET` on older HS256 projects, and check signature, expiry, `aud=authenticated` and the issuer. Forged and expired tokens are tested to get 401.
- **Supabase down** gives a friendly 503 on the login page, never a stack trace.

## Access control: 401 / 403 / 404 / 409, and where each check lives

- **401: not logged in, or an invalid/expired token.** Checked by `require_user` in [security.py](app/security.py), which every protected route uses through `deps.current_user`.
- **404: a PO you're not allowed to see.** Checked by `ensure_can_view` ([permissions.py:31](app/permissions.py)). **I chose 404 rather than 403** so a creator can't probe IDs to learn which POs exist or how many there are. Other people's drafts are hidden even from approvers until submitted.
- **403: a PO you can see, but an action you may not take.** All in [permissions.py](app/permissions.py):
  - approving or rejecting without the Approver role (checked before the PO is even looked up);
  - approving or rejecting your own PO, **whatever roles you hold**;
  - an approver trying to edit;
  - a user without the Creator role trying to upload.
- **409: allowed for you, but not in this status.** Approving twice, editing a SUBMITTED or APPROVED PO, or using a duplicate PO number.
- **422: invalid input.** Reject without a reason, or submit while checks fail.

All rules live in one file, [`app/permissions.py`](app/permissions.py). The HTML routes and the JSON API both go through [`app/services.py`](app/services.py), which calls it. Hiding buttons in the UI is cosmetic.

**Race safety:**
- Approve, reject and submit are conditional updates (`UPDATE … WHERE id=? AND status='SUBMITTED' AND created_by<>?`). If two clicks arrive together, exactly one succeeds and the other gets 409.
- History is append-only in the API, and a **database trigger** blocks `UPDATE` and `DELETE` on `po_history`.

## Key decisions and libraries

- **One FastAPI app with server-rendered Jinja pages and a small JSON API**: no SPA and no build step, so it's easy to explain end to end. FastAPI, SQLAlchemy 2, psycopg 3, **Supabase Auth** (+ PyJWT to verify its tokens), Starlette signed-cookie sessions (`SameSite=Lax` as basic CSRF protection, `HttpOnly`, `Secure` in production). No starter template.
- **Rule-based parsing (regex + word positions), not an LLM.** Every value can be traced to a line on the page. Supplier documents never leave our servers. A model can't invent a plausible total. The raw machine output is saved with each PO for audit.
- **Money is stored as integer paise.** Dates are stored as ISO and shown as DD-MM-YYYY. Times are DB server time, shown in IST. PO numbers are normalised (upper-case, no spaces) before the UNIQUE check.
- **Duplicates are blocked at upload**, so the re-sent signed copy is never stored. Checks are re-run on submit from the database, not from what the browser sent.
- **A PO with no line items** shows "Line items not checked" as a warning, not a silent pass, and is still allowed to be submitted.

## Known limitations / next steps

- PDFs with several POs, or tables spanning pages, are only partly handled. Only the first 5 pages are read.
- The parser expects SKUs shaped like `AB-123`. A new supplier template may need a new label or pattern added in [`parser.py`](app/extraction/parser.py).
- Not built yet:
  - our own login rate limiting (Supabase Auth applies its own limits; a 429 is shown to the user);
  - password change / reset screens (possible through Supabase Auth, not wired into the UI);
  - logging out doesn't revoke a Bearer token already issued (it expires after Supabase's token lifetime, 1 h by default);
  - email notifications to approvers;
  - approval limits by amount;
  - pagination on the lists.
- OCR takes about 1 s per page on a laptop but 10–25 s on Render's free CPU. It runs in a worker thread, so the server (and its health check) keeps responding meanwhile. An earlier version ran it on the event loop: Render's health check timed out and restarted the app mid-upload (a 502), which `tests/test_responsiveness.py` now guards against. At volume OCR should move to a background job queue.
- Next: ingest POs straight from the shared mailbox; vendor master data, to catch vendor-name typos; an audit export.
