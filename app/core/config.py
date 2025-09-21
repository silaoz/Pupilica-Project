from pydantic import BaseModel
from dotenv import load_dotenv
import os

load_dotenv()  # .env'yi yükle

class Settings(BaseModel):
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()

    @property
    def gemini_enabled(self) -> bool:
        return bool(self.GEMINI_API_KEY)

settings = Settings()
