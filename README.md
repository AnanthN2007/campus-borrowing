# Borrowed

Borrowed is a campus exchange for RVCE students. One verified account can list items, request items, arrange collection at campus pickup points, message the other student, and track return. Moderators manage the pilot's users, listings taxonomy, pickup points, and incident reports.

## Run locally

Use Python 3.10 or later. From the project folder, run:

```sh
python server.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The browser uses standard HTML, CSS, and JavaScript. The Python server uses SQLite and the Python standard library, so there is no package installation or frontend build.

The default loopback mode provides sample listings and demo accounts. Select **Log in**, then choose **Aisha**, **Arjun**, or **Meera** to act as a student, or **Admin** to act as a moderator. Changes persist in `.campus/demo.sqlite3`. To try the exchange from two accounts at once, use a regular browser window and a separate private window.

## Walk through the exchange

1. Sign in as **Aisha** and open an available item listed by **Arjun**. Choose collection and return dates and a pickup point, then send a borrowing request.
2. Switch to the lender's account. In **My activity**, accept the request. Either party can use the request's chat to arrange handover.
3. Confirm handover and return in the loan record. Both parties can add condition photos and leave a rating after return.
4. To take the other route, post a wanted item with a needed-by date. Switch to another student, offer a matching item, and accept that offer from the requester's account.
5. Report damage, a missed handover, or an unreturned item from a loan. Switch to the demo moderator to see the report queue.

## Trust points instead of a deposit

Borrowed uses trust points as a security deposit. Points can't be bought or cashed in.

- Everyone starts with 100 points. Lenders set a deposit of 0–50 points on each listing (10 by default).
- The deposit is held when the lender accepts a request, and comes back when the lender confirms the return. Cancelling before handover returns it too.
- On-time returns earn the borrower 5 points, and each completed loan earns the lender 2. A late return costs 5 points a day from the deposit, and those points go to the lender.
- If the lender reports a problem when confirming a return, the deposit stays on hold until a moderator resolves the report and decides how many points go to the lender. Moderators can also mark an unreturned item as lost.
- A student with an overdue item can't borrow anything else. Each student can have 2 items on loan at once, plus 1 more for every 3 on-time returns (up to 5).
- Borrowers must add their USN to their profile. The other side of a loan, and moderators, can see it.

## Configure a campus pilot

For free hosting on Render with a Turso database and Google sign-in, follow [DEPLOY.md](DEPLOY.md). To run on your own server instead, use a separate production database and set these environment variables before starting the server. Point an HTTPS reverse proxy at the app and keep the backend bound to loopback if the proxy runs on the same machine.

| Environment variable | Value |
| --- | --- |
| `CAMPUS_DEMO` | `0` for verified sign-in with a separate production database |
| `CAMPUS_DOMAIN` | The college-approved student email domain, without an @ |
| `CAMPUS_ADMIN_EMAIL` | The approved moderator email on that domain. The first sign-in uses the same OTP flow. |
| `CAMPUS_PUBLIC_ORIGIN` | The public HTTPS origin, such as `https://borrow.example.edu` |
| `CAMPUS_HOST`, `CAMPUS_PORT` | The bind address and port. Defaults are `127.0.0.1` and `8000`. |
| `CAMPUS_DB` | Optional path to the SQLite file. Production defaults to `.campus/production.sqlite3`. |
| `GOOGLE_CLIENT_ID` | Optional. Enables "Sign in with Google" for accounts on `CAMPUS_DOMAIN`. |
| `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` | Optional. Keep the data in a Turso database instead of a local SQLite file. |
| `PORT` | Used when `CAMPUS_PORT` is unset, as on Render. |
| `SMTP_HOST`, `SMTP_PORT` | Optional with Google sign-in. The campus-approved mail relay and its port, for emailed codes and reminders |
| `SMTP_USER`, `SMTP_PASSWORD` | Relay credentials, when the relay requires authentication |
| `SMTP_FROM` | The authorized sender address |
| `SMTP_MODE` | `starttls` (default), `ssl`, or `plain` |

Confirm that eligible students can receive OTP mail on the approved domain, and test both OTP and loan reminders through the pilot mail relay. Coordinate with the college on any additional approval it requires for participation.

Before inviting students, name the moderators, decide how they will handle losses and damage, and confirm two or three staffed or easy-to-find pickup points. Use the admin panel to update the sample locations. The platform connects students and does not insure items.

Seed 30–50 items across the launch categories and invite one section or hostel block. During the pilot, track the share of requests receiving an offer and time to first offer, completed and on-time returns, incidents per 100 loans, and repeat borrowers and lenders. Ask participants how easy it was to get an item.

## Contributor skill setup

To install the requested contributor skill, run this command from the project folder with access to the npm registry.

```sh
npx skills@latest add mattpocock/skills --skill=setup-matt-pocock-skills
```
