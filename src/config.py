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
PROCESSED_DIR = DATA_DIR / "processed"
OUTPUT_DIR = ROOT_DIR / "outputs"

# City configuration
CITY = "Chicago"
START_YEAR = 2022
END_YEAR = 2024
REFERENCE_STAY_NIGHTS = 3
REFERENCE_STAY_GUESTS = 2

# Task 1 `category` column: Chicago `primary_type` -> category. Based on the FBI NIBRS split into crimes
# against persons, property and society ("other"), except robbery (persons) and criminal trespass
# (property). Any type not listed here is classified as "other".
OFFENCE_CATEGORIES = {
    # Crimes against persons
    "BATTERY": "persons",
    "ASSAULT": "persons",
    "HOMICIDE": "persons",
    "CRIMINAL SEXUAL ASSAULT": "persons",
    "SEX OFFENSE": "persons",  # mostly criminal sexual abuse (NIBRS: fondling)
    "OFFENSE INVOLVING CHILDREN": "persons",  # mostly child abuse and endangerment
    "STALKING": "persons",
    "INTIMIDATION": "persons",
    "KIDNAPPING": "persons",
    "HUMAN TRAFFICKING": "persons",
    "ROBBERY": "persons",  # NIBRS counts robbery as property; here it is persons because force is used on a person
    # Crimes against property
    "THEFT": "property",
    "MOTOR VEHICLE THEFT": "property",
    "BURGLARY": "property",
    "CRIMINAL DAMAGE": "property",
    "DECEPTIVE PRACTICE": "property",  # fraud, forgery, identity theft
    "ARSON": "property",
    "CRIMINAL TRESPASS": "property",  # NIBRS counts trespass as a crime against society; here it is property
    # Other (NIBRS crimes against society, and uncategorised reports)
    "OTHER OFFENSE": "other",
    "WEAPONS VIOLATION": "other",
    "CONCEALED CARRY LICENSE VIOLATION": "other",
    "NARCOTICS": "other",
    "OTHER NARCOTIC VIOLATION": "other",
    "PUBLIC PEACE VIOLATION": "other",
    "INTERFERENCE WITH PUBLIC OFFICER": "other",
    "PROSTITUTION": "other",
    "LIQUOR LAW VIOLATION": "other",
    "GAMBLING": "other",
    "OBSCENITY": "other",
    "PUBLIC INDECENCY": "other",
    "NON-CRIMINAL": "other",
}

# API endpoints
SOCRATA_URL = (
    "https://data.cityofchicago.org/"
    "resource/ijzp-q8t2.json"
)

XOTELO_URL = "https://data.xotelo.com/api"
XOTELO_LOCATION_KEY = "g35805"
OVERPASS_URL = (
    "https://overpass-api.de/api/interpreter"
)

# Credentials
# Optional: Socrata SODA 2 queries work without auth; an app token only avoids throttling.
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
    PROCESSED_DIR,
    OUTPUT_DIR,
):
    directory.mkdir(parents=True, exist_ok=True)
