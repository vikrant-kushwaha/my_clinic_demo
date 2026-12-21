from datetime import date, datetime
from pathlib import Path
from fastapi import FastAPI, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import select, func, or_
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO

from .database import Base, engine, get_db
from .models import Clinic, User, Patient, Visit, Prescription, DailyTokenCounter, PrescriptionTemplate
from .security import add_session_middleware, hash_password, verify_password, current_user

Base.metadata.create_all(bind=engine)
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
    if not db.query(Clinic).first():
        return RedirectResponse("/setup", status_code=303)
    user = require_user(request, db)
    return RedirectResponse("/dashboard" if user else "/login", status_code=303)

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
    db.add(PrescriptionTemplate(clinic_id=clinic.id, name="Standard", footer="Please take medicines as directed."))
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
    if user.role == "doctor" and clinic.mode == "doctor":
        return page(request, "dashboard_doctor.html", user=user, clinic=clinic, total=total, visits=visits[:6])
    if user.role == "receptionist":
        registered = db.query(Patient).filter(Patient.clinic_id == clinic.id,
            func.date(Patient.created_at) == today.isoformat()).count()
        waiting = sum(1 for v in visits if v.status == "waiting")
        completed = sum(1 for v in visits if v.status == "completed")
        return page(request, "dashboard_reception.html", user=user, clinic=clinic, total=total,
                    registered=registered, waiting=waiting, completed=completed, visits=visits)
    registered = db.query(Patient).filter(Patient.clinic_id == clinic.id,
        func.date(Patient.created_at) == today.isoformat()).count()
    waiting = sum(1 for v in visits if v.status == "waiting")
    completed = sum(1 for v in visits if v.status == "completed")
    return page(request, "dashboard_reception.html", user=user, clinic=clinic, total=total,
                registered=registered, waiting=waiting, completed=completed, visits=visits)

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

@app.post("/visits/{visit_id}/prescription")
def prescription_update(request: Request, visit_id: int,
                        symptoms: str = Form(""), medicines_text: str = Form(""),
                        diagnosis: str = Form(""), advice: str = Form(""),
                        follow_up: str = Form(""), template_name: str = Form("Standard"),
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
    rx.template_name = template_name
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
    templates_list = db.query(PrescriptionTemplate).filter_by(clinic_id=clinic.id).all()
    return page(request, "visit_form.html", user=user, patient=patient, clinic=clinic,
                templates=templates_list, error=None)

@app.post("/visits/new/{patient_id}")
def visit_create(request: Request, patient_id: int, symptoms: str = Form(""),
                 medicines_text: str = Form(""), diagnosis: str = Form(""),
                 advice: str = Form(""), follow_up: str = Form(""),
                 template_name: str = Form("Standard"), db: Session = Depends(get_db)):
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
                          template_name=template_name)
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

@app.get("/templates", response_class=HTMLResponse)
def templates_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    rows = db.query(PrescriptionTemplate).filter_by(clinic_id=user.clinic_id).all()
    return page(request, "templates.html", user=user, rows=rows, error=None)

@app.post("/templates")
def add_template(request: Request, name: str = Form(...), footer: str = Form(""),
                 db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403)
    db.add(PrescriptionTemplate(clinic_id=user.clinic_id, name=name.strip(), footer=footer.strip()))
    db.commit()
    return RedirectResponse("/templates", status_code=303)

@app.get("/prescription/{visit_id}.pdf")
def prescription_pdf(request: Request, visit_id: int, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    visit = db.query(Visit).options(joinedload(Visit.patient), joinedload(Visit.prescription)).filter_by(
        id=visit_id, clinic_id=user.clinic_id).first()
    if not visit: raise HTTPException(404)
    clinic = db.get(Clinic, user.clinic_id)
    buf = BytesIO()
    p = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 55
    p.setFont("Helvetica-Bold", 18); p.drawCentredString(width/2, y, clinic.clinic_name[:70]); y -= 25
    p.setFont("Helvetica", 10); p.drawCentredString(width/2, y, f"Dr. {clinic.doctor_name}"[:100]); y -= 16
    p.drawCentredString(width/2, y, clinic.address[:110]); y -= 35
    p.setFont("Helvetica-Bold", 11); p.drawString(45, y, f"Patient: {visit.patient.name}"); p.drawString(330, y, f"Age: {visit.patient.age_at_registration or '-'}"); y -= 18
    p.setFont("Helvetica", 10); p.drawString(45, y, f"Date: {visit.visit_date}"); p.drawString(330, y, f"Token: {visit.token_number}"); y -= 30
    rx = visit.prescription
    def section(title, content):
        nonlocal y
        p.setFont("Helvetica-Bold", 11); p.drawString(45, y, title); y -= 16
        p.setFont("Helvetica", 10)
        for line in (content or "-").splitlines():
            if y < 65: p.showPage(); y = height - 55
            p.drawString(50, y, line[:105]); y -= 14
        y -= 12
    if rx:
        section("Symptoms / Complaints", rx.symptoms)
        section("Medicines", rx.medicines_text)
        section("Diagnosis", rx.diagnosis)
        section("Advice", rx.advice)
        section("Follow-up", rx.follow_up)
    p.setFont("Helvetica-Oblique", 9); p.drawString(45, 35, "This document records the doctor's entered prescription.")
    p.save(); buf.seek(0)
    return StreamingResponse(buf, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="prescription-{visit.token_number}.pdf"'})

@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    clinic = db.get(Clinic, user.clinic_id)
    return page(request, "settings.html", user=user, clinic=clinic)

@app.post("/settings")
def settings_save(request: Request, clinic_name: str = Form(...), doctor_name: str = Form(...),
                  address: str = Form(""), phone: str = Form(""), whatsapp_mode: str = Form("token"),
                  db: Session = Depends(get_db)):
    user = require_user(request, db)
    if not user: return RedirectResponse("/login", status_code=303)
    if user.role != "doctor": raise HTTPException(403)
    clinic = db.get(Clinic, user.clinic_id)
    clinic.clinic_name = clinic_name.strip(); clinic.doctor_name = doctor_name.strip()
    clinic.address = address.strip(); clinic.phone = phone.strip()
    clinic.whatsapp_mode = whatsapp_mode
    db.commit()
    return RedirectResponse("/settings", status_code=303)
