"""Shared project paths and configuration."""

import os
from pathlib import Path
from dotenv import load_dotenv

# Project paths
ROOT_DIR = Path(__file__).resolve().parents[1]

load_dotenv(ROOT_DIR / ".env")

DATA_DIR = ROOT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
REFERENCE_DIR = DATA_DIR / "reference"
CACHE_DIR = DATA_DIR / "cache"
OUTPUT_DIR = ROOT_DIR / "outputs"

# City configuration
CITY = "Chicago"
START_YEAR = 2022
END_YEAR = 2024

# API endpoints
SOCRATA_URL = (
    "https://data.cityofchicago.org/"
    "resource/ijzp-q8t2.json"
)

XOTELO_URL = "https://data.xotelo.com/api"
OVERPASS_URL = (
    "https://overpass-api.de/api/interpreter"
)

# Credentials
SOCRATA_APP_TOKEN = os.getenv("SOCRATA_APP_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

GROQ_MODEL = os.getenv(
    "GROQ_MODEL",
    "openai/gpt-oss-120b"
)

OLLAMA_BASE_URL = os.getenv(
    "OLLAMA_BASE_URL",
    "http://localhost:11434"
)

# Shared data files
INCIDENT_TABLE = OUTPUT_DIR / "neighbourhood_month.parquet"

COMMUNITY_AREAS = (
    REFERENCE_DIR / "community_areas.geojson"
)

TEMPERATURE_FILE = (
    REFERENCE_DIR / "city_temperature.csv"
)

# Ensure required directories exist
for directory in (
    RAW_DIR,
    REFERENCE_DIR,
    CACHE_DIR,
    OUTPUT_DIR,
):
    directory.mkdir(parents=True, exist_ok=True)
