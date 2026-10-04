"""Run every test keyless: no real model call can ever happen, so tests cost nothing."""
from app.config import settings

settings.gemini_api_key = ''
