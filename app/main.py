from datetime import date, datetime, timedelta
from pathlib import Path
from fastapi import FastAPI, Request, Depends, Form, File, UploadFile, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from urllib.parse import quote
import re
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import select, func, or_, inspect, text
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.utils import ImageReader
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, KeepTogether, Image as RLImage
from xml.sax.saxutils import escape
from io import BytesIO

from .database import Base, engine, get_db
from .models import Clinic, User, Patient, Visit, Prescription, DailyTokenCounter, PrescriptionTemplate, WhatsAppCampaign, Appointment
from .security import add_session_middleware, hash_password, verify_password, current_user

Base.metadata.create_all(bind=engine)

# Add branding columns to clinics table for databases created by an earlier MVP version.
def ensure_clinic_branding_columns():
    inspector = inspect(engine)
    if not inspector.has_table("clinics"):
        return
    existing = {column["name"] for column in inspector.get_columns("clinics")}
    binary_type = "BYTEA" if engine.dialect.name == "postgresql" else "BLOB"
    additions = {
        "logo_data": binary_type,
        "logo_mime_type": "VARCHAR(100)",
        "signature_data": binary_type,
        "signature_mime_type": "VARCHAR(100)",
    }
    with engine.begin() as connection:
        for column_name, column_type in additions.items():
            if column_name not in existing:
                connection.execute(text(f"ALTER TABLE clinics ADD COLUMN {column_name} {column_type}"))

ensure_clinic_branding_columns()

# Add public website content fields safely to existing clinic databases.
def ensure_public_website_columns():
    inspector = inspect(engine)
    if not inspector.has_table("clinics"):
        return
    existing = {column["name"] for column in inspector.get_columns("clinics")}
    additions = {
        "about_text": "TEXT DEFAULT ''",
        "hero_title": "VARCHAR(200) DEFAULT 'Your Health, Our Priority'",
        "hero_subtitle": "TEXT DEFAULT 'Personalized care for you and your family.'",
        "doctor_qualification": "VARCHAR(250) DEFAULT ''",
        "doctor_specialization": "VARCHAR(200) DEFAULT ''",
        "doctor_experience": "VARCHAR(80) DEFAULT ''",
        "services_text": "TEXT DEFAULT 'Consultation\nGeneral Healthcare'",
        "timings_text": "TEXT DEFAULT 'Monday - Saturday: 10:00 AM - 6:00 PM'",
    }
    with engine.begin() as connection:
        for name, column_type in additions.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE clinics ADD COLUMN {name} {column_type}"))

ensure_public_website_columns()

def ensure_followup_days_column():
    inspector = inspect(engine)
    if inspector.has_table("visit_prescriptions"):
        existing = {column["name"] for column in inspector.get_columns("visit_prescriptions")}
        if "follow_up_days" not in existing:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE visit_prescriptions ADD COLUMN follow_up_days INTEGER"))
                # Preserve previously entered follow-up dates by converting them to day intervals.
                if "follow_up_date" in existing:
                    legacy_rows = connection.execute(text("""
                        SELECT p.id, p.follow_up_date, v.visit_date
                        FROM visit_prescriptions p JOIN visits v ON v.id = p.visit_id
                        WHERE p.follow_up_date IS NOT NULL
                    """)).fetchall()
                    for row in legacy_rows:
                        try:
                            due = row.follow_up_date if isinstance(row.follow_up_date, date) else date.fromisoformat(str(row.follow_up_date)[:10])
                            visit_day = row.visit_date if isinstance(row.visit_date, date) else date.fromisoformat(str(row.visit_date)[:10])
                            days = max(0, (due - visit_day).days)
                            connection.execute(text("UPDATE visit_prescriptions SET follow_up_days = :days WHERE id = :id"), {"days": days, "id": row.id})
                        except (TypeError, ValueError):
                            continue

ensure_followup_days_column()

app = FastAPI(title="My Clinic")
add_session_middleware(app)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

def ctx(request, **kwargs):
    return {"request": request, "today": date.today(), **kwargs}

def require_user(request: Request, db: Session):
    data = current_user(request)
    if not data:
        return None
    user = db.get(User, data.get("id"))
    if not user or not user.active:
        request.session.clear()
        return None
    return user

def page(request, name, **kwargs):
    return templates.TemplateResponse(name, ctx(request, **kwargs))

@app.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    clinic = db.query(Clinic).first()
    if not clinic:
        return RedirectResponse("/setup", status_code=303)
    services = [line.strip() for line in (clinic.services_text or "").splitlines() if line.strip()]
    return page(request, "public_home.html", clinic=clinic, services=services)

@app.get("/book-appointment", response_class=HTMLResponse)
def public_booking_page(request: Request, db: Session = Depends(get_db)):
    clinic = db.query(Clinic).first()
    if not clinic:
        return RedirectResponse("/setup", status_code=303)
    return page(request, "public_booking.html", clinic=clinic, error=None)

@app.post("/book-appointment")
def public_booking_submit(request: Request, patient_name: str = Form(...), mobile: str = Form(...),
                          appointment_date: str = Form(...), appointment_time: str = Form(...),
                          reason: str = Form(""), db: Session = Depends(get_db)):
    clinic = db.query(Clinic).first()
    if not clinic:
        raise HTTPException(404, "Clinic is not configured")
    name = patient_name.strip()
    phone = re.sub(r"[^0-9+]", "", mobile.strip())
    if len(re.sub(r"\D", "", phone)) < 10 or len(name) < 2:
        return page(request, "public_booking.html", clinic=clinic, error="Please enter a valid patient name and mobile number.")
    try:
        day = date.fromisoformat(appointment_date)
        clock = datetime.strptime(appointment_time, "%H:%M").time()
        scheduled = datetime.combine(day, clock)
    except ValueError:
        return page(request, "public_booking.html", clinic=clinic, error="Please select a valid appointment date and time.")
    if scheduled < datetime.now() + timedelta(minutes=5):
        return page(request, "public_booking.html", clinic=clinic, error="Please choose a future appointment time.")
    # Public requests are held as pending until clinic staff approves them.
    patient = db.query(Patient).filter_by(clinic_id=clinic.id, mobile=phone).first()
    if patient is None:
        count = db.query(Patient).filter_by(clinic_id=clinic.id).count() + 1
        patient = Patient(clinic_id=clinic.id, patient_code=f"P{count:05d}", name=name, mobile=phone)
        db.add(patient); db.flush()
    doctor = db.query(User).filter_by(clinic_id=clinic.id, role="doctor", active=True).first()
    if not doctor:
        raise HTTPException(503, "Clinic booking is temporarily unavailable.")
    # Prevent duplicate active requests for the same patient and time.
    duplicate = db.query(Appointment).filter(Appointment.clinic_id == clinic.id,
        Appointment.patient_id == patient.id, Appointment.scheduled_at == scheduled,
        Appointment.status.in_(["pending", "booked"])).first()
    if duplicate:
        return page(request, "public_booking_success.html", clinic=clinic, appointment=duplicate,
                    already_requested=True)
    appointment = Appointment(clinic_id=clinic.id, patient_id=patient.id, scheduled_at=scheduled,
        reason=reason.strip()[:250], notes="Public website booking request", status="pending", created_by=doctor.id)
    db.add(appointment); db.commit(); db.refresh(appointment)
    return page(request, "public_booking_success.html", clinic=clinic, appointment=appointment,
                already_requested=False)

@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request, db: Session = Depends(get_db)):
    if db.query(Clinic).first():
        return RedirectResponse("/login", status_code=303)
    return page(request, "setup.html", error=None)

@app.post("/setup")
def setup(request: Request,
          clinic_name: str = Form(...), doctor_name: str = Form(...),
          address: str = Form(""), phone: str = Form(""),
          mode: str = Form(...), username: str = Form(...),
          password: str = Form(...), receptionist_username: str = Form(""),
          receptionist_password: str = Form(""), db: Session = Depends(get_db)):
    if db.query(Clinic).first():
        raise HTTPException(403, "Clinic setup is already complete.")
    if len(password) < 8:
        return page(request, "setup.html", error="Password must be at least 8 characters.")
    if mode not in ("doctor", "doctor_reception"):
        raise HTTPException(400, "Invalid clinic mode.")
    if mode == "doctor_reception" and (not receptionist_username or len(receptionist_password) < 8):
        return page(request, "setup.html", error="For Doctor + Receptionist, enter receptionist username and password (minimum 8 characters).")
    if db.query(User).filter_by(username=username).first():
        return page(request, "setup.html", error="Username already exists.")
    clinic = Clinic(clinic_name=clinic_name.strip(), doctor_name=doctor_name.strip(),
                    address=address.strip(), phone=phone.strip(), mode=mode)
    db.add(clinic); db.flush()
    doctor = User(clinic_id=clinic.id, username=username.strip(),
                  password_hash=hash_password(password), role="doctor")
    db.add(doctor)
    if mode == "doctor_reception":
        if receptionist_username == username or db.query(User).filter_by(username=receptionist_username).first():
            db.rollback()
            return page(request, "setup.html", error="Receptionist username must be unique.")
        db.add(User(clinic_id=clinic.id, username=receptionist_username.strip(),
                    password_hash=hash_password(receptionist_password), role="receptionist"))
    db.commit()
    request.session["user"] = {"id": doctor.id, "role": "doctor"}
    return RedirectResponse("/dashboard", status_code=303)

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return page(request, "login.html", error=None)

@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter_by(username=username.strip(), active=True).first()
    if not user or not verify_password(password, user.password_hash):
        return page(request, "login.html", error="Invalid username or password.")
    request.session.clear()
    request.session["user"] = {"id": user.id, "role": user.role}
    return RedirectResponse("/dashboard", status_code=303)

@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    clinic = db.get(Clinic, user.clinic_id)
    today = date.today()
    visits = db.query(Visit).options(joinedload(Visit.patient)).filter(
        Visit.clinic_id == clinic.id, Visit.visit_date == today).order_by(Visit.serial_number.desc()).all()
    total = len(visits)
    todays_appointments = db.query(Appointment).options(joinedload(Appointment.patient)).filter(
        Appointment.clinic_id == clinic.id,
        func.date(Appointment.scheduled_at) == today.isoformat(),
        Appointment.status == "booked"
    ).order_by(Appointment.scheduled_at).limit(6).all()
    if user.role == "doctor" and clinic.mode == "doctor":
        return page(request, "dashboard_doctor.html", user=user, clinic=clinic, total=total, visits=visits[:6],
                     appointments=todays_appointments)
    if user.role == "receptionist":
        visits = sorted(visits, key=lambda v: v.serial_number)
        registered = db.query(Patient).filter(Patient.clinic_id == clinic.id,
            func.date(Patient.created_at) == today.isoformat()).count()
        waiting = sum(1 for v in visits if v.status == "waiting")
        completed = sum(1 for v in visits if v.status == "completed")
        return page(request, "dashboard_reception.html", user=user, clinic=clinic, total=total,
                    registered=registered, waiting=waiting, completed=completed, visits=visits,
                     appointments=todays_appointments)
    visits = sorted(visits, key=lambda v: v.serial_number)
    registered = db.query(Patient).filter(Patient.clinic_id == clinic.id,
        func.date(Patient.created_at) == today.isoformat()).count()
    waiting = sum(1 for v in visits if v.status == "waiting")
    completed = sum(1 for v in visits if v.status == "completed")
    return page(request, "dashboard_reception.html", user=user, clinic=clinic, total=total,
                registered=registered, waiting=waiting, completed=completed, visits=visits,
                     appointments=todays_appointments)

@app.get("/patients/new", response_class=HTMLResponse)
def patient_new(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    return page(request, "patient_form.html", user=user, error=None, patient=None)

@app.post("/patients/new")
def patient_create(request: Request, name: str = Form(...), age: str = Form(""),
                   gender: str = Form(""), mobile: str = Form(""), address: str = Form(""),
                   db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    try: age_value = int(age) if age.strip() else None
    except ValueError: age_value = None
    count = db.query(Patient).filter_by(clinic_id=user.clinic_id).count() + 1
    patient = Patient(clinic_id=user.clinic_id, patient_code=f"P{count:05d}",
        name=name.strip(), age_at_registration=age_value, gender=gender,
        mobile=mobile.strip(), address=address.strip())
    db.add(patient); db.commit(); db.refresh(patient)
    return RedirectResponse(f"/patients/{patient.id}?new_visit=1", status_code=303)

@app.get("/patients", response_class=HTMLResponse)
def patient_search(request: Request, q: str = "", db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    results = []
    if q.strip():
        term = f"%{q.strip()}%"
        results = db.query(Patient).filter(Patient.clinic_id == user.clinic_id,
            or_(Patient.name.ilike(term), Patient.mobile.ilike(term),
                Patient.patient_code.ilike(term), Patient.address.ilike(term))).order_by(Patient.name).limit(100).all()
    return page(request, "patients.html", user=user, q=q, results=results)

@app.get("/patients/{patient_id}", response_class=HTMLResponse)
def patient_detail(request: Request, patient_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    patient = db.query(Patient).filter_by(id=patient_id, clinic_id=user.clinic_id).first()
    if not patient: raise HTTPException(404, "Patient not found")
    visits = db.query(Visit).options(joinedload(Visit.prescription)).filter_by(
        patient_id=patient.id, clinic_id=user.clinic_id).order_by(Visit.visit_date.desc(), Visit.serial_number.desc()).all()
    return page(request, "patient_detail.html", user=user, patient=patient, visits=visits)

def create_token(db, clinic_id):
    today = date.today()
    counter = db.query(DailyTokenCounter).filter_by(clinic_id=clinic_id, token_date=today).with_for_update().first()
    if not counter:
        counter = DailyTokenCounter(clinic_id=clinic_id, token_date=today, last_number=0)
        db.add(counter); db.flush()
    counter.last_number += 1
    serial = counter.last_number
    return f"{today:%Y%m%d}{serial:03d}", serial


@app.get("/arrivals/new/{patient_id}")
def arrival_new(request: Request, patient_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    clinic = db.get(Clinic, user.clinic_id)
    if clinic.mode != "doctor_reception":
        raise HTTPException(403, "Arrival queue is available only in Doctor + Receptionist mode.")
    patient = db.query(Patient).filter_by(id=patient_id, clinic_id=user.clinic_id).first()
    if not patient: raise HTTPException(404, "Patient not found")
    token, serial = create_token(db, user.clinic_id)
    visit = Visit(clinic_id=user.clinic_id, patient_id=patient.id, token_number=token,
                  serial_number=serial, created_by=user.id, status="waiting")
    db.add(visit); db.flush()
    db.add(Prescription(visit_id=visit.id, symptoms="", medicines_text=""))
    db.commit()
    return RedirectResponse(f"/visits/{visit.id}", status_code=303)

def parse_follow_up_days(raw_value: str | None) -> int | None:
    value = (raw_value or "").strip()
    if not value:
        return None
    try:
        days = int(value)
    except ValueError:
        raise HTTPException(400, "Follow-up days must be a whole number.")
    if days < 0:
        raise HTTPException(400, "Follow-up days cannot be negative.")
    return days


@app.post("/visits/{visit_id}/prescription/autosave")
def prescription_autosave(request: Request, visit_id: int,
                          symptoms: str = Form(""), medicines_text: str = Form(""),
                          diagnosis: str = Form(""), advice: str = Form(""),
                          follow_up: str = Form(""), follow_up_days: str = Form(""),
                          db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user:
        raise HTTPException(401, "Please log in again.")
    if user.role != "doctor":
        raise HTTPException(403, "Only the doctor can edit prescriptions.")
    visit = db.query(Visit).filter_by(id=visit_id, clinic_id=user.clinic_id).first()
    if not visit:
        raise HTTPException(404, "Visit not found")
    rx = db.query(Prescription).filter_by(visit_id=visit.id).first()
    if not rx:
        rx = Prescription(visit_id=visit.id)
        db.add(rx)
    rx.symptoms = symptoms
    rx.medicines_text = medicines_text
    rx.diagnosis = diagnosis
    rx.advice = advice
    rx.follow_up = follow_up
    rx.follow_up_days = parse_follow_up_days(follow_up_days)
    db.commit()
    return {"saved": True, "message": "Prescription auto-saved"}


@app.post("/visits/{visit_id}/prescription")
def prescription_update(request: Request, visit_id: int,
                        symptoms: str = Form(""), medicines_text: str = Form(""),
                        diagnosis: str = Form(""), advice: str = Form(""),
                        follow_up: str = Form(""), follow_up_days: str = Form(""),
                        db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor":
        raise HTTPException(403, "Only the doctor can edit prescriptions.")
    visit = db.query(Visit).filter_by(id=visit_id, clinic_id=user.clinic_id).first()
    if not visit: raise HTTPException(404, "Visit not found")
    rx = db.query(Prescription).filter_by(visit_id=visit.id).first()
    if not rx:
        rx = Prescription(visit_id=visit.id)
        db.add(rx)
    rx.symptoms = symptoms
    rx.medicines_text = medicines_text
    rx.diagnosis = diagnosis
    rx.advice = advice
    rx.follow_up = follow_up
    rx.follow_up_days = parse_follow_up_days(follow_up_days)
    visit.status = "completed"
    db.commit()
    return RedirectResponse(f"/visits/{visit.id}", status_code=303)

@app.get("/visits/new/{patient_id}", response_class=HTMLResponse)
def visit_new(request: Request, patient_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    patient = db.query(Patient).filter_by(id=patient_id, clinic_id=user.clinic_id).first()
    if not patient: raise HTTPException(404, "Patient not found")
    clinic = db.get(Clinic, user.clinic_id)
    return page(request, "visit_form.html", user=user, patient=patient, clinic=clinic, error=None)

@app.post("/visits/new/{patient_id}")
def visit_create(request: Request, patient_id: int, symptoms: str = Form(""),
                 medicines_text: str = Form(""), diagnosis: str = Form(""),
                 advice: str = Form(""), follow_up: str = Form(""),
                 follow_up_days: str = Form(""), db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    patient = db.query(Patient).filter_by(id=patient_id, clinic_id=user.clinic_id).first()
    if not patient: raise HTTPException(404, "Patient not found")
    try:
        token, serial = create_token(db, user.clinic_id)
        visit = Visit(clinic_id=user.clinic_id, patient_id=patient.id, token_number=token,
                      serial_number=serial, created_by=user.id,
                      status="waiting" if db.get(Clinic, user.clinic_id).mode == "doctor_reception" else "completed")
        db.add(visit); db.flush()
        rx = Prescription(visit_id=visit.id, symptoms=symptoms, medicines_text=medicines_text,
                          diagnosis=diagnosis, advice=advice, follow_up=follow_up,
                          follow_up_days=parse_follow_up_days(follow_up_days))
        db.add(rx); db.commit()
    except Exception:
        db.rollback()
        raise
    return RedirectResponse(f"/visits/{visit.id}", status_code=303)

@app.get("/visits/{visit_id}", response_class=HTMLResponse)
def visit_detail(request: Request, visit_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    visit = db.query(Visit).options(joinedload(Visit.patient), joinedload(Visit.prescription)).filter_by(
        id=visit_id, clinic_id=user.clinic_id).first()
    if not visit: raise HTTPException(404, "Visit not found")
    return page(request, "visit_detail.html", user=user, visit=visit, clinic=db.get(Clinic, user.clinic_id))

@app.post("/visits/{visit_id}/status")
def update_status(request: Request, visit_id: int, status: str = Form(...), db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role not in ("doctor", "receptionist"): raise HTTPException(403)
    if status not in ("waiting", "in_consultation", "completed", "cancelled"): raise HTTPException(400)
    visit = db.query(Visit).filter_by(id=visit_id, clinic_id=user.clinic_id).first()
    if not visit: raise HTTPException(404)
    visit.status = status; db.commit()
    return RedirectResponse("/dashboard", status_code=303)

@app.get("/appointments", response_class=HTMLResponse)
def appointments_page(request: Request, day: str = "", patient_id: int | None = None, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    selected_day = date.fromisoformat(day) if day else date.today()
    rows = db.query(Appointment).options(joinedload(Appointment.patient)).filter(
        Appointment.clinic_id == user.clinic_id,
        func.date(Appointment.scheduled_at) == selected_day.isoformat()
    ).order_by(Appointment.scheduled_at).all()
    patients = db.query(Patient).filter_by(clinic_id=user.clinic_id).order_by(Patient.name).all()
    pending_rows = db.query(Appointment).options(joinedload(Appointment.patient)).filter(
        Appointment.clinic_id == user.clinic_id, Appointment.status == "pending").order_by(Appointment.scheduled_at).all()
    selected_patient = db.query(Patient).filter_by(id=patient_id, clinic_id=user.clinic_id).first() if patient_id else None
    return page(request, "appointments.html", user=user, rows=rows, pending_rows=pending_rows, patients=patients,
                selected_patient=selected_patient, selected_day=selected_day, error=None)

@app.post("/appointments")
def appointment_create(request: Request, patient_id: int = Form(...), scheduled_at: str = Form(...),
                       reason: str = Form(""), notes: str = Form(""), db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    patient = db.query(Patient).filter_by(id=patient_id, clinic_id=user.clinic_id).first()
    if not patient: raise HTTPException(404, "Patient not found")
    try:
        scheduled = datetime.fromisoformat(scheduled_at)
    except ValueError:
        raise HTTPException(400, "Invalid appointment date/time.")
    if scheduled < datetime.now() - timedelta(minutes=1):
        raise HTTPException(400, "Appointment cannot be scheduled in the past.")
    db.add(Appointment(clinic_id=user.clinic_id, patient_id=patient.id, scheduled_at=scheduled,
                       reason=reason.strip(), notes=notes.strip(), created_by=user.id))
    db.commit()
    return RedirectResponse(f"/appointments?day={scheduled.date().isoformat()}", status_code=303)

@app.post("/appointments/{appointment_id}/approve")
def appointment_approve(request: Request, appointment_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    appointment = db.query(Appointment).filter_by(id=appointment_id, clinic_id=user.clinic_id).first()
    if not appointment: raise HTTPException(404, "Appointment not found")
    if appointment.status != "pending":
        raise HTTPException(400, "Only pending requests can be approved.")
    conflict = db.query(Appointment).filter(Appointment.clinic_id == user.clinic_id,
        Appointment.scheduled_at == appointment.scheduled_at, Appointment.status == "booked",
        Appointment.id != appointment.id).first()
    if conflict:
        raise HTTPException(409, "This time already has a confirmed appointment. Reschedule the request first.")
    appointment.status = "booked"
    db.commit()
    return RedirectResponse(f"/appointments?day={appointment.scheduled_at.date().isoformat()}", status_code=303)

@app.post("/appointments/{appointment_id}/reject")
def appointment_reject(request: Request, appointment_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    appointment = db.query(Appointment).filter_by(id=appointment_id, clinic_id=user.clinic_id).first()
    if not appointment: raise HTTPException(404, "Appointment not found")
    if appointment.status != "pending":
        raise HTTPException(400, "Only pending requests can be rejected.")
    appointment.status = "rejected"
    db.commit()
    return RedirectResponse(f"/appointments?day={appointment.scheduled_at.date().isoformat()}", status_code=303)

@app.post("/appointments/{appointment_id}/status")
def appointment_status(request: Request, appointment_id: int, status: str = Form(...),
                       db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if status not in ("booked", "cancelled"):
        raise HTTPException(400, "Invalid appointment status.")
    appointment = db.query(Appointment).filter_by(id=appointment_id, clinic_id=user.clinic_id).first()
    if not appointment: raise HTTPException(404, "Appointment not found")
    if appointment.visit_id:
        raise HTTPException(400, "This appointment has already arrived.")
    appointment.status = status
    db.commit()
    return RedirectResponse(f"/appointments?day={appointment.scheduled_at.date().isoformat()}", status_code=303)

@app.post("/appointments/{appointment_id}/arrive")
def appointment_arrive(request: Request, appointment_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    appointment = db.query(Appointment).filter_by(id=appointment_id, clinic_id=user.clinic_id).first()
    if not appointment: raise HTTPException(404, "Appointment not found")
    if appointment.status != "booked" or appointment.visit_id:
        raise HTTPException(400, "Appointment is not available for arrival.")
    token, serial = create_token(db, user.clinic_id)
    clinic = db.get(Clinic, user.clinic_id)
    visit = Visit(clinic_id=user.clinic_id, patient_id=appointment.patient_id, token_number=token,
                  serial_number=serial, created_by=user.id,
                  status="waiting" if clinic.mode == "doctor_reception" else "completed")
    db.add(visit); db.flush()
    db.add(Prescription(visit_id=visit.id, symptoms="", medicines_text=""))
    appointment.status = "arrived"
    appointment.visit_id = visit.id
    db.commit()
    return RedirectResponse(f"/visits/{visit.id}", status_code=303)

@app.get("/follow-ups", response_class=HTMLResponse)
def followups_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    today = date.today()
    prescriptions = db.query(Prescription).join(Visit).options(
        joinedload(Prescription.visit).joinedload(Visit.patient)
    ).filter(Visit.clinic_id == user.clinic_id, Prescription.follow_up_days.is_not(None)).all()
    rows = []
    for rx in prescriptions:
        due_date = rx.visit.visit_date + timedelta(days=rx.follow_up_days or 0)
        if due_date <= today + timedelta(days=30):
            rows.append({"rx": rx, "visit": rx.visit, "due_date": due_date})
    rows.sort(key=lambda row: row["due_date"])
    return page(request, "followups.html", user=user, rows=rows, today=today)

@app.get("/follow-ups/{prescription_id}/whatsapp")
def followup_whatsapp(request: Request, prescription_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    rx = db.query(Prescription).join(Visit).filter(
        Prescription.id == prescription_id, Visit.clinic_id == user.clinic_id
    ).first()
    if not rx: raise HTTPException(404, "Follow-up not found")
    visit = db.query(Visit).options(joinedload(Visit.patient)).filter_by(id=rx.visit_id).first()
    phone = whatsapp_number(visit.patient.mobile)
    if len(phone) < 10: raise HTTPException(400, "Patient mobile number is missing or invalid.")
    clinic = db.get(Clinic, user.clinic_id)
    due_date = visit.visit_date + timedelta(days=rx.follow_up_days or 0)
    message = f"Hello {visit.patient.name}, this is a reminder from {clinic.clinic_name}. Your follow-up is due on {due_date.strftime('%d %B %Y')}. Please contact the clinic to schedule your visit. Care Today, Healthier Tomorrow."
    return RedirectResponse(f"https://wa.me/{phone}?text={quote(message)}", status_code=303)

@app.post("/queue/call-next")
def queue_call_next(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    clinic = db.get(Clinic, user.clinic_id)
    if clinic.mode != "doctor_reception":
        raise HTTPException(403, "Queue calling is available in Doctor + Receptionist mode.")
    next_visit = db.query(Visit).filter_by(
        clinic_id=user.clinic_id, visit_date=date.today(), status="waiting"
    ).order_by(Visit.serial_number.asc()).first()
    if next_visit:
        next_visit.status = "in_consultation"
        db.commit()
    return RedirectResponse("/dashboard", status_code=303)

@app.get("/prescription/{visit_id}.pdf")
def prescription_pdf(request: Request, visit_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    visit = db.query(Visit).options(joinedload(Visit.patient), joinedload(Visit.prescription)).filter_by(
        id=visit_id, clinic_id=user.clinic_id).first()
    if not visit: raise HTTPException(404)
    clinic = db.get(Clinic, user.clinic_id)
    rx = visit.prescription

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=42, leftMargin=42,
                            topMargin=34, bottomMargin=42, title=f"Prescription {visit.token_number}")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ClinicTitle", parent=styles["Title"], fontName="Helvetica-Bold",
                              fontSize=19, leading=23, textColor=colors.HexColor("#173B57"), alignment=TA_CENTER, spaceAfter=4))
    styles.add(ParagraphStyle(name="DoctorLine", parent=styles["Normal"], fontSize=9.5, leading=13,
                              alignment=TA_CENTER, textColor=colors.HexColor("#425466")))
    styles.add(ParagraphStyle(name="RxTitle", parent=styles["Heading2"], fontSize=14, leading=18,
                              textColor=colors.HexColor("#173B57"), spaceBefore=5, spaceAfter=8))
    styles.add(ParagraphStyle(name="SectionHead", parent=styles["Heading3"], fontSize=10, leading=13,
                              textColor=colors.HexColor("#176B87"), spaceBefore=9, spaceAfter=4))
    styles.add(ParagraphStyle(name="BodyTextClinic", parent=styles["BodyText"], fontSize=9.5, leading=14,
                              textColor=colors.HexColor("#202B36"), spaceAfter=2))
    styles.add(ParagraphStyle(name="SmallClinic", parent=styles["Normal"], fontSize=8, leading=11,
                              textColor=colors.HexColor("#64748B")))

    def para(value, style="BodyTextClinic"):
        safe = escape(str(value or "-")).replace("\n", "<br/>")
        return Paragraph(safe, styles[style])

    doctor_display = clinic.doctor_name.strip()
    if not doctor_display.lower().startswith("dr"):
        doctor_display = f"Dr. {doctor_display}"
    clinic_details = [Paragraph(escape(clinic.clinic_name), styles["ClinicTitle"]),
                      Paragraph(escape(doctor_display), styles["DoctorLine"])]
    if clinic.address:
        clinic_details.append(Paragraph(escape(clinic.address), styles["DoctorLine"]))
    if clinic.phone:
        clinic_details.append(Paragraph(f"Phone: {escape(clinic.phone)}", styles["DoctorLine"]))
    logo = RLImage(BytesIO(clinic.logo_data), width=48, height=48, kind="proportional") if clinic.logo_data else ""
    header = Table([[logo, clinic_details, ""]], colWidths=[58, 360, 58], hAlign="CENTER")
    header.setStyle(TableStyle([("VALIGN", (0,0), (-1,-1), "MIDDLE"),
                                ("ALIGN", (1,0), (1,0), "CENTER"),
                                ("LEFTPADDING", (0,0), (-1,-1), 2),
                                ("RIGHTPADDING", (0,0), (-1,-1), 2),
                                ("TOPPADDING", (0,0), (-1,-1), 2),
                                ("BOTTOMPADDING", (0,0), (-1,-1), 2)]))
    story = [header, Spacer(1, 10), HRFlowable(width="100%", thickness=1.2, color=colors.HexColor("#176B87")),
             Spacer(1, 8), Paragraph("PRESCRIPTION", styles["RxTitle"])]

    patient = visit.patient
    patient_rows = [
        [para("Patient Name", "SmallClinic"), para(patient.name), para("Patient ID", "SmallClinic"), para(patient.patient_code)],
        [para("Age / Gender", "SmallClinic"), para(f"{patient.age_at_registration or '-'} / {patient.gender or '-'}"), para("Mobile", "SmallClinic"), para(patient.mobile or "-")],
        [para("Visit Date", "SmallClinic"), para(visit.visit_date.strftime("%d-%m-%Y")), para("Token No.", "SmallClinic"), para(visit.token_number)],
    ]
    if patient.address:
        patient_rows.append([para("Address", "SmallClinic"), para(patient.address), "", ""])
    info = Table(patient_rows, colWidths=[75, 175, 65, 155], hAlign="LEFT")
    info.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,-1), colors.HexColor("#F3F7FA")),
        ("BOX", (0,0), (-1,-1), 0.5, colors.HexColor("#D7E1E8")),
        ("INNERGRID", (0,0), (-1,-1), 0.35, colors.HexColor("#D7E1E8")),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LEFTPADDING", (0,0), (-1,-1), 7), ("RIGHTPADDING", (0,0), (-1,-1), 7),
        ("TOPPADDING", (0,0), (-1,-1), 7), ("BOTTOMPADDING", (0,0), (-1,-1), 7),
    ]))
    if patient.address:
        info.setStyle(TableStyle([("SPAN", (1,3), (3,3))]))
    story += [info, Spacer(1, 12), Paragraph("Rx", styles["RxTitle"])]

    def add_section(title, content):
        if content and str(content).strip():
            story.append(KeepTogether([Paragraph(escape(title), styles["SectionHead"]), para(content)]))

    if rx:
        add_section("Chief Complaints / Symptoms", rx.symptoms)
        add_section("Diagnosis", rx.diagnosis)
        add_section("Medicines / Treatment", rx.medicines_text)
        add_section("Advice", rx.advice)
        add_section("Follow-up", rx.follow_up)
    else:
        story.append(para("Prescription details have not been entered yet."))

    story += [Spacer(1, 22), HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#CBD5E1")), Spacer(1, 8)]
    signature_items = []
    if clinic.signature_data:
        signature_items.append(RLImage(BytesIO(clinic.signature_data), width=125, height=42, kind="proportional"))
    signature_items.append(Paragraph(escape(doctor_display), styles["DoctorLine"]))
    signature_items.append(Paragraph("Authorized Signature", styles["SmallClinic"]))
    sign_table = Table([["", signature_items]], colWidths=[260, 210], hAlign="LEFT")
    sign_table.setStyle(TableStyle([("VALIGN", (0,0), (-1,-1), "BOTTOM"),
                                    ("ALIGN", (1,0), (1,0), "RIGHT"),
                                    ("LEFTPADDING", (0,0), (-1,-1), 2),
                                    ("RIGHTPADDING", (0,0), (-1,-1), 2)]))
    story += [sign_table, Spacer(1, 12),
              Paragraph("Please take medicines only as prescribed. Contact the clinic if symptoms worsen.", styles["SmallClinic"])]
    doc.build(story)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="prescription-{visit.token_number}.pdf"'})


def whatsapp_number(raw_number: str) -> str:
    digits = re.sub(r"\D", "", raw_number or "")
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = "91" + digits
    return digits


@app.get("/visits/{visit_id}/whatsapp")
def visit_whatsapp(request: Request, visit_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    visit = db.query(Visit).options(joinedload(Visit.patient), joinedload(Visit.prescription)).filter_by(
        id=visit_id, clinic_id=user.clinic_id).first()
    if not visit: raise HTTPException(404, "Visit not found")
    patient = visit.patient
    phone = whatsapp_number(patient.mobile)
    if len(phone) < 10:
        raise HTTPException(400, "Patient mobile number is missing or invalid. Update the patient profile first.")
    clinic = db.get(Clinic, user.clinic_id)
    doctor_display = clinic.doctor_name.strip()
    if not doctor_display.lower().startswith("dr"):
        doctor_display = f"Dr. {doctor_display}"

    whatsapp_mode = (clinic.whatsapp_mode or "token").strip().lower().replace(" ", "_")
    if whatsapp_mode in ("prescription", "full_prescription", "fullprescription"):
        rx = db.query(Prescription).filter_by(visit_id=visit.id).first()
        if not rx:
            raise HTTPException(400, "Prescription details are not saved yet. Enter the details first.")
        lines = [f"🏥 *{clinic.clinic_name}*", "", "*PRESCRIPTION DETAILS*", "",
                 f"Dear *{patient.name.upper()}*,", "Please find your visit details below:", "",
                 f"🎟️ *OPD Token:* {visit.token_number}",
                 f"📅 *Visit Date:* {visit.visit_date.strftime('%d %B %Y')}" ]
        for label, value in [("Chief Complaints / Symptoms", rx.symptoms), ("Diagnosis", rx.diagnosis),
                             ("Medicines / Treatment", rx.medicines_text), ("Advice", rx.advice),
                             ("Follow-up", rx.follow_up)]:
            if value and str(value).strip():
                lines.extend(["", f"*{label}:*", str(value).strip()])
        lines.extend(["", "Please keep this prescription for your medical records.",
                      "", "*Care Today, Healthier Tomorrow.*", "", "Warm regards,", f"*{doctor_display}*"])
        message = "\n".join(lines)
    else:
        message = "\n".join([
            f"🏥 *{clinic.clinic_name}*", "", f"Dear *{patient.name.upper()}*,", "",
            f"Thank you for visiting *{clinic.clinic_name}*. We hope your consultation was helpful.", "",
            "*Your visit details:*",
            f"👤 *Patient ID:* {patient.patient_code}",
            f"🎟️ *OPD Token:* {visit.token_number}",
            f"📅 *Visit Date:* {visit.visit_date.strftime('%d %B %Y')}", "",
            "Please save this message for your medical records. For future appointments or assistance, contact our clinic.", "",
            "*Care Today, Healthier Tomorrow.*", "", "Warm regards,", f"*{doctor_display}*"
        ])
    # Opens WhatsApp with a pre-filled message. The user must press Send in WhatsApp.
    return RedirectResponse(f"https://wa.me/{phone}?text={quote(message)}", status_code=303)

@app.get("/campaigns", response_class=HTMLResponse)
def campaigns_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403, "Only the doctor can manage WhatsApp campaigns.")
    clinic = db.get(Clinic, user.clinic_id)
    recipients = db.query(Patient).filter(Patient.clinic_id == clinic.id, Patient.mobile != "").count()
    total_patients = db.query(Patient).filter(Patient.clinic_id == clinic.id).count()
    drafts = db.query(WhatsAppCampaign).filter_by(clinic_id=clinic.id).order_by(WhatsAppCampaign.created_at.desc()).limit(20).all()
    return page(request, "campaigns.html", user=user, clinic=clinic, recipients=recipients,
                total_patients=total_patients, drafts=drafts, error=None, success=request.query_params.get("saved"))

@app.post("/campaigns")
async def campaign_save(request: Request, title: str = Form("Campaign"), message: str = Form(...),
                        campaign_image: UploadFile | None = File(None), db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403, "Only the doctor can manage WhatsApp campaigns.")
    message = message.strip()
    if not message:
        raise HTTPException(400, "Campaign message cannot be empty.")
    image_data, image_type = None, None
    if campaign_image and campaign_image.filename:
        if campaign_image.content_type not in ("image/png", "image/jpeg"):
            raise HTTPException(400, "Campaign image must be PNG or JPG.")
        image_data = await campaign_image.read()
        if len(image_data) > 5 * 1024 * 1024:
            raise HTTPException(400, "Campaign image must be 5 MB or smaller.")
        try:
            width, height = ImageReader(BytesIO(image_data)).getSize()
            if width > 5000 or height > 5000: raise ValueError()
        except Exception:
            raise HTTPException(400, "Please upload a valid PNG/JPG image (maximum 5000 x 5000 pixels).")
        image_type = campaign_image.content_type
    campaign = WhatsAppCampaign(clinic_id=user.clinic_id, created_by=user.id,
                                title=title.strip() or "Campaign", message=message,
                                image_data=image_data, image_mime_type=image_type, status="draft")
    db.add(campaign); db.commit()
    return RedirectResponse("/campaigns?saved=1", status_code=303)

@app.get("/campaigns/{campaign_id}/image")
def campaign_image(request: Request, campaign_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    campaign = db.query(WhatsAppCampaign).filter_by(id=campaign_id, clinic_id=user.clinic_id).first()
    if not campaign or not campaign.image_data: raise HTTPException(404, "Campaign image not found")
    return StreamingResponse(BytesIO(campaign.image_data), media_type=campaign.image_mime_type or "image/jpeg")

@app.get("/website-settings", response_class=HTMLResponse)
def website_settings_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403)
    clinic = db.get(Clinic, user.clinic_id)
    return page(request, "website_settings.html", user=user, clinic=clinic, saved=False)

@app.post("/website-settings")
def website_settings_save(request: Request, hero_title: str = Form(...), hero_subtitle: str = Form(""),
                          about_text: str = Form(""), doctor_qualification: str = Form(""),
                          doctor_specialization: str = Form(""), doctor_experience: str = Form(""),
                          services_text: str = Form(""), timings_text: str = Form(""),
                          db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403)
    clinic = db.get(Clinic, user.clinic_id)
    clinic.hero_title = hero_title.strip()[:200]
    clinic.hero_subtitle = hero_subtitle.strip()
    clinic.about_text = about_text.strip()
    clinic.doctor_qualification = doctor_qualification.strip()[:250]
    clinic.doctor_specialization = doctor_specialization.strip()[:200]
    clinic.doctor_experience = doctor_experience.strip()[:80]
    clinic.services_text = services_text.strip()
    clinic.timings_text = timings_text.strip()
    db.commit()
    return RedirectResponse("/website-settings?saved=1", status_code=303)

@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    clinic = db.get(Clinic, user.clinic_id)
    return page(request, "settings.html", user=user, clinic=clinic)

@app.post("/settings")
async def settings_save(request: Request, clinic_name: str = Form(...), doctor_name: str = Form(...),
                  address: str = Form(""), phone: str = Form(""), whatsapp_mode: str = Form("token"),
                  logo: UploadFile | None = File(None), doctor_signature: UploadFile | None = File(None),
                  db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403)
    clinic = db.get(Clinic, user.clinic_id)
    clinic.clinic_name = clinic_name.strip(); clinic.doctor_name = doctor_name.strip()
    clinic.address = address.strip(); clinic.phone = phone.strip()
    selected_mode = (whatsapp_mode or "token").strip().lower().replace(" ", "_")
    clinic.whatsapp_mode = "prescription" if selected_mode in ("prescription", "full_prescription", "fullprescription") else "token"

    async def read_branding_upload(upload: UploadFile | None, field_label: str):
        if not upload or not upload.filename:
            return None
        if upload.content_type not in ("image/png", "image/jpeg"):
            raise HTTPException(400, f"{field_label} must be a PNG or JPG image.")
        data = await upload.read()
        if not data:
            return None
        if len(data) > 2 * 1024 * 1024:
            raise HTTPException(400, f"{field_label} must be 2 MB or smaller.")
        try:
            width, height = ImageReader(BytesIO(data)).getSize()
            if width > 5000 or height > 5000:
                raise ValueError("Image dimensions are too large")
        except Exception:
            raise HTTPException(400, f"{field_label} must be a valid PNG or JPG image (maximum 5000 x 5000 pixels).")
        return data, upload.content_type

    logo_upload = await read_branding_upload(logo, "Clinic logo")
    signature_upload = await read_branding_upload(doctor_signature, "Doctor signature")
    if logo_upload:
        clinic.logo_data, clinic.logo_mime_type = logo_upload
    if signature_upload:
        clinic.signature_data, clinic.signature_mime_type = signature_upload
    db.commit()
    return RedirectResponse("/settings", status_code=303)

