# ai-appointment-mvp/backend/app/main.py
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Optional, Literal, Dict
from pathlib import Path
from datetime import datetime, date, time, timedelta
import json
import re

# --- YENİ: statik dosyalar ve index için ---
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse

# --- Gemini istemcisi (senin var olan kodun) ---
from app.services.gemini_client import ask_gemini_async, ask_gemini_plan_async, ask_gemini_chat_async

app = FastAPI(title="AI Appointment Backend", version="0.4")

# CORS (geliştirme için açık)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- FRONTEND / DOSYA YOLLARI ----------
FRONTEND_DIR = Path(__file__).resolve().parent / "web"   # statik frontend kökü
DATA_DIR = Path(__file__).resolve().parent / "data"
MENU_FILE = DATA_DIR / "menu.json"  # opsiyonel menü

# /static altında frontend dosyalarını yayınla
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

# Kök URL: index.html sun
@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if index_path.exists():
        return index_path.read_text(encoding="utf-8")
    return """
    <html><body>
      <h3>Frontend bulunamadı</h3>
      <p><code>backend/app/web/index.html</code> ekleyin ve JS/CSS dosyalarını <code>/static/</code> yolundan referans verin.</p>
    </body></html>
    """

# ===========================
# MODELLER
# ===========================
class DateRange(BaseModel):
    start: date
    end: date

class SuggestConstraints(BaseModel):
    patient_id: str = "demo-patient"
    desired_doctors: List[str] = Field(default_factory=list)   # "cardiology" / "dermatology" / "#D1" ...
    date_range: DateRange
    time_pref: Literal["morning", "afternoon", "any"] = "any"
    same_day: bool = True
    buffer_minutes: int = 10

class Appointment(BaseModel):
    doctor_id: str
    doctor_name: str
    specialty: str  # "cardiology" | "internal" | "dermatology"
    start: datetime
    end: datetime

class SuggestResponse(BaseModel):
    ok: bool
    reason: Optional[str] = None
    day: Optional[date] = None
    appointments: List[Appointment] = Field(default_factory=list)

class BookRequest(BaseModel):
    appointments: List[Appointment]

class BookResponse(BaseModel):
    ok: bool
    message: str

# YENİ MODEL
class ChatRequest(BaseModel):
    message: str
    history: Optional[List[Dict[str, str]]] = None # Konuşma geçmişi için ekledik

class ChatResponse(BaseModel):
    reply: str

class NLRequest(BaseModel):
    message: str
    patient_id: Optional[str] = "demo-patient"

class Doctor(BaseModel):
    id: str
    name: str
    specialty: str

class AgentResponse(BaseModel):
    reply: str
    appointments: Optional[List[Appointment]] = None

# ===========================
# DEMO DOKTOR VERİSİ & STATE
# ===========================
DOCTORS: List[Doctor] = [
    Doctor(id="D1", name="Dr. Selin Yılmaz", specialty="cardiology"),
    Doctor(id="D2", name="Dr. Kerem Aydın", specialty="internal"),
    Doctor(id="D3", name="Dr. Ece Demir", specialty="dermatology"),
]

BOOKED: Dict[str, set] = {doc.id: set() for doc in DOCTORS}           # rezerve edilen başlangıç datetimeleri
LAST_SUGGESTIONS: Dict[str, List[Appointment]] = {}                  # patient_id -> son öneri

# ===========================
# SLOT AYARLARI
# ===========================
APPT_MINUTES = 20
GRID_MINUTES = 10
WORK_MORNING = (time(9, 0), time(12, 0))
WORK_AFTERNOON = (time(13, 0), time(17, 0))

# ===========================
# YARDIMCI FONKSİYONLAR
# ===========================
# Doğru kısım
def summarize_appointments(day: Optional[date], appts: List[Appointment]) -> str:
    if not appts:
        return "Uygun randevu bulunamadı."
    head = f"{day.strftime('%d %b %Y')}: " if day else ""
    ...
    parts = [
        f"{a.start.strftime('%H:%M')} {a.doctor_name} ({a.specialty}) → {a.end.strftime('%H:%M')}"
        for a in appts
    ]
    return head + " | ".join(parts)

def is_weekday(d: date) -> bool:
    return d.weekday() < 5

def generate_day_slots(day: date, part: str) -> List[time]:
    parts = []
    if part in ("morning", "any"):
        parts.append(WORK_MORNING)
    if part in ("afternoon", "any"):
        parts.append(WORK_AFTERNOON)
    slots: List[time] = []
    for start_t, end_t in parts:
        t = datetime.combine(day, start_t)
        end_dt = datetime.combine(day, end_t)
        while t < end_dt:
            slots.append(t.time())
            t += timedelta(minutes=GRID_MINUTES)
    return slots

def is_free(doctor_id: str, dt: datetime) -> bool:
    return dt not in BOOKED.get(doctor_id, set())

def resolve_doctors(desired: List[str]) -> List[Doctor]:
    out: List[Doctor] = []
    for item in desired:
        if item.startswith("#"):
            did = item[1:]
            doc = next((d for d in DOCTORS if d.id == did), None)
            if doc:
                out.append(doc)
        else:
            doc = next((d for d in DOCTORS if d.specialty == item), None)
            if doc:
                out.append(doc)
    return out

def align_to_day_slot(dt: datetime, day: date, day_slots: List[time]) -> Optional[datetime]:
    for sl in day_slots:
        cand = datetime.combine(day, sl)
        if cand >= dt:
            return cand
    return None

def try_same_day(day: date, doctors: List[Doctor], time_pref: str, buffer_minutes: int) -> Optional[List[Appointment]]:
    if not is_weekday(day):
        return None
    day_slots = generate_day_slots(day, time_pref)
    if not day_slots:
        return None

    for start_idx in range(len(day_slots)):
        next_start = datetime.combine(day, day_slots[start_idx])
        appts: List[Appointment] = []
        ok = True

        for doc in doctors:
            t = align_to_day_slot(next_start, day, day_slots)
            placed = False
            while t is not None and t.date() == day:
                if is_free(doc.id, t):
                    appt = Appointment(
                        doctor_id=doc.id,
                        doctor_name=doc.name,
                        specialty=doc.specialty,
                        start=t,
                        end=t + timedelta(minutes=APPT_MINUTES),
                    )
                    appts.append(appt)
                    next_start = appt.end + timedelta(minutes=buffer_minutes)
                    placed = True
                    break
                else:
                    idx = day_slots.index(t.time())
                    t = datetime.combine(day, day_slots[idx + 1]) if idx + 1 < len(day_slots) else None
            if not placed:
                ok = False
                break
        if ok:
            return appts
    return None

def suggest_impl(req: SuggestConstraints) -> SuggestResponse:
    doctors = resolve_doctors(req.desired_doctors)
    if not doctors:
        return SuggestResponse(ok=False, reason="desired_doctors eşleşmedi (uzmanlık/id bulunamadı).")
    days = (req.date_range.end - req.date_range.start).days + 1
    for i in range(days):
        d = req.date_range.start + timedelta(days=i)
        appts = try_same_day(d, doctors, req.time_pref, req.buffer_minutes) if req.same_day else None
        if appts:
            return SuggestResponse(ok=True, day=d, appointments=appts)
    return SuggestResponse(ok=False, reason="Aralıkta uygun ardışık randevu bulunamadı.")

def parse_natural_language(tr_text: str) -> SuggestConstraints:
    text = tr_text.lower()
    if "sabah" in text and any(k in text for k in ["gelemem", "gelemiyorum", "uygun değil", "müsait değilim"]):
        time_pref = "afternoon"
    elif any(k in text for k in ["öğle", "öğlen", "öğleden sonra", "akşam"]):
        time_pref = "afternoon"
    elif "sabah" in text:
        time_pref = "morning"
    else:
        time_pref = "any"

    same_day = True
    if any(k in text for k in ["farklı gün", "iki gün"]):
        same_day = False
    if any(k in text for k in ["aynı gün", "tek gün", "ardışık", "ardı ardına"]):
        same_day = True

    spec_map = {
        "kardiyoloji": "cardiology",
        "kalp": "cardiology",
        "dermatoloji": "dermatology",
        "cildiye": "dermatology",
        "dahiliye": "internal",
        "iç hastalıkları": "internal",
    }
    desired: List[str] = []
    for k, v in spec_map.items():
        if k in text and v not in desired:
            desired.append(v)
    if not desired:
        desired = ["cardiology", "dermatology"]

    today = date.today()
    start_d = today
    end_d = today + timedelta(days=14)
    m = re.search(r"(?:ayın\s*)?(\d{1,2})", text)
    if m:
        try:
            day_num = int(m.group(1))
            anchor = date(today.year, today.month, day_num)
            start_d = anchor
            end_d = anchor + timedelta(days=10)
        except ValueError:
            pass

    return SuggestConstraints(
        patient_id="demo-patient",
        desired_doctors=desired,
        date_range={"start": start_d, "end": end_d},
        time_pref=time_pref,
        same_day=same_day,
        buffer_minutes=10,
    )

# ===========================
# ENDPOINT'LER
# ===========================
@app.get("/health")
def health():
    return {"ok": True, "service": "backend", "version": "0.4"}

@app.get("/doctors")
def list_doctors() -> List[Doctor]:
    return DOCTORS

@app.post("/debug/parse_nl")
def debug_parse_nl(body: NLRequest):
    req = parse_natural_language(body.message)
    return req.model_dump()

@app.post("/suggest_nl", response_model=SuggestResponse)
def suggest_nl(body: NLRequest):
    req = parse_natural_language(body.message)
    if body.patient_id:
        req.patient_id = body.patient_id
    return suggest_impl(req)

@app.get("/suggest")
def suggest_from_file():
    data_path = Path(__file__).resolve().parent / "data" / "prompt_test.json"
    if not data_path.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {data_path}")
    raw = data_path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        raise HTTPException(status_code=400, detail=f"File is empty: {data_path}")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"JSON parse error at char {e.pos}: {e.msg}")
    req = SuggestConstraints(**payload)
    return suggest_impl(req)

@app.post("/suggest", response_model=SuggestResponse)
def suggest_post(req: SuggestConstraints):
    return suggest_impl(req)

@app.post("/book", response_model=BookResponse)
def book(body: BookRequest):
    for appt in body.appointments:
        if not is_free(appt.doctor_id, appt.start):
            raise HTTPException(status_code=409, detail=f"Slot dolu: {appt.doctor_name} {appt.start.isoformat()}")
    for appt in body.appointments:
        BOOKED[appt.doctor_id].add(appt.start)
    return BookResponse(ok=True, message=f"{len(body.appointments)} randevu rezerve edildi.")

# --------- AGENT (LLM planlı) ----------
@app.post("/agent", response_model=AgentResponse)
async def agent(body: ChatRequest):
    prompt_path = Path(__file__).resolve().parent / "prompt.txt"
    system_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else (
        "Sen bir AI Sağlık Randevu Asistanısın. Türkçe konuş. Kısa ve net ol."
    )
    try:
        plan = await ask_gemini_plan_async(body.message, system_prompt)
    except Exception:
        return AgentResponse(reply="Şu an yardımcı olamıyorum, lütfen daha sonra tekrar deneyin.")

    action = str(plan.get("action", "answer")).lower()

    if action == "ask_user":
        q = plan.get("question") or "Hangi branş/doktor ve hangi zaman dilimini tercih edersiniz?"
        return AgentResponse(reply=q)

    elif action == "suggest":
        try:
            constraints = plan.get("constraints") or {}
            req = SuggestConstraints(**constraints)
        except Exception:
            req = parse_natural_language(body.message)

        resp = suggest_impl(req)
        if not resp.ok or not resp.appointments:
            return AgentResponse(reply="Maalesef belirtilen aralıkta ardışık randevu bulamadım.")

        pid = req.patient_id or "demo-patient"
        LAST_SUGGESTIONS[pid] = resp.appointments

        text = plan.get("final_reply") or (
            "Uygun bir öneri buldum: " + summarize_appointments(resp.day, resp.appointments) +
            ". Onaylıyorsanız 'onayla' diyebilirsiniz."
        )
        return AgentResponse(reply=text, appointments=resp.appointments)

    elif action == "book":
        appts_payload = plan.get("appointments")
        if appts_payload:
            appts = [Appointment(**a) for a in appts_payload]
        else:
            pid = (plan.get("constraints") or {}).get("patient_id", "demo-patient")
            appts = LAST_SUGGESTIONS.get(pid, [])
        if not appts:
            return AgentResponse(reply="Rezerve edilecek bir öneri bulamadım. Önce uygun randevuları önereyim mi?")
        try:
            book_resp = book(BookRequest(appointments=appts))
            return AgentResponse(reply=book_resp.message, appointments=appts)
        except HTTPException as e:
            return AgentResponse(reply=f"Rezervasyon hatası: {e.detail}")

    reply = plan.get("final_reply") or "Size nasıl yardımcı olabilirim?"
    return AgentResponse(reply=reply)

# --------- DÜZ SOHBET (frontend’in kullandığı basit uç) ----------
@app.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest):
    prompt_path = Path(__file__).resolve().parent / "prompt.txt"
    if not prompt_path.exists():
        return ChatResponse(reply="Sunucu yapılandırmasında hata: prompt.txt dosyası bulunamadı!")
    system_prompt = prompt_path.read_text(encoding="utf-8")
    try:
        answer = await ask_gemini_async(body.message, system_prompt)
        return ChatResponse(reply=answer)
    except Exception:
        return ChatResponse(reply="Üzgünüm, bir sunucu hatası oluştu. Lütfen daha sonra tekrar deneyin.")

# --------- FRONTEND’in beklediği basit API uçları ---------
# (JS’in fetch ettiği uçlar: /api/gemini/menu ve /api/gemini)

@app.get("/api/gemini/menu")
def get_menu():
    """
    Frontend'deki baloncuk menüsü için basit JSON.
    data/menu.json varsa ordan okur, yoksa boş liste döner.
    """
    if MENU_FILE.exists():
        try:
            return json.loads(MENU_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"HATA: menu.json okunamadı. Hata: {e}")
            return []
    return []

def is_late_request(message: str) -> bool:
    """
    Kullanıcı mesajında akşam veya geceye dair kelime kontrolü yapar.
    """
    message_lower = message.lower()
    return "akşam 6" in message_lower or "gece" in message_lower or "akşam 6'dan sonra" in message_lower or "akşam 9 " in message_lower 

def is_early_request(message: str) -> bool:
    """
    Kullanıcı mesajında sabah erkan saatlere dair kelime kontrolü yapar.
    """
    message_lower = message.lower()
    return "sabah 6" in message_lower or "sabah 9 dan önce" in message_lower or "sabah 7" in message_lower or "sabah 8" in message_lower or "sabah 6" in message_lower or "sabah 6" in message_lower

# KONUŞMA GEÇMİŞİ İÇİN GÜNCELLENMİŞ ENDPOINT
@app.post("/api/gemini", response_model=ChatResponse)
async def post_gemini(body: ChatRequest):

    if is_late_request(body.message):
        return ChatResponse(reply="Üzgünüm, şu anda akşam 6'dan sonraki saatler için randevu hizmeti sunamıyoruz. Lütfen mesai saatleri içinde tekrar deneyin.")
    
    if is_early_request(body.message):
        return ChatResponse(reply="Üzgünüm, su anda sabah 9'dan önceki saatler için randevu hizmeti sunmuyoruz. Lütfen mesai saatleri içinde tekrar deneyin.")
    
    prompt_path = Path(__file__).resolve().parent / "prompt.txt" # Tam yol
    system_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else (
        "Sen bir AI Sağlık Randevu Asistanısın. Türkçe, doğal ve yardımsever konuş."
    )
    try:
        # Konuşma geçmişi varsa çok turlu sohbet fonksiyonunu çağır
        if body.history:
            answer = await ask_gemini_chat_async(user_message=body.message, history=body.history, system_prompt=system_prompt)
        # Yoksa tek turlu sohbet fonksiyonunu çağır
        else:
            answer = await ask_gemini_async(user_message=body.message, system_prompt=system_prompt)
            
        return ChatResponse(reply=answer)
    except Exception as e:
        # HATAYI LOGLA (uvicorn konsolunda görünecek)
        print("[/api/gemini] ERROR:", repr(e))
        # Ortak hata yerine daha anlamlı mesaj döndür
        msg = str(e)
        if "GEMINI_API_KEY" in msg:
            return ChatResponse(reply="Sunucu yapılandırması eksik: GEMINI_API_KEY bulunamadı.")
        return ChatResponse(reply="Üzgünüm, bir hata oluştu. Lütfen tekrar deneyin.")

from app.core.config import settings

@app.get("/debug/env")
def debug_env():
    return {
        "gemini_enabled": settings.gemini_enabled,
        "model": settings.GEMINI_MODEL,
        # güvenlik: anahtarı göstermiyoruz
    }