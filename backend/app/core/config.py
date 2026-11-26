from pydantic_settings import BaseSettings
from typing import List


class Settings(BaseSettings):
  PROJECT_NAME: str = "Fashion Recommendation"
  BACKEND_CORS_ORIGINS: List[str] = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:6006",
    "http://127.0.0.1:6006",
    "http://0.0.0.0:6006",
    "http://172.17.0.4:3000",
    "http://172.17.0.4:6006",
  ]
  AUTH_COOKIE_SECURE: bool = False
  DATABASE_URL: str = "sqlite:///./fashion_recommendation.db"
  
  # 天气API配置
  OPENWEATHER_API_KEY: str = ""  # OpenWeatherMap KEY
  
  class Config:
    env_file = ".env"
    env_file_encoding = "utf-8"


settings = Settings()
