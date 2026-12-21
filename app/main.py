from datetime import date, datetime
from pathlib import Path
from fastapi import FastAPI, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from urllib.parse import quote
import re
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import select, func, or_
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, KeepTogether
from xml.sax.saxutils import escape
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
    rx = visit.prescription

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=42, leftMargin=42,
                            topMargin=38, bottomMargin=48, title=f"Prescription {visit.token_number}")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ClinicTitle", parent=styles["Title"], fontName="Helvetica-Bold",
                              fontSize=19, leading=23, textColor=colors.HexColor("#173B57"), alignment=TA_CENTER, spaceAfter=4))
    styles.add(ParagraphStyle(name="DoctorLine", parent=styles["Normal"], fontSize=10, leading=14,
                              alignment=TA_CENTER, textColor=colors.HexColor("#425466")))
    styles.add(ParagraphStyle(name="RxTitle", parent=styles["Heading2"], fontSize=15, leading=18,
                              textColor=colors.HexColor("#173B57"), spaceBefore=5, spaceAfter=8))
    styles.add(ParagraphStyle(name="SectionHead", parent=styles["Heading3"], fontSize=10, leading=13,
                              textColor=colors.HexColor("#176B87"), spaceBefore=10, spaceAfter=4))
    styles.add(ParagraphStyle(name="BodyTextClinic", parent=styles["BodyText"], fontSize=9.5, leading=14,
                              textColor=colors.HexColor("#202B36"), spaceAfter=2))
    styles.add(ParagraphStyle(name="SmallClinic", parent=styles["Normal"], fontSize=8, leading=11,
                              textColor=colors.HexColor("#64748B")))

    def para(value, style="BodyTextClinic"):
        safe = escape(str(value or "-")).replace("\n", "<br/>")
        return Paragraph(safe, styles[style])

    story = [Paragraph(escape(clinic.clinic_name), styles["ClinicTitle"]),
             Paragraph(f"Dr. {escape(clinic.doctor_name)}", styles["DoctorLine"])]
    if clinic.address:
        story.append(Paragraph(escape(clinic.address), styles["DoctorLine"]))
    if clinic.phone:
        story.append(Paragraph(f"Phone: {escape(clinic.phone)}", styles["DoctorLine"]))
    story += [Spacer(1, 12), HRFlowable(width="100%", thickness=1.2, color=colors.HexColor("#176B87")),
              Spacer(1, 8), Paragraph("PRESCRIPTION", styles["RxTitle"])]

    patient = visit.patient
    patient_rows = [
        [para("Patient Name", "SmallClinic"), para(patient.name), para("Patient ID", "SmallClinic"), para(patient.patient_code)],
        [para("Age / Gender", "SmallClinic"), para(f"{patient.age_at_registration or '-'} / {patient.gender or '-'}"), para("Mobile", "SmallClinic"), para(patient.mobile or "-")],
        [para("Visit Date", "SmallClinic"), para(visit.visit_date.strftime("%d-%m-%Y")), para("Token No.", "SmallClinic"), para(visit.token_number)],
    ]
    if patient.address:
        patient_rows.append([para("Address", "SmallClinic"), Table([[para(patient.address)]], colWidths=[280]), "", ""])
    info = Table(patient_rows, colWidths=[75, 175, 65, 155], hAlign="LEFT")
    info.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,-1), colors.HexColor("#F3F7FA")),
        ("BOX", (0,0), (-1,-1), 0.5, colors.HexColor("#D7E1E8")),
        ("INNERGRID", (0,0), (-1,-1), 0.35, colors.HexColor("#D7E1E8")),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LEFTPADDING", (0,0), (-1,-1), 7), ("RIGHTPADDING", (0,0), (-1,-1), 7),
        ("TOPPADDING", (0,0), (-1,-1), 7), ("BOTTOMPADDING", (0,0), (-1,-1), 7),
        ("SPAN", (1,3), (3,3)) if len(patient_rows) > 3 else ("LEFTPADDING", (0,0), (-1,-1), 7),
    ]))
    story += [info, Spacer(1, 12)]

    def add_section(title, content):
        if content and content.strip():
            story.append(KeepTogether([Paragraph(escape(title), styles["SectionHead"]), para(content)]))

    story.append(Paragraph("Rx", styles["RxTitle"]))
    if rx:
        add_section("Chief Complaints / Symptoms", rx.symptoms)
        add_section("Diagnosis", rx.diagnosis)
        add_section("Medicines / Treatment", rx.medicines_text)
        add_section("Advice", rx.advice)
        add_section("Follow-up", rx.follow_up)
    else:
        story.append(para("Prescription details have not been entered yet."))

    story += [Spacer(1, 28), HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#CBD5E1")),
              Spacer(1, 8)]
    signature = Table([[para("Patient / Attendant Signature", "SmallClinic"),
                        para("Doctor's Signature", "SmallClinic")], ["", "____________________________"]],
                      colWidths=[270, 200], rowHeights=[18, 30])
    signature.setStyle(TableStyle([("VALIGN", (0,0), (-1,-1), "BOTTOM"),
                                   ("ALIGN", (1,0), (1,-1), "RIGHT")]))
    story += [signature, Spacer(1, 14),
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
    if clinic.whatsapp_mode == "prescription":
        rx = visit.prescription
        if not rx or not any([rx.symptoms, rx.medicines_text, rx.diagnosis, rx.advice, rx.follow_up]):
            raise HTTPException(400, "Save the prescription before sharing it on WhatsApp.")
        lines = [f"Prescription - {clinic.clinic_name}", f"Patient: {patient.name}",
                 f"Date: {visit.visit_date.strftime('%d-%m-%Y')}", f"Token: {visit.token_number}"]
        for label, value in [("Symptoms", rx.symptoms), ("Diagnosis", rx.diagnosis),
                             ("Medicines", rx.medicines_text), ("Advice", rx.advice),
                             ("Follow-up", rx.follow_up)]:
            if value and value.strip(): lines.append(f"\n{label}:\n{value.strip()}")
        lines.append(f"\nDr. {clinic.doctor_name} | {clinic.phone}")
        message = "\n".join(lines)
    else:
        message = (f"{clinic.clinic_name}\nHello {patient.name}, your OPD token number is "
                   f"{visit.token_number} for {visit.visit_date.strftime('%d-%m-%Y')}. "
                   f"Please wait for your turn. - Dr. {clinic.doctor_name}")
    # Opens WhatsApp with a pre-filled message. The user must press Send in WhatsApp.
    return RedirectResponse(f"https://wa.me/{phone}?text={quote(message)}", status_code=303)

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
