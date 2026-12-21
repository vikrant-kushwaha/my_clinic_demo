# My Clinic — Render-ready MVP

A small OPD management MVP with two one-time setup modes:
- Doctor Only: compact dashboard with only today's visit count.
- Doctor + Receptionist: registration count, arrivals/visits, waiting queue and completed visits.

## Included
- First-run clinic setup and persistent mode selection
- Doctor and optional receptionist login
- Patient registration and search by name, mobile, patient ID or address
- Separate visit history per patient
- Daily token format `YYYYMMDDNNN` (serial resets daily)
- Free-text symptoms and medicines
- Prescription template selection and template list
- Visit status updates for queue mode
- PDF prescription download
- SQLite locally; PostgreSQL via `DATABASE_URL` on Render

## Run locally
Python 3.11+ recommended.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000. The first visit opens one-time clinic setup. Choose Doctor Only or Doctor + Receptionist. Setup does not repeat at login.

## Deploy on Render
1. Create a GitHub repository and upload the contents of this folder.
2. In Render, choose **New + → Blueprint** and connect the repository.
3. Render reads `render.yaml`. Confirm the web service and database creation.
4. Wait for deploy, then open the service URL. Complete first-time setup.
5. Save your credentials securely.

## Important demo / production notes
- Use fictional data only on free demo infrastructure.
- Render free services/databases may sleep, expire, or have limited persistence. Do not store real patient data on a free demo database.
- Before production: use a paid managed PostgreSQL plan with backups, TLS, tested restore, strong secrets, rate limiting, CSRF protection, audit logging, and a privacy/security review.
- WhatsApp delivery is not wired yet. The setting is saved, but no messages are sent. Add the official Meta WhatsApp Cloud API only after configuring credentials, approved templates where required, and patient consent.
- The current PDF generator is intended for basic English text. For Hindi/Unicode prescriptions, embed a suitable Unicode font before production.
- This is an administrative record tool, not a diagnostic or clinical decision-support system.

## Demo accounts
Create your own usernames/passwords during initial setup. No hard-coded default credentials.
