# ai-appointment-mvp/backend/app/services/gemini_client.py
import json
import re
from typing import Dict, Any, List
import httpx
from app.core.config import settings

def _gemini_url() -> str:
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.GEMINI_MODEL}:generateContent?key={settings.GEMINI_API_KEY}"
    )

async def ask_gemini_async(user_message: str, system_prompt: str) -> str:
    """
    Tek turlu: prompt.txt + kullanıcı mesajını Gemini'a gönderir, düz metin cevap döndürür.
    Menü/log yok; yalnızca yanıt.
    """
    if not settings.gemini_enabled:
        raise RuntimeError("GEMINI_API_KEY bulunamadı (.env).")

    url = _gemini_url()

    # C# tarafındaki kurguyla aynı:
    prompt = f"{system_prompt}\nKullanıcı: {user_message}\nCevabın:"

    payload = {"contents": [{"parts": [{"text": prompt}]}]}

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
        resp = await client.post(url, json=payload)
        if resp.status_code >= 400:
            # Basit fallback mesajı
            return "Üzgünüm bu konuda size yardımcı olamıyorum, lütfen sonra tekrar deneyin."
        try:
            return resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError):
            return "Üzgünüm, API'dan beklenmedik bir yanıt aldım."

def _extract_json_from_text(text: str) -> Dict[str, Any]:
    """
    LLM metninden güvenli biçimde JSON çek:
    - ```json ... ``` bloğunu çıkar
    - ya da ilk { ile eşleşen kapatan } arasında parse dene
    """
    if not text:
        raise ValueError("Boş yanıt")
    t = text.strip()

    # ```json ... ```
    m = re.search(r"```json\s*(.*?)\s*```", t, flags=re.DOTALL | re.IGNORECASE)
    if m:
        t = m.group(1).strip()

    # Düz metin içinde JSON gömülü geldiyse: ilk { ... } bloğunu yakala
    if not t.startswith("{"):
        m2 = re.search(r"\{.*\}", t, flags=re.DOTALL)
        if m2:
            t = m2.group(0).strip()

    # Son deneme
    return json.loads(t)

async def ask_gemini_plan_async(user_message: str, system_prompt: str) -> Dict[str, Any]:
    if not settings.gemini_enabled:
        raise RuntimeError("GEMINI_API_KEY bulunamadı (.env).")

    url = _gemini_url()

    schema_instructions = """
Sadece AŞAĞIDAKİ JSON nesnesini üret. Metin, açıklama, kod bloğu, markdown YOK.
ŞEMA:
{
  "action": "ask_user" | "suggest" | "book" | "answer",
  "question": "string",
  "constraints": {
    "patient_id": "string",
    "desired_doctors": ["cardiology","dermatology","internal"],
    "date_range": {"start":"YYYY-MM-DD","end":"YYYY-MM-DD"},
    "time_pref": "morning" | "afternoon" | "any",
    "same_day": true,
    "buffer_minutes": 10
  },
  "appointments": [
    {
      "doctor_id": "string",
      "doctor_name": "string",
      "specialty": "cardiology|dermatology|internal",
      "start": "YYYY-MM-DDTHH:MM:SS",
      "end":   "YYYY-MM-DDTHH:MM:SS"
    }
  ],
  "final_reply": "string"
}
Kurallar:
- JSON dışına tek bir karakter bile yazma.
- Belirsizse action="ask_user" ve 'question' doldur.
- Öneri için action="suggest" ve 'constraints'i doldur.
- Rezervasyon için action="book".
"""

    prompt = f"""{system_prompt}
    {schema_instructions}

    Kullanıcı: {user_message}
    JSON:"""

    payload = {"contents": [{"parts": [{"text": prompt}]}]}

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()

    # Metni çek
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        raise RuntimeError(f"Gemini yanıtında metin yok: {e}")

    # Sağlam parse
    try:
        return _extract_json_from_text(text)
    except Exception as e:
        raise RuntimeError(f"Gemini yanıtı JSON değil/bozuk: {e}\nRaw: {text[:500]}")


async def ask_gemini_chat_async(user_message: str, history: List[Dict[str, str]], system_prompt: str) -> str:
    """
    Çok turlu sohbet: 'history' şu formatta olmalı:
      [{"role":"user"|"assistant", "content":"..."}, ...]
    - system_prompt'u ilk içerik olarak ekleriz.
    - Gemini 'role' olarak 'user' ve 'model' bekler; 'assistant' -> 'model' map edilir.
    """
    if not settings.gemini_enabled:
        raise RuntimeError("GEMINI_API_KEY bulunamadı (.env).")

    url = _gemini_url()

    contents: List[Dict[str, Any]] = []

    # 1) Sistem yönergesini ilk "user" mesajı olarak veriyoruz (pratik ve güvenli yöntem)
    contents.append({"role": "user", "parts": [{"text": system_prompt}]})

    # 2) Geçmişi sırayla ekle
    for m in history:
        role = (m.get("role") or "user").lower()
        text = m.get("content") or ""
        mapped_role = "user" if role == "user" else "model"  # assistant->model
        contents.append({"role": mapped_role, "parts": [
            {"text": text}
        ]})

    # 3) En son kullanıcı mesajını ekle
    contents.append({"role": "user", "parts": [
            {"text": user_message}
        ]})

    payload = {"contents": contents}

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
        try:
            resp = await client.post(url, json=payload)
            resp.raise_for_status() # HTTP hatalarını yakala
            return resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        except httpx.HTTPStatusError as e:
            print(f"HTTP Hata: {e.response.status_code} - {e.response.text}")
            return "Üzgünüm, bir sunucu hatası oluştu."
        except (KeyError, IndexError) as e:
            print(f"JSON/Anahtar Hatası: {e}\nYanıt: {resp.text}")
            return "Üzgünüm, API'dan beklenmedik bir yanıt aldım."
        except Exception as e:
            return f"Üzgünüm, beklenmeyen bir hata oluştu: {e}"