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
- Free-text prescription fields without a prescription-template selector
- Visit status updates for queue mode (Waiting / In Consultation / Completed / Cancelled)
- Appointment booking by date and time, with arrival-to-queue conversion
- Follow-up interval in days; due date is calculated from the visit date
- WhatsApp click-to-chat follow-up reminder (manual send)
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
- WhatsApp: post-visit click-to-chat message is prefilled for manual sending. A separate doctor-only WhatsApp Campaign page lets the doctor upload an image, write a message, preview it, and save campaign drafts. Bulk delivery is intentionally not enabled yet; connect Meta WhatsApp Cloud API, approved templates, credentials and patient opt-in before sending promotional campaigns.
- The current PDF generator is intended for basic English text. For Hindi/Unicode prescriptions, embed a suitable Unicode font before production.
- This is an administrative record tool, not a diagnostic or clinical decision-support system.

## Demo accounts
Create your own usernames/passwords during initial setup. No hard-coded default credentials.


## Clinic branding and prescription PDF
- Open **Settings** as the doctor and upload a clinic logo and doctor's signature (PNG/JPG, maximum 2 MB each).
- The logo and doctor's signature are stored in the clinic database and printed on prescription PDFs. Patient signature is not included.
- The prescription PDF opens inline in a new browser tab from the visit page.
- Token-only WhatsApp text includes the patient's name, OPD token, visit date, clinic name, doctor name, and the closing line: “Your health, our priority.”
- WhatsApp currently opens a pre-filled message; the user must press Send. Automatic sending still requires Meta WhatsApp Cloud API setup.

## WhatsApp Campaign drafts
- Open **WhatsApp Campaign** from the doctor navigation.
- Upload a PNG/JPG image (up to 5 MB), write the campaign message, preview it, and save a draft.
- The page shows registered patient count and count with a mobile number. These are informational counts, not proof of marketing consent.
- No bulk message is sent in this version. Meta WhatsApp Cloud API integration and opt-in controls are required before campaign delivery.


## Appointment management
- Open **Appointments** from the navigation to book a patient against a date and time.
- Appointments can be cancelled before arrival.
- Receptionist can mark a booked appointment as arrived; the app creates a daily OPD token and adds the patient to the waiting queue.
- Appointments are linked to existing patient profiles. Register a new patient first if needed.

## OPD queue
- In Doctor + Receptionist mode, the receptionist dashboard lists today's queue in token order.
- Use **Call next patient** to move the earliest waiting token to In Consultation.
- Status can also be updated manually to Waiting, In Consultation, Completed or Cancelled.

## Patient visit history and follow-up reminders
- A patient has one permanent profile and can have any number of separate visits.
- Every visit gets its own date, OPD token, symptoms, diagnosis, medicines, advice and follow-up details. Saving a second or later visit does not overwrite earlier prescriptions.
- The patient profile shows all visits date-wise, newest first; open any visit to view its complete prescription.
- Prescription template fields have been removed from the visit workflow.
- Enter **Follow-up after (days)** (for example, 7). The due date is calculated as visit date + entered days. Existing follow-up dates are migrated to day intervals when the new column is added.
- **Follow-ups** lists overdue follow-ups and those due within the next 30 days.
- WhatsApp opens a pre-filled reminder message. Staff must review and press Send; no scheduled or automatic reminders are sent by this MVP.

## Public clinic website and online appointment requests
- The public homepage (`/`) is part of the same FastAPI/Jinja2 application as the existing doctor and receptionist dashboards.
- Public pages include clinic introduction, doctor profile, services, clinic timings, contact information, WhatsApp enquiry link, and appointment request form.
- Doctor can update public homepage content from **Public Website** in the dashboard navigation.
- Public appointment requests are saved as `pending`. Receptionist/authorized staff can approve or reject them from **Appointments**. Approved appointments use the existing arrival-to-OPD-token workflow.
- Existing internal appointment booking, patient records, visit history, prescriptions, follow-ups, queue, and PDF features are retained.
- No payment, billing, invoice, collection, or payment-status feature is included.
- Public booking currently requests a preferred date and time; it does not promise an instant confirmed slot. Clinic staff must approve the request. Confirmed appointments at the same exact date/time are checked before approval.

## Render free-tier limitations
- The included `render.yaml` provisions a free web service and a free Render Postgres database for demo/testing.
- Render free web services sleep after 15 minutes without traffic and can take around a minute to wake up.
- A free Render Postgres database expires after 30 days. Export/upgrade before expiry if you need to retain demo data. Free web services also have ephemeral local filesystems.
- This free setup is for demonstration only, not real patient records or production clinic operations. Use durable paid database/storage, backups, and a security/privacy review before real use.
