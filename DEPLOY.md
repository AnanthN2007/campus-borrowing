# Hosting Borrowed for free

Borrowed runs on three free services. None needs a payment card.

| Piece | Service | Why |
| --- | --- | --- |
| Web server | Render (free web service) | Runs `python server.py` from this repository. |
| Database | Turso (free plan) | SQLite in the cloud. Render's free disk is wiped on every restart, so data can't live there. |
| Sign-in | Google Identity Services | "Sign in with Google", limited to `@rvce.edu.in` accounts. No email sending needed. |
| Keep-awake | cron-job.org or UptimeRobot | Render's free tier sleeps after 15 idle minutes. A ping every 10 minutes keeps it awake. |

## 1. Turso database

1. Sign up at [turso.tech](https://turso.tech) (GitHub sign-in works).
2. Create a database named `campus-borrowing` in the **AWS US East (Virginia)** location, next to the Render server.
3. Copy the database URL (it starts with `libsql://`) and create a database token. These become `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN`.

The app creates its tables on first start.

## 2. Render web service

1. Sign up at [render.com](https://render.com) with GitHub.
2. Choose **New → Blueprint**, pick this repository, and Render reads `render.yaml`.
3. Fill in the secret values:
   - `CAMPUS_ADMIN_EMAIL`: the moderator's `@rvce.edu.in` address. That account becomes an admin when it first signs in.
   - `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`: from step 1.
   - `CAMPUS_PUBLIC_ORIGIN`: the service URL, such as `https://campus-borrowing.onrender.com`. If you don't know it yet, deploy once, copy the URL from the Render dashboard, then set it.
   - `GOOGLE_CLIENT_ID`: from step 3.

## 3. Google sign-in

1. Open the [Google Cloud console](https://console.cloud.google.com/) and create a project (a personal Google account is fine).
2. **APIs & Services → OAuth consent screen**: choose *External*, fill in the app name and your email, and publish the app. Sign-in only asks for name and email, so no review is needed.
3. **APIs & Services → Credentials → Create credentials → OAuth client ID**: choose *Web application*, and add the Render URL (for example `https://campus-borrowing.onrender.com`) under **Authorized JavaScript origins**.
4. Copy the client ID into Render as `GOOGLE_CLIENT_ID`.

The server checks every Google sign-in token and only accepts verified accounts from the `rvce.edu.in` Google Workspace domain.

## 4. Keep it awake

Create a free job at [cron-job.org](https://cron-job.org) (or an HTTP monitor at UptimeRobot) that opens `https://<your-render-url>/healthz` every 10 minutes. Running all month uses about 744 of Render's 750 free hours, so keep this the only free Render service on the account.

## Local development

`python server.py` still runs the demo with a local SQLite file and sample accounts. Run the tests with `python -m unittest discover tests`.
