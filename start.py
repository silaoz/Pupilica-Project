import uvicorn
from pathlib import Path
import os

# Projenin kök dizinini belirle
PROJECT_ROOT = Path(__file__).parent.resolve()

def create_and_check_dirs():
    """Gerekli klasörlerin varlığını kontrol eder, yoksa oluşturur."""
    dirs_to_check = [
        PROJECT_ROOT / "web",
        PROJECT_ROOT / "data",
        PROJECT_ROOT / "app" / "core",
        PROJECT_ROOT / "app" / "services"
    ]
    for d in dirs_to_check:
        d.mkdir(exist_ok=True, parents=True)

    # .env dosyasını kontrol et
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        print("Uyarı: '.env' dosyası bulunamadı. Lütfen bir tane oluşturun.")
        print(f"Örnek içerik: GEMINI_API_KEY=\"AIza...\"")

def main():
    """Uygulamayı başlatır."""
    create_and_check_dirs()

    # Uvicorn'u programatik olarak başlat
    # "main:app", main.py dosyasındaki "app" değişkenini işaret eder
    # --host 0.0.0.0, dışarıdan erişime açmak için (isteğe bağlı)
    # --port 8000, uygulamanın çalışacağı port
    # --reload, kod değişikliği yapınca sunucuyu otomatik yeniden başlatır
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)

if __name__ == "__main__":
    main()