from datetime import datetime, date
from sqlalchemy import String, Integer, Date, DateTime, Text, Boolean, ForeignKey, UniqueConstraint, LargeBinary
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .database import Base

class Clinic(Base):
    __tablename__ = "clinics"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_name: Mapped[str] = mapped_column(String(160))
    doctor_name: Mapped[str] = mapped_column(String(160))
    address: Mapped[str] = mapped_column(Text, default="")
    phone: Mapped[str] = mapped_column(String(30), default="")
    mode: Mapped[str] = mapped_column(String(40), default="doctor")
    whatsapp_mode: Mapped[str] = mapped_column(String(30), default="token")
    logo_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    logo_mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    signature_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    signature_mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    about_text: Mapped[str] = mapped_column(Text, default="")
    hero_title: Mapped[str] = mapped_column(String(200), default="Your Health, Our Priority")
    hero_subtitle: Mapped[str] = mapped_column(Text, default="Personalized care for you and your family.")
    doctor_qualification: Mapped[str] = mapped_column(String(250), default="")
    doctor_specialization: Mapped[str] = mapped_column(String(200), default="")
    doctor_experience: Mapped[str] = mapped_column(String(80), default="")
    services_text: Mapped[str] = mapped_column(Text, default="Consultation\nGeneral Healthcare")
    timings_text: Mapped[str] = mapped_column(Text, default="Monday - Saturday: 10:00 AM - 6:00 PM")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), index=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(30), default="doctor")
    active: Mapped[bool] = mapped_column(Boolean, default=True)

class Patient(Base):
    __tablename__ = "patients"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), index=True)
    patient_code: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    dob: Mapped[date | None] = mapped_column(Date, nullable=True)
    age_at_registration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gender: Mapped[str] = mapped_column(String(30), default="")
    mobile: Mapped[str] = mapped_column(String(30), default="", index=True)
    address: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    visits = relationship("Visit", back_populates="patient", cascade="all, delete-orphan")

class DailyTokenCounter(Base):
    __tablename__ = "daily_token_counters"
    __table_args__ = (UniqueConstraint("clinic_id", "token_date", name="uq_clinic_token_date"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"))
    token_date: Mapped[date] = mapped_column(Date)
    last_number: Mapped[int] = mapped_column(Integer, default=0)

class Visit(Base):
    __tablename__ = "visits"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    visit_date: Mapped[date] = mapped_column(Date, default=date.today, index=True)
    token_number: Mapped[str] = mapped_column(String(30), index=True)
    serial_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="waiting")
    arrival_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    patient = relationship("Patient", back_populates="visits")
    prescription = relationship("Prescription", back_populates="visit", uselist=False, cascade="all, delete-orphan")

class Prescription(Base):
    __tablename__ = "visit_prescriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id"), unique=True)
    symptoms: Mapped[str] = mapped_column(Text, default="")
    medicines_text: Mapped[str] = mapped_column(Text, default="")
    diagnosis: Mapped[str] = mapped_column(Text, default="")
    advice: Mapped[str] = mapped_column(Text, default="")
    follow_up: Mapped[str] = mapped_column(String(120), default="")
    # Retained for compatibility with existing databases; no longer shown in the UI.
    template_name: Mapped[str] = mapped_column(String(100), default="default", nullable=False)
    follow_up_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    visit = relationship("Visit", back_populates="prescription")

class PrescriptionTemplate(Base):
    __tablename__ = "prescription_templates"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    footer: Mapped[str] = mapped_column(Text, default="")


class WhatsAppCampaign(Base):
    __tablename__ = "whatsapp_campaigns"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(160), default="Campaign")
    message: Mapped[str] = mapped_column(Text)
    image_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    image_mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Appointment(Base):
    __tablename__ = "appointments"
    id: Mapped[int] = mapped_column(primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    reason: Mapped[str] = mapped_column(String(250), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="booked", index=True)
    visit_id: Mapped[int | None] = mapped_column(ForeignKey("visits.id"), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    patient = relationship("Patient")
    visit = relationship("Visit")
