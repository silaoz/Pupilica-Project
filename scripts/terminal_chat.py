# ai-appointment-mvp/backend/scripts/terminal_chat.py

import argparse
import asyncio
from pathlib import Path

from dotenv import load_dotenv, find_dotenv
load_dotenv(find_dotenv())  # .env (GEMINI_API_KEY, GEMINI_MODEL)

# --- Proje importları ---
import re
from datetime import date, timedelta
from fastapi import HTTPException

from app.services.gemini_client import (
    ask_gemini_chat_async,   # doğal sohbet (çok turlu)
    ask_gemini_plan_async,   # plan JSON (yalnızca bazı yerlerde nazikleştirme için)
)

from main import (
    Appointment, BookRequest, SuggestConstraints,
    suggest_impl, parse_natural_language, summarize_appointments,
    DOCTORS,  # isim yakalama için
)

# =========================================================
# Yardımcılar: metinden niyet/slot çıkarma
# =========================================================
SPEC_MAP = {
    "kardiyoloji": "cardiology", "kalp": "cardiology",
    "dermatoloji": "dermatology", "cildiye": "dermatology",
    "dahiliye": "internal", "iç hastalıkları": "internal",
}

INTENT_PAT = re.compile(
    r"(randevu|rezervasyon|onayla|ayı?n\s*\d{1,2}|bugün|yarın|öğleden sonra|sabah|akşam|"
    r"kardiyoloji|dermatoloji|dahiliye|iç hastalıkları|kalp|cildiye|selin yılmaz|ece demir|kerem aydın)",
    re.IGNORECASE | re.UNICODE
)

def _norm(s: str) -> str:
    return (s or "").lower()

def extract_day(text: str, today: date | None = None) -> date | None:
    today = today or date.today()
    t = _norm(text)
    m = re.search(r"(?:ayın\s*)?(\d{1,2})", t)
    if m:
        d = int(m.group(1))
        try:
            return date(today.year, today.month, d)
        except Exception:
            return None
    if "bugün" in t:
        return today
    if "yarın" in t:
        return today + timedelta(days=1)
    return None

def find_doctors_by_name(text: str):
    """
    Mesajdaki doktor isimlerini (Dr. Selin Yılmaz, Dr. Ece Demir ...) yakala.
    Sıralamayı metindeki geçiş sırasına göre koru. Çıktı: ['#D1', '#D3', ...]
    """
    t = _norm(text)
    hits = []
    for d in DOCTORS:
        name = _norm(d.name).replace("dr. ", "").strip()
        pos = t.find(name)
        if pos >= 0:
            hits.append((pos, f"#{d.id}"))
    hits.sort(key=lambda x: x[0])
    return [h[1] for h in hits]

def extract_slots(msg: str) -> dict:
    t = _norm(msg)
    slots: dict = {}

    # 1) doktor isimleri (öncelikli)
    doc_ids = find_doctors_by_name(t)  # ['#D1', '#D3', ...]
    desired = list(doc_ids)

    # 2) branş(lar)
    for k, v in SPEC_MAP.items():
        if k in t and v not in desired:
            desired.append(v)

    if desired:
        slots["desired_doctors"] = desired
        # iki farklı doktor/branş varsa otomatik aynı gün iste
        uniq = []
        for x in desired:
            if x not in uniq:
                uniq.append(x)
        if len(uniq) >= 2:
            slots["same_day"] = True

    # 3) saat tercihi
    if "sabah" in t:
        slots["time_pref"] = "morning"
    elif any(w in t for w in ["öğle", "öğlen", "öğleden sonra", "akşam"]):
        slots["time_pref"] = "afternoon"

    # 4) aynı gün / farklı gün vurguları
    if any(w in t for w in ["aynı gün", "ardışık", "ardı ardına", "tek gün"]):
        slots["same_day"] = True
    if any(w in t for w in ["farklı gün", "iki gün"]):
        slots["same_day"] = False

    # 5) gün
    d = extract_day(t)
    if d:
        slots["day"] = d

    return slots

def should_call_planner(msg: str) -> bool:
    return bool(INTENT_PAT.search(msg or ""))

def next_missing_question(slots: dict) -> str | None:
    if not slots.get("desired_doctors"):
        return "Hangi branşta veya hangi doktorla randevu istersiniz? (örn. kardiyoloji / Dr. Selin Yılmaz)"
    if not slots.get("day"):
        return "Hangi gün uygunsunuz? (ör. ayın 15’i, bugün, yarın)"
    if not slots.get("time_pref"):
        return "Gün içinde hangi saatleri tercih edersiniz? (sabah / öğleden sonra)"
    return None

def merge_slots(existing: dict, new: dict) -> dict:
    """
    Slotları birleştir: desired_doctors union, diğerleri (day, time_pref, same_day) yalnızca geldiyse güncelle.
    'yalnızca' veya 'sadece' geçerse override davranışını istersen burada ekleyebilirsin.
    """
    out = dict(existing or {})
    if "desired_doctors" in new:
        old = out.get("desired_doctors", [])
        merged = list(old)
        for x in new["desired_doctors"]:
            if x not in merged:
                merged.append(x)
        out["desired_doctors"] = merged
        # iki ve fazlaysa, explicit bir "same_day": false yoksa True kalsın
        if len(merged) >= 2 and "same_day" not in out and "same_day" not in new:
            out["same_day"] = True
    # bayraklar
    if "same_day" in new:
        out["same_day"] = bool(new["same_day"])
    if "time_pref" in new:
        out["time_pref"] = new["time_pref"]
    if "day" in new:
        out["day"] = new["day"]
    return out

# =========================================================
# Yazdırma
# =========================================================
def print_appointments(data: dict):
    appts = data.get("appointments") or []
    if not appts:
        return
    label = data.get("label", "Önerilen randevular")
    print(f"\n{label}:")
    for a in appts:
        doctor = a.get("doctor_name")
        spec   = a.get("specialty")
        start  = a.get("start")
        end    = a.get("end")
        print(f" - {start} {doctor} ({spec}) → {end}")
    print()

# =========================================================
# Direct (yalnızca sohbet)
# =========================================================
async def chat_direct(history: list, message: str) -> dict:
    prompt_path = Path(__file__).resolve().parents[1] / "app" / "prompt.txt"
    if prompt_path.exists():
        system_prompt = prompt_path.read_text(encoding="utf-8")
    else:
        system_prompt = (
            "Sen bir AI Sağlık Randevu Asistanısın. Türkçe, doğal ve yardımsever konuş. "
            "Konu dışına taşmadan kısa ve samimi yanıt ver."
        )
    reply = await ask_gemini_chat_async(history + [{"role": "user", "content": message}], system_prompt)
    return {"reply": reply}

# =========================================================
# Agent-local (sohbet + slot doldurma + gerçek rezervasyon)
# =========================================================
async def agent_local(state: dict, message: str) -> dict:
    msg = (message or "").strip()
    msg_norm = msg.lower()
    slots = state.setdefault("slots", {})  # desired_doctors, day, time_pref, same_day

    # --- Hızlı komutlar ---
    if msg_norm in {"sıfırla", "reset"}:
        state.clear()
        return {"reply": "Sohbet sıfırlandı. Yeni bir randevu isteği girebilirsiniz."}

    if msg_norm in {"detayları göster", "öneriyi göster", "önerileri göster"}:
        last_appts = state.get("last_appts") or []
        if not last_appts:
            return {"reply": "Şu anda gösterilecek aktif bir öneri yok."}
        day = last_appts[0].start.date()
        return {
            "reply": "Mevcut öneri: " + summarize_appointments(day, last_appts),
            "appointments": [a.model_dump() for a in last_appts],
            "label": "Mevcut öneri",
        }

    if msg_norm in {"randevularım", "rezervasyonlarım"}:
        booked = state.get("booked") or []
        if not booked:
            return {"reply": "Henüz bir rezervasyonunuz yok."}
        return {
            "reply": f"{len(booked)} rezervasyonunuz var.",
            "appointments": [a.model_dump() for a in booked],
            "label": "Rezervasyonlarınız",
        }

    if msg_norm in {"onayla", "rezervasyon yap", "rezerve et", "ayır", "rezervasyon et"}:
        appts = state.get("last_appts") or []
        if not appts:
            return {"reply": "Rezerve edilecek öneri bulunamadı. Önce uygun bir öneri çıkarayım mı?"}
        try:
            from main import book as book_fn
            resp = book_fn(BookRequest(appointments=appts))
            # Başarı: son öneriyi sıfırla, booked'a ekle, slotları temizle
            state["last_appts"] = []
            state.setdefault("booked", []).extend(appts)
            state["slots"] = {}
            return {"reply": f"{resp.message} (Detay için 'randevularım' yazabilirsiniz.)"}
        except HTTPException as e:
            return {"reply": f"Rezervasyon hatası: {e.detail}"}

    # --- Randevu niyeti var mı? ---
    if should_call_planner(msg):
        # 1) yeni slotları çıkar ve mevcutla BİRLEŞTİR (override değil!)
        new_slots = extract_slots(msg)
        slots = merge_slots(slots, new_slots)
        state["slots"] = slots  # persist

        # 2) eksik alan varsa kısa soru sor
        q = next_missing_question(slots)
        if q:
            # nazik soru için LLM’den bir cümle üret (opsiyonel, erişilemezse direkt q)
            prompt_path = Path(__file__).resolve().parents[1] / "app" / "prompt.txt"
            system_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else \
                "Kısa, net ve nazik Türkçe sorular üret."
            try:
                history = state.setdefault("history", [])
                reply = await ask_gemini_chat_async(
                    history + [{"role": "user", "content": f"Şu soruyu daha doğal sor: {q}"}],
                    system_prompt
                )
                return {"reply": (reply.strip() or q)}
            except Exception:
                return {"reply": q}

        # 3) gerekli alanlar tamam → öneri üret
        day = slots["day"]
        dr = {"start": day, "end": day}  # MVP: tek gün
        req = SuggestConstraints(
            patient_id="demo-patient",
            desired_doctors=slots["desired_doctors"],  # örn ['#D1', '#D3'] ya da ['cardiology','dermatology']
            date_range=dr,
            time_pref=slots.get("time_pref", "any"),
            same_day=slots.get("same_day", len(slots.get("desired_doctors", [])) >= 2),
            buffer_minutes=10,
        )
        resp = suggest_impl(req)
        if not (resp.ok and resp.appointments):
            return {"reply": "Maalesef belirtilen ölçütlerde ardışık randevu bulamadım. Başka bir gün/saat deneyelim mi?"}

        state["last_appts"] = resp.appointments
        text = "Şunları buldum: " + summarize_appointments(resp.day, resp.appointments) + \
               ". Onaylıyorsanız 'onayla' yazabilirsiniz."
        return {
            "reply": text,
            "appointments": [a.model_dump() for a in resp.appointments],
            "label": "Önerilen randevular",
        }

    # --- Niyet yoksa: doğal sohbet (LLM) ---
    prompt_path = Path(__file__).resolve().parents[1] / "app" / "prompt.txt"
    system_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else \
        ("Sen bir AI Sağlık Randevu Asistanısın. Türkçe, doğal ve yardımsever konuş. "
         "Konu dışına çıkma ama kullanıcı gündelik bir şey sorarsa kısa ve samimi yanıt ver.")
    hist = state.setdefault("history", [])
    reply = await ask_gemini_chat_async(hist + [{"role": "user", "content": msg}], system_prompt)
    hist.extend([{"role": "user", "content": msg}, {"role": "assistant", "content": reply}])
    return {"reply": reply}

# =========================================================
# REPL döngüsü
# =========================================================
async def repl(mode: str):
    print(f"[REPL] Mod: {mode}  (çıkış: Ctrl+C ya da boş mesaj)")
    history: list[dict[str, str]] = []  # direct mod için
    state: dict = {}                    # agent-local için

    while True:
        try:
            msg = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return
        if not msg:
            print("Bye!")
            return

        try:
            if mode == "direct":
                data = await chat_direct(history, msg)
                reply = data.get("reply", "")
                print(f"AI: {reply}")
                history.append({"role": "user", "content": msg})
                history.append({"role": "assistant", "content": reply})
            else:
                data = await agent_local(state, msg)
                print(f"AI: {data.get('reply','')}")
                print_appointments(data)
        except Exception as e:
            print(f"AI: Hata: {e}")

def main():
    p = argparse.ArgumentParser(description="VS Code Terminal Chat (sunucusuz)")
    p.add_argument("--mode", choices=["agent-local", "direct"], default="agent-local",
                   help="agent-local: sohbet + slot doldurma + öner & onayla ile GERÇEK rezervasyon | direct: sadece sohbet")
    args = p.parse_args()
    asyncio.run(repl(args.mode))

if __name__ == "__main__":
    main()
