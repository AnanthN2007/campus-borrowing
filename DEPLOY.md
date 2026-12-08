# Hosting Borrowed for free

Borrowed runs on three free services. None needs a payment card.

| Piece | Service | Why |
| --- | --- | --- |
| Web server | Render (free web service) | Runs `python server.py` from this repository. |
| Database | Turso (free plan) | SQLite in the cloud. Render's free disk is wiped on every restart, so data can't live there. |
| Sign-in email | Google Apps Script on your Gmail | Sends one-time sign-in codes to `@rvce.edu.in` addresses. Render's free tier blocks SMTP, so the server calls this script over HTTPS. |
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
   - `MAIL_WEBHOOK_URL`, `MAIL_WEBHOOK_SECRET`: from step 3.

## 3. Sign-in codes by email

Students sign in with a one-time code sent to their `@rvce.edu.in` address. Render's free tier blocks outgoing SMTP, so the codes go out through a small Google Apps Script that sends from your Gmail. It's free, and allows about 100 emails a day on a personal account.

1. Open [script.google.com](https://script.google.com), create a new project, and paste in `mail_webhook.gs` from this repository.
2. Change `SECRET` to a long random phrase of your own. Keep it private.
3. Choose **Deploy → New deployment → Web app**. Set *Execute as* to **Me** and *Who has access* to **Anyone**, then deploy. Approve the permission to send email. If Google warns that the app isn't verified, choose *Advanced → Go to project*. It's your own script.
4. In Render, set `MAIL_WEBHOOK_URL` to the web app URL (it ends in `/exec`) and `MAIL_WEBHOOK_SECRET` to the same phrase.

The script only sends to `@rvce.edu.in` addresses, and the server only issues codes for that domain.

Optional: the server also supports "Sign in with Google" (`GOOGLE_CLIENT_ID`) on a custom domain, and plain SMTP (`SMTP_*`) on hosts that allow it.

## 4. Keep it awake

Create a free job at [cron-job.org](https://cron-job.org) (or an HTTP monitor at UptimeRobot) that opens `https://<your-render-url>/healthz` every 10 minutes. Running all month uses about 744 of Render's 750 free hours, so keep this the only free Render service on the account.

## Local development

`python server.py` still runs the demo with a local SQLite file and sample accounts. Run the tests with `python -m unittest discover tests`.
