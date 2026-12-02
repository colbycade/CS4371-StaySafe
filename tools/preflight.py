"""Preflight checks for the SafeStay submission and live demo.

`./preflight` in the project root is the interface: it runs this module and renders its Markdown with gum.

    python -m tools.preflight env|demo [--fresh]           a report section as Markdown (--fresh: probe again)
    python -m tools.preflight data|outputs|submission       a report section as Markdown
    python -m tools.preflight plan [--targets T1 T2 ...]    generator steps, one tab-separated line per task
    python -m tools.preflight warm [MONTH ...] [--dry-run]  fill the API caches the demo months need
    python -m tools.preflight package --group N [--dry-run] build Group<NN>-<City>-GP2.zip

Sections exit with 0 when everything passed, 3 with warnings only and 4 with failures; any other code is a crash.
Probes of API keys and services are saved under data/cache/preflight/ with their retrieval time and reused for ten
minutes. Offline checks block the network and the LLM client, so they show what still works from the cache when a
service is down during the demo.
"""

import argparse
import ast
import calendar
import contextlib
import datetime as dt
import functools
import hashlib
import importlib
import importlib.util
import json
import logging
import math
import os
import re
import socket
import subprocess
import sys
import time
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from unittest import mock
from urllib.parse import urlsplit

import groq
import numpy as np
import pandas as pd
import pyarrow.dataset as pads
import requests
from dotenv import dotenv_values

from src import config
from src.config import (
    CACHE_DIR,
    CITY,
    END_YEAR,
    INCIDENT_TABLE,
    OUTPUT_DIR,
    ROOT_DIR,
    START_YEAR,
)
from src.utils import geo
from src.utils.hotel_dates import reference_stay
from src.utils.validation import unsupported_numbers

OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"
ICONS = {OK: "🟢", WARN: "🟡", FAIL: "🔴", SKIP: "⚪"}
EXIT_CODES = {OK: 0, WARN: 3, FAIL: 4}

SYSTEM_CODE = [ROOT_DIR / "app.py", *sorted((ROOT_DIR / "src").rglob("*.py"))]
TASKS = {"T1": "task1_incidents", "T2": "task2_outlook", "T3": "task3_llm_evaluation", "T4": "task4_hotels",
         "T5": "task5_assistant", "T6": "task6_best_months", "T7": "task7_evaluation", "T8": "task8_attractions"}
GENERATED = ("T1", "T2", "T3", "T4", "T6", "T8", "T7")  # generation order: every other task reads the Task 1 table
READS_T1_TABLE = ("T2", "T3", "T4", "T6", "T8")
DEFAULT_MONTHS = (1, 7)  # the Task 2 and Task 8 command lines' default months
MONTHS = {calendar.month_name[m].lower(): m for m in range(1, 13)}
APP_BUDGET = 200.0  # the map page's default nightly budget in app.py
SPEC_MODEL = "openai/gpt-oss-120b"
COMMUNITY_AREAS = 77
MAX_CACHE_MB = 200  # the spec: submit the cache if it is under 200 MB

PROBE_CACHE = CACHE_DIR / "preflight"
PROBE_TTL = dt.timedelta(minutes=10)
USER_AGENT = "SafeStay-preflight/1.0 (CS4371 student project)"
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD")
KEY_PATTERNS = {"a Groq key": re.compile(rb"gsk_[A-Za-z0-9]{40,}"),
                "a Google API key": re.compile(rb"AIza[0-9A-Za-z_-]{35}"),
                "an OpenRouter key": re.compile(rb"sk-or-v1-[0-9a-f]{40,}")}
BANNED_WORDS = re.compile(r"\b(?:safe|safer|safest|unsafe|dangerous)\b", re.IGNORECASE)
REPORT_PLACEHOLDER = re.compile(r"\[(?:date[^\]\n]*|NN|Member \d+|\s|N [^\]\n]*)\]")
TRANSCRIPT_NAME = re.compile(r"[A-Za-z]+-[A-Za-z0-9.]+-\d{2}\.pdf")
KNOWN_CACHES = ("socrata", "xotelo", "overpass", "groq", "preflight")  # the data/cache/ folders the code writes
CELL_WIDTH = 80
CACHE_LEFT_OUT = {"socrata": "raw incident pages: the spec says not to submit the full raw incident data",
                  "preflight": "this tool's own probes"}

_last_call: dict[str, float] = {}


# ---- Report ----

class Section:
    """A Markdown report section: tables whose rows each carry a status, then a one-line tally.

    gum's Markdown renderer never wraps table cells, so a cell longer than CELL_WIDTH is cut short and its full text
    is listed under the table."""

    def __init__(self, title: str):
        self.lines = [f"## {title}", ""]
        self.statuses: list[str] = []

    def table(self, header: list[str], rows: list[tuple[str, list]]) -> None:
        self.lines += ["| | " + " | ".join(header) + " |", "|---" * (len(header) + 1) + "|"]
        notes = []
        for status, cells in rows:
            self.statuses.append(status)
            texts = []
            for cell in cells:
                text = " ".join(str(cell).split())
                if len(text) > CELL_WIDTH:
                    notes.append(f"- **{str(cells[0]).strip('`')}**: {text}")
                    text = text[:CELL_WIDTH - 1] + ("`…" if text[:CELL_WIDTH - 1].count("`") % 2 else "…")
                texts.append(text.replace("|", "\\|"))
            self.lines.append(f"| {ICONS[status]} | " + " | ".join(texts) + " |")
        self.lines += ["", *notes, *([""] if notes else [])]

    def text(self, *lines: str) -> None:
        self.lines += [*lines, ""]

    def status(self) -> str:
        return worst(self.statuses)

    def render(self) -> str:
        counts = Counter(self.statuses)
        labels = ((FAIL, "failed"), (WARN, "to look at"), (OK, "ok"), (SKIP, "not needed"))
        tally = (f"{ICONS[s]} {counts[s]} {label}" for s, label in labels if counts[s])
        return "\n".join([*self.lines, " · ".join(tally)])


def worst(statuses) -> str:
    statuses = set(statuses)
    return next((s for s in (FAIL, WARN, OK) if s in statuses), SKIP)


def safe(check: Callable[[], tuple[str, list]], *cells: str) -> tuple[str, list]:
    """One row's check; a crash (a malformed file, a missing input) becomes a failed row after `cells`."""
    try:
        return check()
    except Exception as e:  # noqa: BLE001 - whatever breaks a check is that row's result
        return FAIL, [*cells, f"could not check: {type(e).__name__}: {e}"]


# ---- Helpers ----

def module(name: str) -> ModuleType:
    """A project module such as `task2_outlook`. Importing Task 2 (and what imports it) reads the Task 1 table."""
    return importlib.import_module(f"src.{name}")


@functools.cache
def areas() -> dict[int, dict]:
    return geo.load_community_areas()


@functools.cache
def area_names() -> frozenset[str]:
    return frozenset(area["name"] for area in areas().values())


def area_name(lon: float, lat: float) -> str | None:
    number = geo.find_area(areas(), lon, lat)
    return None if number is None else areas()[number]["name"]


def rel(path: Path) -> str:
    return path.relative_to(ROOT_DIR).as_posix()


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def ago(when: dt.datetime) -> str:
    minutes = max(0, int((now() - when).total_seconds() // 60))
    return (f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago" if minutes < 2880
            else f"{minutes // 1440} days ago")


def size(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def span(stamps: list[str]) -> str:
    days = sorted({stamp[:10] for stamp in stamps if stamp})
    return "never" if not days else days[0] if len(days) == 1 else f"{days[0]} to {days[-1]}"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT_DIR, capture_output=True, text=True, check=True).stdout


def tracked_files() -> list[Path]:
    return [ROOT_DIR / name for name in git("ls-files", "-z").split("\0") if name and (ROOT_DIR / name).is_file()]


def shorten(text: str, limit: int = 110) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun[:-1]}ies" if noun.endswith("y") else f"{count} {noun}s"


# ---- Environment variables ----

@dataclass
class EnvVar:
    name: str
    has_default: bool = False  # some read falls back to a default when the variable is not set
    constant: tuple[str, str] | None = None  # (module, name) of a constant holding it, e.g. src.config.GROQ_API_KEY
    read_in: set[Path] = field(default_factory=set)
    users: set[Path] = field(default_factory=set)


def _env_read(node: ast.AST) -> tuple[str, bool, bool] | None:
    """(variable, has a default, raises when unset) when `node` reads an environment variable by a literal name."""
    if isinstance(node, ast.Call) and ast.unparse(node.func) in ("os.getenv", "getenv", "os.environ.get",
                                                                 "environ.get"):
        name = node.args[0] if node.args else None
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            return name.value, len(node.args) > 1 or any(k.arg == "default" for k in node.keywords), False
    if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
            and ast.unparse(node.value) in ("os.environ", "environ")
            and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)):
        return node.slice.value, False, True
    return None


def _module_name(path: Path) -> str:
    return ".".join(path.relative_to(ROOT_DIR).with_suffix("").parts)


def _references(tree: ast.Module) -> set[tuple[str, str]]:
    """(module, name) pairs a file imports (`from m import name`) or reads as attributes (`m.name`)."""
    references, aliases = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                references.add((node.module, alias.name))
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                aliases[alias.asname or top] = alias.name if alias.asname else top
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            head, _, rest = ast.unparse(node.value).partition(".")
            if head in aliases:
                references.add((".".join(filter(None, (aliases[head], rest))), node.attr))
    return references


@functools.cache
def code_trees() -> dict[Path, ast.Module]:
    return {path: ast.parse(path.read_text(encoding="utf-8"), str(path)) for path in SYSTEM_CODE}


@functools.cache
def scan_env() -> dict[str, EnvVar]:
    """Every environment variable app.py and src/ read, with the files that use it.

    A variable read into a module-level constant (as in src/config.py) is used where that constant is imported or
    read; any other read is a use where it is, and so is `os.environ["X"]`, which fails when X is not set.
    """
    found: dict[str, EnvVar] = {}
    constants: dict[tuple[str, str], str] = {}
    for path, tree in code_trees().items():
        bound = {id(node): (_module_name(path), stmt.targets[0].id)
                 for stmt in tree.body
                 if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                 for node in ast.walk(stmt.value) if _env_read(node)}
        for node in ast.walk(tree):
            if read := _env_read(node):
                name, has_default, strict = read
                var = found.setdefault(name, EnvVar(name))
                var.has_default |= has_default
                var.read_in.add(path)
                if id(node) in bound:
                    var.constant = bound[id(node)]
                    constants[var.constant] = var.name
                if strict or id(node) not in bound:
                    var.users.add(path)
    for path, tree in code_trees().items():
        for reference in _references(tree):
            if reference in constants:
                found[constants[reference]].users.add(path)
    return found


def task_label(path: Path) -> str:
    match = re.fullmatch(r"task(\d)_\w+\.py", path.name)
    return f"T{match[1]}" if match else "app" if path.name == "app.py" else path.stem


def used_by(var: EnvVar) -> str:
    """Tasks and the app that use `var`, directly or through a helper module (such as src/utils/llm.py)."""
    labels = set()
    for user in var.users:
        if user.parent == ROOT_DIR / "src" or user.name == "app.py":
            labels.add(task_label(user))
            continue
        name = _module_name(user)
        importers = [path for path, tree in code_trees().items()
                     if any(m == name or f"{m}.{n}" == name for m, n in _references(tree))]
        labels |= {task_label(path) for path in importers} or {task_label(user)}
    return ", ".join(sorted(labels, key=lambda label: (label == "app", label)))


def env_value(var: EnvVar) -> str | None:
    """The value the code sees: the environment (src.config has loaded .env), else the default the constant holding
    the variable fell back to."""
    if value := os.environ.get(var.name):
        return value
    if var.has_default and var.constant:
        return getattr(importlib.import_module(var.constant[0]), var.constant[1])
    return None


# ---- Live probes ----

def probe(service: str, url: str, *, params: dict | None = None, headers: dict | None = None,
          credential: str = "", fresh: bool = False) -> dict:
    """One GET request. The response is saved under data/cache/preflight/ with its retrieval time and reused for
    PROBE_TTL; a hash of the credential is saved instead of the credential, so a changed key is probed again.
    Connection errors are not saved."""
    fingerprint = hashlib.sha256(json.dumps([url, params, credential]).encode()).hexdigest()[:16]
    path = PROBE_CACHE / f"{service}.json"
    if path.exists() and not fresh:
        entry = json.loads(path.read_text(encoding="utf-8"))
        if entry["fingerprint"] == fingerprint and now() - dt.datetime.fromisoformat(entry["retrieved_at"]) < PROBE_TTL:
            return entry | {"reused": True}
    host = urlsplit(url).netloc
    wait = 1.0 - (time.monotonic() - _last_call.get(host, -math.inf))
    if wait > 0:
        time.sleep(wait)
    start = time.monotonic()
    try:
        response = requests.get(url, params=params, headers={"User-Agent": USER_AGENT, **(headers or {})},
                                timeout=10)
    except requests.RequestException as e:
        return {"status": None, "error": "timed out" if isinstance(e, requests.Timeout)
                else "cannot connect (offline, DNS failure or service down)", "reused": False}
    finally:
        _last_call[host] = time.monotonic()
    try:
        body = response.json()
    except ValueError:
        body = response.text[:2000]
    entry = {"service": service, "url": url, "params": params, "status": response.status_code, "body": body,
             "ms": round(1000 * (time.monotonic() - start)), "retrieved_at": now().isoformat(),
             "fingerprint": fingerprint}
    PROBE_CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry, indent=1), encoding="utf-8")
    return entry | {"reused": False}


def answered(entry: dict) -> str:
    text = f"{entry['status']} in {entry['ms']} ms"
    return text + (f", checked {ago(dt.datetime.fromisoformat(entry['retrieved_at']))}" if entry["reused"] else "")


def body_dict(entry: dict) -> dict:
    return entry.get("body") if isinstance(entry.get("body"), dict) else {}


def api_error(entry: dict) -> str:
    """The error message in a JSON error body: OpenAI-style {"error": {"message"}}, Google's, or Socrata's
    {"error": true, "message"}."""
    body = body_dict(entry)
    error = body.get("error")
    message = error.get("message") if isinstance(error, dict) else error if isinstance(error, str) else None
    return shorten(str(message or body.get("message") or entry.get("body") or f"HTTP {entry['status']}"), 100)


def groq_probe(key: str, fresh: bool) -> dict:
    return probe("groq", "https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {key}"},
                 credential=key, fresh=fresh)


def socrata_probe(token: str | None, fresh: bool) -> dict:
    return probe("socrata", config.SOCRATA_URL, params={"$limit": 1},
                 headers={"X-App-Token": token} if token else None, credential=token or "", fresh=fresh)


def key_verdict(entry: dict, service: str) -> tuple[str, str]:
    match entry["status"]:
        case 200:
            return OK, f"valid: {service} answered {answered(entry)}"
        case None:
            return WARN, f"could not reach {service}: {entry['error']}"
        case 400 | 401 | 403:
            return FAIL, f"rejected by {service} ({entry['status']}): {api_error(entry)}"
        case 429:
            return WARN, f"{service} is rate-limiting this key (429): {api_error(entry)}"
        case status:
            return WARN, f"unexpected answer from {service} ({status}): {api_error(entry)}"


def check_groq_key(key: str, fresh: bool) -> tuple[str, str]:
    return key_verdict(groq_probe(key, fresh), "Groq")


def check_groq_model(model: str, fresh: bool) -> tuple[str, str]:
    if model != SPEC_MODEL:
        return WARN, f"the spec requires {SPEC_MODEL}"
    if not config.GROQ_API_KEY:
        return SKIP, "cannot check without GROQ_API_KEY"
    entry = groq_probe(config.GROQ_API_KEY, fresh=False)  # the key probe just saved this response
    if entry["status"] != 200:
        return SKIP, "cannot check: the GROQ_API_KEY probe failed"
    models = {model.get("id") for model in body_dict(entry).get("data", [])}
    return (OK, "offered by Groq to this key") if model in models else (FAIL, "not offered by Groq to this key")


def check_gemini_key(key: str, fresh: bool) -> tuple[str, str]:
    entry = probe("gemini", "https://generativelanguage.googleapis.com/v1beta/models", params={"pageSize": 1000},
                  headers={"x-goog-api-key": key}, credential=key, fresh=fresh)
    status, text = key_verdict(entry, "Google")
    if status == OK:
        flash = [m["name"] for m in body_dict(entry).get("models", []) if "flash" in m.get("name", "")]
        text += f"; {len(flash)} Flash models"
    return status, text


def check_ollama(url: str, fresh: bool) -> tuple[str, str]:
    entry = probe("ollama", f"{url.rstrip('/')}/api/tags", fresh=fresh)
    if entry["status"] != 200:
        return FAIL, f"no Ollama server answering at {url} (start it with `ollama serve`)"
    models = [m.get("name") for m in body_dict(entry).get("models", [])]
    if not models:
        return WARN, "running, but no model pulled yet (`ollama pull llama3.2`)"
    return OK, f"running; models: {', '.join(models)}"


def check_socrata_token(token: str, fresh: bool) -> tuple[str, str]:
    return key_verdict(socrata_probe(token, fresh), "the Chicago Data Portal")


@dataclass(frozen=True)
class EnvPolicy:
    purpose: str
    required: bool
    check: Callable[[str, bool], tuple[str, str]] | None = None


ENV_POLICY = {
    "GROQ_API_KEY": EnvPolicy("the main LLM: summaries and the chat assistant", True, check_groq_key),
    "GROQ_MODEL": EnvPolicy("the main LLM's model", False, check_groq_model),
    "GEMINI_API_KEY": EnvPolicy("Task 3's second model (Gemini Flash)", True, check_gemini_key),
    "OLLAMA_BASE_URL": EnvPolicy("Task 3's second model (Ollama on this laptop)", False, check_ollama),
    "SOCRATA_APP_TOKEN": EnvPolicy("only lifts throttling for the Task 1 download", False, check_socrata_token),
}


def env_section(fresh: bool) -> Section:
    section = Section("Environment variables and API keys")
    env_file = ROOT_DIR / ".env"
    in_file = dotenv_values(env_file) if env_file.exists() else {}
    found = scan_env()
    order = list(ENV_POLICY)
    used = sorted((v for v in found.values() if v.users),
                  key=lambda v: (order.index(v.name) if v.name in order else len(order), v.name))
    rows = []
    for var in used:
        policy = ENV_POLICY.get(var.name) or (EnvPolicy("read by the code; it falls back to a default", False)
                                              if var.has_default else EnvPolicy("read by the code", True))
        value = env_value(var)
        source = ".env" if in_file.get(var.name) else "shell" if os.environ.get(var.name) else "default"
        shown = (("missing" if policy.required else "not set") if not value
                 else f"set ({source})" if SECRET_NAME.search(var.name) else f"`{value}` ({source})")
        if not value:
            status, check = ((FAIL, f"required: {policy.purpose}") if policy.required
                             else (SKIP, f"optional: {policy.purpose}"))
        elif policy.check:
            status, check = policy.check(value, fresh)
        else:
            status, check = OK, policy.purpose
        rows.append((status, [f"`{var.name}`", used_by(var), shown, check]))
    section.table(["Variable", "Used by", "Value", "Check"], rows)
    if unused := sorted(v.name for v in found.values() if not v.users):
        files = sorted({rel(p) for name in unused for p in found[name].read_in})
        section.text(f"Declared in {', '.join(files)} but not used by any code yet, so not needed now: "
                     f"{', '.join(f'`{name}`' for name in unused)}. Each is checked as soon as code uses it.")

    file_rows = [(OK, ["`.env`", "found; values there are used unless the shell sets them"]) if env_file.exists()
                 else (WARN, ["`.env`", "missing: `cp .env.example .env` and fill in the keys"])]
    file_rows.append(safe(lambda: example_row([v.name for v in used], found), "`.env.example`"))
    section.table(["File", "Check"], file_rows)
    return section


def example_row(used: list[str], found: dict[str, EnvVar]) -> tuple[str, list]:
    path = ROOT_DIR / ".env.example"
    if not path.exists():
        return FAIL, ["`.env.example`", "missing: the spec wants a committed .env.example with empty values"]
    example = dotenv_values(path)
    problems, warnings = [], []
    if filled := [name for name, value in example.items() if SECRET_NAME.search(name) and value]:
        problems.append(f"has values for {', '.join(filled)}: keys must be empty")
    if absent := [name for name in used if name not in example]:
        warnings.append(f"does not list {', '.join(absent)}")
    if unread := [name for name in example if name not in found]:
        warnings.append(f"lists {', '.join(unread)}, which no code reads")
    if problems or warnings:
        return FAIL if problems else WARN, ["`.env.example`", "; ".join(problems + warnings)]
    return OK, ["`.env.example`", f"lists all {len(used)} variables in use; keys are empty"]


# ---- Data and caches ----

def data_section() -> Section:
    section = Section("Input data and API caches")
    task1 = module("task1_incidents")
    section.table(["Data", "Needed for", "Check"], [
        safe(temperature_row, rel(config.TEMPERATURE_FILE), "T6"),
        safe(boundaries_row, rel(config.COMMUNITY_AREAS), "T1, T4, T8, map"),
        safe(lambda: parquet_row(task1.RAW_INCIDENTS, r"Raw rows.*?rows\s+([\d,]+)"),
             rel(task1.RAW_INCIDENTS), "T1 rebuild"),
        safe(lambda: parquet_row(task1.CLEAN_INCIDENTS, r"Rows after cleaning:\s+([\d,]+)"),
             rel(task1.CLEAN_INCIDENTS), "T1 rebuild"),
    ])
    section.table(["API cache", "Needed for", "Check"], [
        safe(lambda: socrata_row(task1), rel(task1.PAGES_CACHE), "T1 rebuild"),
        safe(xotelo_row, "data/cache/xotelo", "T4, T8, map, chat"),
        safe(overpass_row, "data/cache/overpass", "T8, map"),
        safe(groq_row, "data/cache/groq", "T2, T5, T8"),
        *unknown_cache_rows(),
    ])
    section.text("Which demo months work from the cache alone: `./preflight demo`; fill gaps with `./preflight warm`.")
    return section


def temperature_row() -> tuple[str, list]:
    task6, path = module("task6_best_months"), config.TEMPERATURE_FILE
    cells = [rel(path), "T6"]
    if not path.exists():
        return FAIL, [*cells, "missing: copy city_temperature.csv from Homework 2/4"]
    days = pd.read_csv(path, usecols=["City", "Month", "Year", "AvgTemperature"])
    days = days[(days["City"] == CITY) & days["Year"].between(task6.TEMP_START_YEAR, task6.TEMP_END_YEAR)
                & (days["AvgTemperature"] != task6.MISSING_TEMP)]
    years = sorted(int(year) for year in days["Year"].unique())
    if years != list(range(task6.TEMP_START_YEAR, task6.TEMP_END_YEAR + 1)) or days["Month"].nunique() != 12:
        return FAIL, [*cells, (f"{CITY} readings for {years or 'no years'}; Task 6 needs every month of "
                               f"{task6.TEMP_START_YEAR}-{task6.TEMP_END_YEAR}")]
    return OK, [*cells, f"{len(days):,} {CITY} daily readings, {years[0]}-{years[-1]}"]


def boundaries_row() -> tuple[str, list]:
    path = config.COMMUNITY_AREAS
    cells = [rel(path), "T1, T4, T8, map"]
    if not path.exists():
        return FAIL, [*cells, "missing: Task 1 downloads it (dataset igwz-8jzy)"]
    geojson = json.loads(path.read_text(encoding="utf-8"))
    count, retrieved = len(geojson.get("features", [])), geojson.get("retrieved_at")
    if count != COMMUNITY_AREAS:
        return FAIL, [*cells, f"{count} areas; expected {COMMUNITY_AREAS}"]
    if not retrieved:
        return WARN, [*cells, f"{count} community areas, but no retrieval time recorded"]
    return OK, [*cells, f"{count} community areas, retrieved {retrieved[:10]}"]


def parquet_row(path: Path, summary_pattern: str) -> tuple[str, list]:
    cells = [rel(path), "T1 rebuild"]
    if not path.exists():
        return SKIP, [*cells, "not here; Task 1 re-creates it (from the cached pages when they are complete)"]
    rows = pads.dataset(path).count_rows()
    summary = OUTPUT_DIR / "t1_summary.txt"
    match = re.search(summary_pattern, summary.read_text(encoding="utf-8")) if summary.exists() else None
    if match and int(match[1].replace(",", "")) != rows:
        return WARN, [*cells, f"{rows:,} rows, but t1_summary.txt says {match[1]}: rerun Task 1"]
    return OK, [*cells, f"{rows:,} rows" + (", as in t1_summary.txt" if match else "")]


def socrata_row(task1: ModuleType) -> tuple[str, list]:
    cells = [rel(task1.PAGES_CACHE), "T1 rebuild"]
    runs = []
    for folder in sorted(task1.PAGES_CACHE.glob("from_offset_*")):
        metas = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("page_*.meta.json"))]
        if metas:
            last = metas[-1]
            complete = last["n_rows"] < task1.PAGE_SIZE or dt.datetime.fromisoformat(last["last_date"]) < task1.LOWER
            rows = sum(meta["n_rows"] for meta in metas)
            runs.append((complete, len(metas), rows, span([meta["retrieved_at"] for meta in metas])))
    if not runs:
        return WARN, [*cells, "no cached pages: a Task 1 rebuild downloads every 2022-2024 report again"]
    complete, pages, rows, retrieved = max(runs)
    if not complete:
        return WARN, [*cells, f"incomplete: {pages} pages; a Task 1 rebuild resumes the download"]
    return OK, [*cells, f"{pages} pages, {rows:,} rows, retrieved {retrieved}; complete"]


def xotelo_row() -> tuple[str, list]:
    task4 = module("task4_hotels")
    cells = [rel(task4.XOTELO_CACHE_DIR), "T4, T8, map, chat"]
    entries = [json.loads(p.read_text(encoding="utf-8")) for p in task4.XOTELO_CACHE_DIR.glob("*.json")]
    try:
        with offline():
            listed = len(task4.load_hotel_listings())
    except task4.XoteloAPIError as e:
        return FAIL, [*cells, f"hotel list not cached ({e})"]
    rates = sum(entry.get("endpoint") == "rates" for entry in entries)
    stamps = [entry.get("retrieved_at") for entry in entries]
    return OK, [*cells, f"hotel list ({listed} hotels) and {rates} rate responses, retrieved {span(stamps)}"]


def overpass_row() -> tuple[str, list]:
    task8 = module("task8_attractions")
    cells = [rel(task8.OVERPASS_CACHE), "T8, map"]
    try:
        with offline():
            places, retrieved = task8.load_attractions()
    except module("task5_assistant").TaskUnavailable:
        return FAIL, [*cells, "attraction queries not cached: Task 8 and the map need Overpass live"]
    return OK, [*cells, f"{len(places)} places from the cached queries, retrieved {retrieved[:10]}"]


def groq_row() -> tuple[str, list]:
    folder = importlib.import_module("src.utils.llm").LLM_CACHE
    cells = [rel(folder), "T2, T5, T8"]
    files = list(folder.glob("*.json"))
    if not files:
        return SKIP, [*cells, "empty: every summary and chat answer calls Groq live"]
    stamps = [json.loads(p.read_text(encoding="utf-8")).get("retrieved_at") for p in files]
    total = size(sum(p.stat().st_size for p in files))
    return OK, [*cells, (f"{len(files)} replies ({total}), retrieved {span(stamps)}; "
                         "coverage per demo month: `./preflight demo`")]


def unknown_cache_rows() -> list[tuple[str, list]]:
    rows = []
    for folder in sorted(p for p in CACHE_DIR.iterdir() if p.is_dir() and p.name not in KNOWN_CACHES):
        files = [p for p in folder.rglob("*") if p.is_file()]
        total = size(sum(p.stat().st_size for p in files))
        rows.append((SKIP, [rel(folder), "-", f"{plural(len(files), 'file')} ({total}) that no current code reads"]))
    return rows


# ---- Deliverables ----

@dataclass(frozen=True)
class Verdict:
    status: str
    detail: str
    rebuild: bool = False  # regenerating the output fixes it: it is missing, invalid or stale


def passed(detail: str) -> Verdict:
    return Verdict(OK, detail)


def failed(*problems: str) -> Verdict:
    return Verdict(FAIL, "; ".join(problems), rebuild=True)


def stale(detail: str) -> Verdict:
    return Verdict(WARN, f"stale: {detail}", rebuild=True)


def missing_columns(table: pd.DataFrame, columns: list[str]) -> Verdict | None:
    missing = [column for column in columns if column not in table.columns]
    return failed(f"missing columns: {', '.join(missing)}") if missing else None


def same_frames(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    """Same shape and columns; numbers equal within 1e-6, anything else equal as text."""
    if a.shape != b.shape or list(a.columns) != list(b.columns):
        return False
    for column in a.columns:
        x, y = a[column].reset_index(drop=True), b[column].reset_index(drop=True)
        if pd.api.types.is_numeric_dtype(x) and pd.api.types.is_numeric_dtype(y):
            if not np.allclose(x.astype(float), y.astype(float), atol=1e-6, equal_nan=True):
                return False
        elif not x.astype(str).equals(y.astype(str)):
            return False
    return True


def rank_problem(table: pd.DataFrame) -> str | None:
    if table["rank"].tolist() != list(range(1, len(table) + 1)):
        return "rank is not 1, 2, 3, … in row order"
    if not table["score"].is_monotonic_decreasing:
        return "scores do not fall with rank"
    return None


def month_file(prefix: str, month: int, suffix: str = ".csv") -> Path:
    return OUTPUT_DIR / f"{prefix}{calendar.month_name[month].lower()}{suffix}"


def check_incident_table(path: Path) -> Verdict:
    table = pd.read_parquet(path)
    columns = ["community_area", "neighbourhood", "year", "month", "incidents", "persons", "property", "other",
               "top_offence_1", "top_offence_2", "top_offence_3"]
    if verdict := missing_columns(table, columns):
        return verdict
    months = 12 * (END_YEAR - START_YEAR + 1)
    expected = len(areas()) * months
    counts = table[["incidents", "persons", "property", "other"]]
    problems = []
    if len(table) != expected:
        problems.append(f"{len(table):,} rows; expected {expected:,} ({len(areas())} areas × {months} months)")
    if table.duplicated(["community_area", "year", "month"]).any():
        problems.append("duplicate neighbourhood-months")
    if not table["year"].between(START_YEAR, END_YEAR).all() or not table["month"].between(1, 12).all():
        problems.append(f"years or months outside {START_YEAR}-{END_YEAR}")
    if set(table["neighbourhood"]) != area_names():
        problems.append("neighbourhood names differ from community_areas.geojson")
    categories = counts[["persons", "property", "other"]].sum(axis=1)
    if (counts < 0).any().any() or not counts["incidents"].eq(categories).all():
        problems.append("incidents ≠ persons + property + other")
    if problems:
        return failed(*problems)
    total = int(counts["incidents"].sum())
    return passed(f"{len(table):,} rows ({len(areas())} areas × {months} months), {total:,} incidents")


def check_t1_summary(path: Path) -> Verdict:
    text = path.read_text(encoding="utf-8")
    labels = ("Rows before cleaning:", "Rows after cleaning:", "Neighbourhoods (community areas):", "Date range:")
    if missing := [label for label in labels if label not in text]:
        return failed(f"no {', '.join(missing)}")
    before, after = (int(re.search(rf"{re.escape(label)}\s*([\d,]+)", text)[1].replace(",", ""))
                     for label in labels[:2])
    total = int(pd.read_parquet(INCIDENT_TABLE, columns=["incidents"])["incidents"].sum())
    if after != total:
        return stale(f"{after:,} rows after cleaning, but the table counts {total:,} incidents")
    return passed(f"{before:,} → {after:,} rows after cleaning; matches the table")


def check_t2_outlook(path: Path, month: int) -> Verdict:
    task2 = module("task2_outlook")
    table, current = pd.read_csv(path), task2.get_lists(month)
    if list(table.columns) != list(current.columns):
        return failed(f"columns differ from task2_outlook.get_lists: {', '.join(table.columns)}")
    problems = []
    sizes = table["list"].value_counts().to_dict()
    if sizes != dict.fromkeys((task2.MOST, task2.INCREASE, task2.FEWEST), task2.LIST_SIZE):
        problems.append(f"list sizes {sizes}; expected {task2.LIST_SIZE} in each of the 3 lists")
    if unknown := set(table["neighbourhood"]) - area_names():
        problems.append(f"unknown neighbourhoods: {', '.join(sorted(unknown))}")
    if not table[["share_pct", "persons_pct", "property_pct"]].apply(lambda c: c.between(0, 100)).all().all():
        problems.append("percentages outside 0-100")
    if problems:
        return failed(*problems)
    if not same_frames(table, current):
        return stale("differs from what task2_outlook computes now")
    return passed(f"{len(table)} rows ({task2.LIST_SIZE} per list), same as task2_outlook computes now")


def sent_data(task: ModuleType, call: Callable[[], object]) -> str:
    """The data text `call()` passes to the task's grounded_chat, captured without calling the LLM."""
    sent = []
    with mock.patch.object(task, "grounded_chat", lambda system, data, attempts=2: sent.append(data)):
        call()
    return sent[0]


def check_summary(path: Path, sent: Callable[[], str], needs: tuple[tuple[str, str], ...] = ()) -> Verdict:
    """A *_summary_<month>.md: re-run the number check on its LLM text against the data that was sent."""
    text = path.read_text(encoding="utf-8")
    problems = [f"no {what}" for what, needle in needs if needle not in text]
    if "Number check: passed" not in text:
        if "No summary" not in text:
            return failed("unrecognised format", *problems)
        note = "no LLM summary: it failed the number check twice, so only the tables are shown"
        return Verdict(FAIL, "; ".join([note, *problems]), rebuild=True) if problems else Verdict(WARN, note)
    summary = text.split("\n\n", 1)[1].split("\n\nNumber check: passed", 1)[0]
    if bad := unsupported_numbers(summary, sent()):
        problems.append(f"numbers not in the data sent to the LLM: {', '.join(bad)}")
    if problems:
        return failed(*problems)
    if words := sorted({word.lower() for word in BANNED_WORDS.findall(summary)}):
        return Verdict(WARN, f"passes the number check, but says {', '.join(words)}: the spec asks for "
                             "\"reported incidents\", never safe or dangerous places")
    return passed(f"{len(summary.split())}-word summary; number check re-run: passes")


def check_t2_summary(path: Path, month: int) -> Verdict:
    task2 = module("task2_outlook")
    lists = pd.read_csv(month_file("t2_outlook_", month))
    return check_summary(path, lambda: sent_data(task2, lambda: task2.summarise(month, lists)))


def check_t4_hotels(path: Path) -> Verdict:
    task4 = module("task4_hotels")
    hotels = pd.read_csv(path)
    flags = ["in_top5_incident_areas", "within_budget", "is_cheapest_in_budget", "is_cheapest_outside_top5"]
    if verdict := missing_columns(hotels, [*task4.HOTEL_INVENTORY_COLUMNS, *flags]):
        return verdict
    problems = []
    if len(hotels) < task4.MIN_HOTEL_LISTINGS:
        problems.append(f"{len(hotels)} hotels; the spec needs at least {task4.MIN_HOTEL_LISTINGS}")
    if hotels["hotel_key"].duplicated().any():
        problems.append("duplicate hotel_key")
    located = pd.Series([area_name(lon, lat) for lat, lon in zip(hotels["lat"], hotels["lon"])], index=hotels.index)
    if wrong := int(hotels["neighbourhood"].ne(located).sum()):
        problems.append(f"{wrong} hotels whose neighbourhood is not the area that contains them")
    priced = hotels[hotels["cheapest_price"].notna()]
    offers = priced["site_prices"].map(json.loads)
    cheapest = [min(row, key=lambda offer: offer["nightly_price"]) if row else None for row in offers]
    nights = (priced["stay_total"] / priced["cheapest_price"]).round(6).unique()
    retrieved = pd.to_datetime(priced["retrieved_at"], utc=True, format="ISO8601", errors="coerce")
    if priced.empty:
        problems.append("no hotel has a price")
    elif None in cheapest or not np.allclose([c["nightly_price"] for c in cheapest], priced["cheapest_price"]) \
            or [c["site_name"] for c in cheapest] != priced["cheapest_site"].tolist():
        problems.append("cheapest_price or cheapest_site is not the lowest site price")
    if len(nights) != 1 or not float(nights[0]).is_integer():
        problems.append("stay_total is not cheapest_price × nights")
    if retrieved.isna().any() or not priced["price_source"].isin(["live", "cached"]).all():
        problems.append("prices without price_source or retrieval time")
    problems += flag_problems(hotels)
    if problems:
        return failed(*problems)
    sites = {offer["site_name"] for row in offers for offer in row}
    return passed(f"{len(hotels)} hotels, {len(priced)} priced on {len(sites)} sites; retrieved "
                  f"{retrieved.min():%Y-%m-%d %H:%M} UTC ({ago(retrieved.min())})")


def flag_problems(hotels: pd.DataFrame) -> list[str]:
    """The cheapest-option flags must mark the cheapest hotel within budget, and the cheapest outside the top 5."""
    problems = []
    budget = hotels[hotels["within_budget"]]
    for flag, candidates in (("is_cheapest_in_budget", budget),
                             ("is_cheapest_outside_top5", budget[~budget["in_top5_incident_areas"]])):
        marked = hotels[hotels[flag]]
        if len(marked) != min(1, len(candidates)) or (len(marked) and marked["cheapest_price"].iloc[0]
                                                      != candidates["cheapest_price"].min()):
            problems.append(f"{flag} does not mark the cheapest candidate")
    return problems


def check_t4_nearby(path: Path) -> Verdict:
    task4 = module("task4_hotels")
    nearby, hotels = pd.read_csv(path), pd.read_csv(OUTPUT_DIR / "t4_hotels.csv")
    if verdict := missing_columns(nearby, ["selected_hotel_key", "selected_hotel_name", "hotel_key", "cheapest_price",
                                           "distance_km"]):
        return verdict
    groups = list(nearby.groupby("selected_hotel_key", sort=False))
    problems = [] if len(groups) >= 2 else [f"{len(groups)} chosen hotel(s); the spec needs at least 2"]
    columns = ["hotel_key", "cheapest_price", "distance_km"]
    for key, rows in groups:
        if key not in set(hotels["hotel_key"]):
            problems.append(f"{key} is not in t4_hotels.csv")
        elif not same_frames(rows[columns], task4.find_nearby_hotels(hotels, key)[columns]):
            problems.append(f"the alternatives for {rows['selected_hotel_name'].iloc[0]} are not the priced hotels "
                            f"within {task4.NEARBY_RADIUS_KM:g} km in t4_hotels.csv, cheapest first")
    if problems:
        return failed(*problems)
    counts = " + ".join(str(len(rows)) for _, rows in groups)
    return passed(f"{len(groups)} hotels: {counts} alternatives within {task4.NEARBY_RADIUS_KM:g} km; "
                  "distances re-checked")


def check_t6(path: Path) -> Verdict:
    task6 = module("task6_best_months")
    table, current = pd.read_csv(path), task6.best_months()
    if list(table.columns) != list(current.columns):
        return failed(f"columns differ from best_months(): {', '.join(table.columns)}")
    problems = [] if sorted(table["month"]) == list(range(1, 13)) else ["not one row per month"]
    if problem := rank_problem(table):
        problems.append(problem)
    if not np.allclose((table["avg_temp_f"] - task6.COMFORT_TEMP_F).abs(), table["temp_distance_f"], atol=0.11):
        problems.append(f"temp_distance_f is not |avg_temp_f - {task6.COMFORT_TEMP_F}|")
    if problems:
        return failed(*problems)
    if not same_frames(table, current):
        return stale("differs from what best_months() computes now")
    top = ", ".join(calendar.month_abbr[m] for m in table["month"].head(task6.TOP_SIZE))
    return passed(f"12 months ranked; top {task6.TOP_SIZE}: {top}")


def incidents_match(table: pd.DataFrame, month: int) -> bool:
    levels = module("task2_outlook").get_levels(month).set_index("neighbourhood")["avg_incidents"].round(1)
    return bool(np.allclose(table["avg_incidents"], table["neighbourhood"].map(levels), atol=1e-6))


def check_t8_attractions(path: Path, month: int) -> Verdict:
    task8 = module("task8_attractions")
    table = pd.read_csv(path)
    columns = ["rank", "name", "kind", "neighbourhood", "score", "has_wikipedia", "avg_incidents", "hotels_within_1km",
               "cheapest_hotel", "cheapest_hotel_price", "price_source", "retrieved_at", "lat", "lon"]
    if verdict := missing_columns(table, columns):
        return verdict
    problems = []
    if len(table) < task8.MIN_ATTRACTIONS:
        problems.append(f"{len(table)} places; the spec needs at least {task8.MIN_ATTRACTIONS}")
    if table["name"].isna().any() or table[["lat", "lon"]].isna().any().any():
        problems.append("places without a name or coordinates")
    if unknown := set(table["neighbourhood"]) - area_names():
        problems.append(f"unknown neighbourhoods: {', '.join(sorted(unknown))}")
    if problem := rank_problem(table):
        problems.append(problem)
    priced = table[table["cheapest_hotel_price"].notna()]
    if priced["retrieved_at"].isna().any() or not priced["price_source"].isin(["live", "cached"]).all():
        problems.append("hotel prices without price_source or retrieval time")
    if problems:
        return failed(*problems)
    if not incidents_match(table, month):
        return stale(f"avg_incidents differ from Task 2's {calendar.month_name[month]} levels")
    return passed(f"{len(table)} places ({int(table['has_wikipedia'].sum())} on Wikipedia or Wikidata), ranked; "
                  f"#1 {table['name'].iloc[0]}")


def check_t8_neighbourhoods(path: Path, month: int) -> Verdict:
    table = pd.read_csv(path)
    columns = ["rank", "neighbourhood", "score", "attractions", "avg_incidents", "hotels_in_budget", "median_price",
               "price_source", "retrieved_at"]
    if verdict := missing_columns(table, columns):
        return verdict
    problems = []
    if len(table) != len(area_names()) or set(table["neighbourhood"]) != area_names():
        problems.append(f"{len(table)} rows; expected one per neighbourhood ({len(area_names())})")
    if problem := rank_problem(table):
        problems.append(problem)
    places = pd.read_csv(month_file("t8_attractions_", month))
    if not table["neighbourhood"].map(places["neighbourhood"].value_counts()).fillna(0).eq(table["attractions"]).all():
        problems.append(f"attraction counts differ from {month_file('t8_attractions_', month).name}")
    has_price = table["median_price"].notna()
    if not has_price.eq(table["hotels_in_budget"] > 0).all():
        problems.append("median_price does not match hotels_in_budget")
    if table.loc[has_price, "retrieved_at"].isna().any():
        problems.append("prices without retrieval time")
    if problems:
        return failed(*problems)
    if not incidents_match(table, month):
        return stale(f"avg_incidents differ from Task 2's {calendar.month_name[month]} levels")
    first, second = table["neighbourhood"].head(2)
    return passed(f"{len(table)} neighbourhoods ranked; #1 {first}, #2 {second}")


T8_SUMMARY_NEEDS = (("OpenStreetMap credit", "© OpenStreetMap contributors"),
                    ("hotel price retrieval time", "Hotel prices: Xotelo, retrieved"))


def check_t8_summary(path: Path, month: int) -> Verdict:
    task8 = module("task8_attractions")
    places = pd.read_csv(month_file("t8_attractions_", month)).head(task8.TOP_ATTRACTIONS)
    neighbourhoods = pd.read_csv(month_file("t8_neighbourhoods_", month)).head(task8.TOP_NEIGHBOURHOODS)
    return check_summary(path, lambda: sent_data(task8, lambda: task8.summarise(month, places, neighbourhoods)),
                         T8_SUMMARY_NEEDS)


def check_json(path: Path) -> Verdict:
    data = json.loads(path.read_text(encoding="utf-8"))
    return passed(f"valid JSON, {len(data)} top-level entries") if data else failed("empty")


def check_table(path: Path, minimum: int = 1) -> Verdict:
    table = pd.read_csv(path)
    if len(table) < minimum:
        return failed(f"{len(table)} rows; at least {minimum} needed")
    return passed(f"{len(table)} rows, {len(table.columns)} columns")


def check_text(path: Path) -> Verdict:
    words = len(path.read_text(encoding="utf-8").split())
    return passed(f"{words:,} words") if words else failed("empty")


@dataclass(frozen=True)
class Output:
    name: str
    task: str
    check: Callable[[Path], Verdict]


def output_months(*prefixes: str) -> list[int]:
    """Months with any output file named `<prefix><month>`, topped up with the default months to at least two."""
    found = {MONTHS[stem] for prefix in prefixes for path in OUTPUT_DIR.glob(f"{prefix}*")
             if (stem := path.stem.removeprefix(prefix)) in MONTHS}
    return sorted(found if len(found) >= 2 else found | set(DEFAULT_MONTHS))


def t2_months() -> list[int]:
    return output_months("t2_outlook_", "t2_summary_")


def t8_months() -> list[int]:
    return output_months("t8_attractions_", "t8_neighbourhoods_", "t8_summary_")


def deliverables() -> list[Output]:
    """Every output file Tasks 1 to 8 must produce, with its check."""
    outputs = [Output("neighbourhood_month.parquet", "T1", check_incident_table),
               Output("t1_summary.txt", "T1", check_t1_summary)]
    for month in t2_months():
        outputs += [
            Output(month_file("t2_outlook_", month).name, "T2", functools.partial(check_t2_outlook, month=month)),
            Output(month_file("t2_summary_", month, ".md").name, "T2",
                   functools.partial(check_t2_summary, month=month)),
        ]
    outputs += [Output("t3_llm_answers.json", "T3", check_json), Output("t3_comparison.csv", "T3", check_table),
                Output("t3_metrics.txt", "T3", check_text),
                Output("t4_hotels.csv", "T4", check_t4_hotels), Output("t4_nearby.csv", "T4", check_t4_nearby),
                Output("t5_transcripts.md", "T5", check_text), Output("t6_best_months.csv", "T6", check_t6),
                Output("t7_evaluation.csv", "T7", functools.partial(check_table, minimum=20))]
    for month in t8_months():
        outputs += [
            Output(month_file("t8_attractions_", month).name, "T8",
                   functools.partial(check_t8_attractions, month=month)),
            Output(month_file("t8_neighbourhoods_", month).name, "T8",
                   functools.partial(check_t8_neighbourhoods, month=month)),
            Output(month_file("t8_summary_", month, ".md").name, "T8",
                   functools.partial(check_t8_summary, month=month)),
        ]
    return outputs


@functools.cache
def runnable(task: str) -> bool:
    """Whether src/<module>.py runs with `python -m` (has an `if __name__ == "__main__":` block)."""
    path = ROOT_DIR / "src" / f"{TASKS[task]}.py"
    if not path.exists():
        return False
    body = ast.parse(path.read_text(encoding="utf-8")).body
    return any(isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'" for node in body)


def how_to_make(task: str) -> str:
    if task == "T5":
        return "record ≥ 5 chats in the app, one missing a field, one out of scope"
    if not runnable(task):
        return f"src/{TASKS[task]}.py is not implemented yet"
    return f"`./preflight generate {task}`"


def validate(output: Output) -> Verdict:
    path = OUTPUT_DIR / output.name
    if not path.exists():
        return Verdict(FAIL, f"missing: {how_to_make(output.task)}", rebuild=True)
    try:
        return output.check(path)
    except Exception as e:  # noqa: BLE001 - a malformed file or a missing input is this output's result
        return failed(f"could not check: {type(e).__name__}: {e}")


@functools.cache
def validated() -> list[tuple[Output, Verdict]]:
    return [(output, validate(output)) for output in deliverables()]


def outputs_section() -> Section:
    section = Section("Deliverables in outputs/")
    results = validated()
    section.table(["File", "Task", "Check"], [(v.status, [o.name, o.task, v.detail]) for o, v in results])
    if rebuild := sorted({o.task for o, v in results if v.rebuild and runnable(o.task)}):
        section.text(f"Rebuild them with `./preflight generate` ({', '.join(rebuild)}).")
    return section


# ---- Generator ----

def plan(targets: list[str] | None) -> None:
    """One tab-separated line per task: task, state (rebuild, ok, blocked or manual), reason, command.

    Without targets, tasks with missing, invalid or stale outputs are rebuilt. Rebuilding Task 1 rebuilds every task
    that reads its table."""
    reasons: dict[str, list[str]] = {task: [] for task in TASKS}
    for output, verdict in validated():
        if verdict.rebuild:
            kind = ("missing" if not (OUTPUT_DIR / output.name).exists() else "stale" if verdict.status == WARN
                    else "invalid")
            reasons[output.task].append(f"{kind} {output.name}")
    chosen = set(targets) if targets else {task for task in GENERATED if reasons[task] and runnable(task)}
    if "T1" in chosen:
        chosen |= {task for task in READS_T1_TABLE if runnable(task)}
    months = {"T2": t2_months(), "T8": t8_months()}
    for task in GENERATED:
        command = " ".join(["python", "-m", f"src.{TASKS[task]}", *map(str, months.get(task, []))])
        if not runnable(task):
            state, reason, command = "blocked", f"src/{TASKS[task]}.py is not implemented yet", "-"
        elif task in chosen:
            state = "rebuild"
            reason = "; ".join(reasons[task]) or ("reads the rebuilt Task 1 table" if task in READS_T1_TABLE
                                                  and "T1" in chosen else "requested")
        else:
            state, reason = "ok", "outputs present and valid"
        print(f"{task}\t{state}\t{reason}\t{command}")
    print(f"T5\tmanual\t{'; '.join(reasons['T5']) or 'transcripts present'}\t-")


# ---- Live demo ----

@contextlib.contextmanager
def offline():
    """Block every network connection and switch off the LLM client: only cached responses can be used."""
    def blocked(*args, **kwargs):
        raise OSError("network blocked by preflight's offline check")

    task4, task8, llm = module("task4_hotels"), module("task8_attractions"), importlib.import_module("src.utils.llm")
    patches = [(socket.socket, "connect", blocked), (socket, "getaddrinfo", blocked), (llm, "_client", None),
               # nothing is sent, so there is nothing to wait for between calls
               (task4, "XOTELO_MIN_INTERVAL_SECONDS", 0), (task8, "MIN_INTERVAL_SECONDS", 0),
               (task8, "RETRY_WAIT_SECONDS", 0)]
    with contextlib.ExitStack() as stack:
        for target, name, value in patches:
            stack.enter_context(mock.patch.object(target, name, value))
        yield


@dataclass
class Coverage:
    """What the demo can show for one month from the cache alone."""
    t2_summary: str  # "cached", "rejected" (cached, but fails the number check) or "missing"
    hotels: int  # reference-stay rates cached
    listed: int  # hotels in the hotel list (0 if the list itself is not cached)
    check_in: dt.date
    rolling: bool  # the reference stay starts tomorrow, so it changes every day
    places: str  # "cached", "fallback" (prices from t4_hotels.csv) or why it fails
    t8_summary: str  # like t2_summary, or "" if the places failed

    def fetchable(self) -> bool:
        """Whether `warm` can fill a gap: hotel rates, the hotel list, attractions or an LLM summary."""
        return (not self.listed or self.hotels < self.listed or self.places not in ("cached", "fallback")
                or "missing" in (self.t2_summary, self.t8_summary))


def llm_cached(call: Callable[[], str | None]) -> str:
    try:
        return "cached" if call() is not None else "rejected"
    except importlib.import_module("src.utils.llm").LLMError:
        return "missing"


def coverage(month: int) -> Coverage:
    """Call inside offline()."""
    task2, task4, task8 = module("task2_outlook"), module("task4_hotels"), module("task8_attractions")
    check_in, _, nights, guests = reference_stay(month)
    rolling = reference_stay(month, dt.date.today() + dt.timedelta(days=1))[0] != check_in
    t2_summary = llm_cached(lambda: task2.summarise(month, task2.get_lists(month)))
    try:
        keys = task4.load_hotel_listings()["hotel_key"].tolist()
    except task4.XoteloAPIError:
        keys = []
    hotels = 0
    for key in keys:
        with contextlib.suppress(task4.XoteloAPIError):
            task4.get_hotel_rates(key, check_in, nights, guests)
            hotels += 1
    try:
        places, neighbourhoods = task8.recommend(month, APP_BUDGET)
    except module("task5_assistant").TaskUnavailable as e:
        return Coverage(t2_summary, hotels, len(keys), check_in, rolling, str(e), "")
    fallback = places["price_warning"].notna().any() or neighbourhoods["price_warning"].notna().any()
    t8_summary = llm_cached(lambda: task8.summarise(month, places, neighbourhoods))
    return Coverage(t2_summary, hotels, len(keys), check_in, rolling, "fallback" if fallback else "cached", t8_summary)


SUMMARY_CELLS = {"cached": (OK, "✓ cached"), "rejected": (WARN, "✓ cached, fails the number check"),
                 "missing": (WARN, "✗ not cached"), "": (SKIP, "-")}


def coverage_cells(c: Coverage) -> list[tuple[str, str]]:
    stay = f"{c.check_in:%Y-%m-%d}" + (", rolls daily" if c.rolling else "")
    if not c.listed:
        hotels = FAIL, "✗ hotel list not cached"
    else:
        hotels = (OK, f"✓ {c.hotels}/{c.listed} · {stay}") if c.hotels == c.listed else \
            (WARN, f"✗ {c.hotels}/{c.listed} · {stay}")
    places = {"cached": (OK, "✓ cached"), "fallback": (WARN, "△ t4_hotels.csv prices")}.get(
        c.places, (FAIL, f"✗ {shorten(c.places, 40)}"))
    return [SUMMARY_CELLS[c.t2_summary], hotels, places, SUMMARY_CELLS[c.t8_summary]]


def app_test():
    from streamlit.testing.v1 import AppTest
    return AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=120)


def plan_page_cells(coverages: dict[int, Coverage]) -> dict[int, tuple[str, str]]:
    """Render the Plan your trip page for each month; call inside offline()."""
    at = app_test()
    at.run()
    # AppTest can only switch to file pages, and app.py's pages are functions: select the page by its URL path.
    at._page_hash = next(h for h, info in at._registered_pages.items() if info.get("url_pathname") == "plan")
    cells = {}
    for month, c in coverages.items():
        at.session_state["plan_month"] = month
        at.run()
        if not at.exception:
            cells[month] = OK, "✓ renders"
        else:
            expected = c.hotels < c.listed  # app.py does not catch the XoteloAPIError of uncached hotel rates
            cells[month] = ((WARN, "✗ errors offline: hotel rates not cached") if expected
                            else (FAIL, f"✗ {shorten(at.exception[0].value, 60)}"))
    return cells


def coverage_table(coverages: dict[int, Coverage], pages: dict[int, tuple[str, str]] | None = None
                   ) -> list[tuple[str, list]]:
    rows = []
    for month, c in coverages.items():
        cells = coverage_cells(c) + ([pages[month]] if pages else [])
        rows.append((worst(status for status, _ in cells), [calendar.month_abbr[month], *(text for _, text in cells)]))
    return rows


COVERAGE_HEADER = ["Month", "T2 summary", "Hotel rates (reference stay)", "T8 places",
                   f"T8 summary (${APP_BUDGET:.0f})"]

CHAT_REQUESTS = (("Book me something nice in Chicago.", "ask"),  # Appendix B: missing dates and budget
                 ("What's the safest hotel in Miami?", "decline"))  # Appendix B: a city the system does not cover


def send_chat(assistant: ModuleType, message: str):
    """A fresh chat page after sending `message`, and any error the LLM extraction raised on the way."""
    errors = []
    real_extract = assistant.extract

    def spy(*args, **kwargs):
        try:
            return real_extract(*args, **kwargs)
        except Exception as e:
            errors.append(e)
            raise

    at = app_test()
    with mock.patch.object(assistant, "extract", spy):
        at.run()
        at.chat_input[0].set_value(message).run()
    return at, errors


def chat_rows() -> list[tuple[str, list]]:
    """Send Appendix B's missing-field and out-of-scope requests through the chat page, live."""
    assistant = module("task5_assistant")
    rows = []
    for message, expected in CHAT_REQUESTS:
        at, errors = send_chat(assistant, message)
        label = f"“{message}”"
        if at.exception:
            rows.append((FAIL, [label, f"the chat page raised: {shorten(at.exception[0].value, 50)}"]))
            continue
        if errors:
            # an unreachable Groq is a service outage; anything else (a rejected key, a bad reply) is ours to fix
            unreachable = isinstance(errors[0].__cause__, groq.APIConnectionError)
            rows.append((WARN if unreachable else FAIL, [label, f"LLM call failed: {shorten(str(errors[0]), 55)}"]))
            continue
        reply, fields = at.session_state["messages"][-1], at.session_state["fields"]
        if expected == "ask":
            ok = any(fields.get(key) is None for key in assistant.REQUIRED.get(fields.get("intent"), ()))
            outcome = "asks for the missing details" if ok else "should ask for the missing details"
        else:
            ok = fields == {}  # a declined request leaves the details collected so far (none) unchanged
            outcome = "declines" if ok else "should decline"
        ok = ok and not reply["tables"]
        rows.append((OK if ok else FAIL, [label, f"{outcome}: “{shorten(reply['content'], 75 - len(outcome))}”"]))
    return rows


def service_rows(fresh: bool) -> list[tuple[str, list]]:
    rows = []
    if config.GROQ_API_KEY:
        status, text = check_groq_key(config.GROQ_API_KEY, fresh)
    else:
        status, text = FAIL, "GROQ_API_KEY is not set"
    rows.append((status, ["Groq", "chat requests, uncached summaries", text]))

    entry = probe("xotelo", f"{config.XOTELO_URL}/list",
                  params={"location_key": config.XOTELO_LOCATION_KEY, "limit": 1}, fresh=fresh)
    if entry["status"] == 200 and body_dict(entry).get("result") and not body_dict(entry).get("error"):
        status, text = OK, f"answering ({answered(entry)})"
    elif entry["status"] is None:
        status, text = WARN, f"{entry['error']}: live searches fall back to cached prices"
    else:
        status, text = WARN, f"answered {entry['status']}: {api_error(entry)}"
    rows.append((status, ["Xotelo", "live hotel search (demo step 2)", text]))

    entry = probe("overpass", f"{config.OVERPASS_URL.rsplit('/', 1)[0]}/status", fresh=fresh)
    if entry["status"] == 200:
        slots = re.search(r"(\d+) slots? available now", str(entry["body"]))
        status, text = OK, f"answering ({answered(entry)}); {slots[1] if slots else 0} slots free"
    else:
        status, text = WARN, entry.get("error") or f"answered {entry['status']}"
    rows.append((status, ["Overpass", "attractions not cached yet", text]))

    entry = socrata_probe(config.SOCRATA_APP_TOKEN, fresh)
    status, text = (OK, f"answering ({answered(entry)})") if entry["status"] == 200 else \
        (WARN, entry.get("error") or f"answered {entry['status']}: {api_error(entry)}")
    rows.append((status, ["Chicago Data Portal", "a Task 1 rebuild only", text]))
    return rows


def packages_row() -> tuple[str, list]:
    imported = {alias.name.split(".")[0] for tree in code_trees().values() for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for tree in code_trees().values() for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.module and not node.level}
    third_party = sorted(imported - set(sys.stdlib_module_names) - {"src"})
    if missing := [name for name in third_party if importlib.util.find_spec(name) is None]:
        return FAIL, ["Python packages", f"missing {', '.join(missing)}: run `uv sync`"]
    return OK, ["Python packages", f"all {len(third_party)} third-party packages the code imports are installed"]


def lock_row() -> tuple[str, list]:
    result = subprocess.run(["uv", "lock", "--check", "--offline"], cwd=ROOT_DIR, capture_output=True, text=True,
                            check=False)
    if result.returncode:
        return WARN, ["uv.lock", "out of date with pyproject.toml: run `uv lock` and `uv sync`"]
    return OK, ["uv.lock", "matches pyproject.toml"]


def port_row() -> tuple[str, list]:
    with socket.socket() as sock:
        busy = sock.connect_ex(("127.0.0.1", 8501)) == 0
    if busy:
        return WARN, ["Port 8501", "in use (an old `streamlit run`?): the app would open on another port"]
    return OK, ["Port 8501", "free for `streamlit run app.py`"]


def git_row() -> tuple[str, list]:
    lines = git("status", "--porcelain").splitlines()
    changed = [line[3:] for line in lines if not line.startswith("??")]
    untracked = [line[3:] for line in lines if line.startswith("??")]
    extra = f"; {plural(len(untracked), 'untracked file')}" if untracked else ""
    if changed:
        more = ", …" if len(changed) > 1 else ""
        return WARN, ["Committed code", f"{plural(len(changed), 'file')} not committed: {changed[0]}{more}{extra}"]
    return OK, ["Committed code", f"no uncommitted changes to tracked files{extra}"]


def java_row() -> tuple[str, list]:
    try:
        output = subprocess.run(["java", "-version"], capture_output=True, text=True, check=False).stderr
    except FileNotFoundError:
        return WARN, ["Java", "not installed: only needed to rebuild Task 1 with Spark"]
    version = re.search(r'version "(\d+)(?:\.(\d+))?', output)
    major = int(version[2]) if version and version[1] == "1" else int(version[1]) if version else 0
    if major < 17:
        return WARN, ["Java", f"version {major or 'unknown'}: Spark 4 needs Java 17 or newer (Task 1 rebuild only)"]
    return OK, ["Java", f"version {major}, enough for Spark (Task 1 rebuild only)"]


def demo_section(fresh: bool) -> Section:
    section = Section("Live demo")
    section.table(["Check", "Result"], [safe(packages_row, "Python packages"), safe(lock_row, "uv.lock"),
                                        safe(port_row, "Port 8501"), safe(git_row, "Committed code"),
                                        safe(java_row, "Java")])
    section.table(["Service", "Needed for", "Result"], service_rows(fresh))
    try:
        section.table(["Chat request (Appendix B)", "Reply"], chat_rows())
    except Exception as e:  # noqa: BLE001 - AppTest failing to drive the page is itself the result
        section.table(["Chat request (Appendix B)", "Reply"], [(FAIL, ["chat page", f"could not run: {e}"])])
    try:
        with offline():
            coverages = {month: coverage(month) for month in range(1, 13)}
            pages = plan_page_cells(coverages)
        section.table([*COVERAGE_HEADER, "Plan page"], coverage_table(coverages, pages))
    except Exception as e:  # noqa: BLE001 - e.g. the Task 1 table is missing, so the task modules do not import
        section.table(["Months"], [(FAIL, [f"could not run the offline check: {type(e).__name__}: {e}"])])
    section.text("The month table runs with the network blocked and the LLM switched off: it is what the demo can "
                 "still show if a service is down. △: Task 8 falls back to the prices saved in t4_hotels.csv "
                 "(possibly for other dates). Errors offline: app.py stops with an error when Xotelo is down and the "
                 "month's hotel rates are not cached. `./preflight warm` fetches what is missing; a stay that rolls "
                 "daily starts tomorrow, so warm it again on the demo day. The demo must run the committed code.")
    return section


def warm(months: list[int], dry_run: bool) -> int:
    """Fetch the hotel rates and LLM summaries the demo months are missing (with the tasks' own caching)."""
    with offline():
        coverages = {month: coverage(month) for month in months}
    todo = [month for month in months if coverages[month].fetchable()]
    if dry_run:
        section = Section("Demo cache")
        section.table(COVERAGE_HEADER, coverage_table(coverages))
        rates = sum(coverages[m].listed - coverages[m].hotels for m in todo)
        summaries = sum((coverages[m].t2_summary == "missing") + (coverages[m].t8_summary == "missing") for m in todo)
        fetch = [f"{plural(rates, 'hotel rate')} (1 s apart, about {math.ceil(rates * 1.3 / 60)} min)"] if rates else []
        fetch += [f"up to {plural(summaries, 'LLM summary')}"] if summaries else []
        section.text(f"To fetch for {plural(len(todo), 'month')}: {' and '.join(fetch) or 'attractions'}."
                     if todo else "Every month works from the cache.")
        print(section.render())
        return EXIT_CODES[WARN if todo else OK]

    task2, task4, task8 = module("task2_outlook"), module("task4_hotels"), module("task8_attractions")
    errors = (task4.XoteloAPIError, importlib.import_module("src.utils.llm").LLMError,
              module("task5_assistant").TaskUnavailable)
    failures = 0
    for month in todo:
        print(f"{calendar.month_name[month]}", flush=True)
        try:
            check_in, _, nights, guests = reference_stay(month)
            keys = task4.load_hotel_listings()["hotel_key"].tolist()
            for done, key in enumerate(keys, 1):
                task4.get_hotel_rates(key, check_in, nights, guests)
                print(f"\r  hotel rates for {check_in}: {done}/{len(keys)}", end="", flush=True)
            print()
            summary = task2.summarise(month, task2.get_lists(month))
            print(f"  T2 summary: {'ready' if summary else 'cached, but it fails the number check'}", flush=True)
            places, neighbourhoods = task8.recommend(month, APP_BUDGET)
            summary = task8.summarise(month, places, neighbourhoods)
            print(f"  T8 summary: {'ready' if summary else 'cached, but it fails the number check'}", flush=True)
        except errors as e:
            failures += 1
            print(f"\n  failed: {e}", flush=True)
    print(f"Done: {len(todo) - failures} of {len(todo)} months filled." if todo else "Nothing to fetch.")
    return EXIT_CODES[FAIL if failures else OK]


# ---- Submission ----

def package_files() -> list[Path]:
    """What the submission ZIP holds: committed files, every output, the API cache (without the raw incident pages),
    the report PDF and the AI transcripts."""
    extra = [*OUTPUT_DIR.rglob("*"), *CACHE_DIR.rglob("*"), *(ROOT_DIR / "ai_transcripts").rglob("*.pdf"),
             *ROOT_DIR.glob("*.pdf")]
    return sorted({path for path in (*tracked_files(), *extra) if path.is_file() and not left_out(path)})


def left_out(path: Path) -> bool:
    parts = path.relative_to(ROOT_DIR).parts
    return (path.name == ".DS_Store" or path.suffix in (".zip", ".crc")
            or (path.name.startswith(".env") and path.name != ".env.example")
            or (parts[:2] in (("data", "raw"), ("data", "processed")) and path.name != ".gitkeep")
            or (parts[:2] == ("data", "cache") and len(parts) > 3 and parts[2] in CACHE_LEFT_OUT))


def known_secrets() -> dict[str, bytes]:
    """Values (8+ characters) of the secret-looking variables in .env, .env.example and the code."""
    in_file = dotenv_values(ROOT_DIR / ".env") if (ROOT_DIR / ".env").exists() else {}
    example = dotenv_values(ROOT_DIR / ".env.example") if (ROOT_DIR / ".env.example").exists() else {}
    names = {name for name in (*in_file, *example, *scan_env()) if SECRET_NAME.search(name)}
    values = {name: os.environ.get(name) or in_file.get(name) or "" for name in names}
    return {name: value.encode() for name, value in values.items() if len(value) >= 8}


def secret_hits(data: bytes, secrets: dict[str, bytes]) -> list[str]:
    hits = [f"the {name} value" for name, value in secrets.items() if value in data]
    values = set(secrets.values())
    return hits + [label for label, pattern in KEY_PATTERNS.items()
                   if any(match[0] not in values for match in pattern.finditer(data))]


def scan_files(paths: list[Path], secrets: dict[str, bytes]) -> list[str]:
    return [f"{rel(path)} ({hit})" for path in paths for hit in secret_hits(path.read_bytes(), secrets)]


def scan_history(secrets: dict[str, bytes]) -> list[str]:
    log = subprocess.run(["git", "log", "--all", "-p", "--no-color", "--no-ext-diff", "--no-textconv"],
                         cwd=ROOT_DIR, capture_output=True, check=True).stdout
    findings, commit, file = {}, "?", "?"  # a dict keeps the first-seen order without repeats
    for line in log.splitlines():
        if line.startswith(b"commit "):
            commit = line[7:15].decode()
        elif line.startswith(b"diff --git "):
            file = line.rsplit(b" b/", 1)[-1].decode(errors="replace")
        else:
            findings.update(dict.fromkeys(f"{hit} in commit {commit} ({file})" for hit in secret_hits(line, secrets)))
    return list(findings)


def secret_rows() -> list[tuple[str, list]]:
    secrets = known_secrets()
    tracked = tracked_files()
    transcripts = sorted(p for p in (ROOT_DIR / "transcripts").glob("*") if p.is_file())
    checks = (("Keys in committed files", lambda: scan_files(tracked, secrets)),
              ("Keys in the git history", lambda: scan_history(secrets)),
              ("Keys in transcripts/ (they become PDFs)", lambda: scan_files(transcripts, secrets)),
              ("Keys in the other ZIP files", lambda: scan_files(sorted(set(package_files()) - set(tracked)), secrets)))
    none_found = f"none found ({len(secrets)} key values; Groq, Google and OpenRouter key formats)"
    rows = []
    for label, scan in checks:
        def row(scan=scan, label=label):
            findings = scan()
            if findings:
                return FAIL, [label, f"found {'; '.join(findings[:4])}{' …' if len(findings) > 4 else ''}"]
            return OK, [label, none_found]
        rows.append(safe(row, label))
    return rows


def env_tracked_row() -> tuple[str, list]:
    tracked = [name for name in git("ls-files", ".env", ".env.*").split() if name != ".env.example"]
    if tracked:
        return FAIL, ["`.env` not committed", f"committed: {', '.join(tracked)} (remove them and rotate the keys)"]
    return OK, ["`.env` not committed", ".env is ignored by git; .env.example is committed"]


def example_secrets_row() -> tuple[str, list]:
    path = ROOT_DIR / ".env.example"
    if not path.exists():
        return FAIL, ["`.env.example`", "missing: the spec wants one with empty values"]
    filled = [name for name, value in dotenv_values(path).items() if SECRET_NAME.search(name) and value]
    if filled:
        return FAIL, ["`.env.example`", f"values for {', '.join(filled)}: keys must be empty"]
    return OK, ["`.env.example`", "key values are empty"]


def readme_row() -> tuple[str, list]:
    path = ROOT_DIR / "README.md"
    if not path.exists():
        return FAIL, ["README.md", "missing: it must explain install, environment variables and how to run everything"]
    text = path.read_text(encoding="utf-8")
    needs = (("install steps", r"uv sync|pip install"), ("`streamlit run app.py`", r"streamlit run app\.py"))
    problems = [what for what, pattern in needs if not re.search(pattern, text)]
    warnings = ["still marked WIP"] if re.search(r"\bWIP\b", text[:600]) else []
    runs = [f"src.{TASKS[task]}" for task in GENERATED if runnable(task)]
    if missing := [name for name in runs if f"python -m {name}" not in text]:
        warnings.append(f"no run command for {', '.join(missing)}")
    if missing := [name for name, var in scan_env().items() if var.users and name not in text]:
        warnings.append(f"does not mention {', '.join(missing)}")
    if problems or warnings:
        return FAIL if problems else WARN, ["README.md", "; ".join([f"no {p}" for p in problems] + warnings)]
    return OK, ["README.md", "install, environment variables, every task's run command and the app"]


def report_row() -> tuple[str, list]:
    pdfs = sorted(ROOT_DIR.glob("*.pdf"))
    draft = ROOT_DIR / "REPORT.md"
    placeholders = len(REPORT_PLACEHOLDER.findall(draft.read_text(encoding="utf-8"))) if draft.exists() else 0
    left = f"; {placeholders} placeholders left in REPORT.md" if placeholders else ""
    if not pdfs:
        return FAIL, ["Report PDF", f"no PDF yet (`pandoc REPORT.md -o REPORT.pdf`){left}"]
    names = ", ".join(f"{p.name} ({size(p.stat().st_size)})" for p in pdfs)
    return (WARN if placeholders else OK), ["Report PDF", names + left]


def transcripts_row() -> tuple[str, list]:
    folder = ROOT_DIR / "ai_transcripts"
    pdfs = sorted(folder.glob("*.pdf")) if folder.exists() else []
    raw = sorted((ROOT_DIR / "transcripts").glob("*.md"))
    if not pdfs:
        hint = f" ({len(raw)} chats in transcripts/)" if raw else ""
        return FAIL, ["ai_transcripts/", f"missing: one `<Member>-<Tool>-<NN>.pdf` per AI chat{hint}"]
    if misnamed := [p.name for p in pdfs if not TRANSCRIPT_NAME.fullmatch(p.name)]:
        return WARN, ["ai_transcripts/", f"not named `<Member>-<Tool>-<NN>.pdf`: {', '.join(misnamed)}"]
    return OK, ["ai_transcripts/", f"{len(pdfs)} PDFs"]


def deliverables_row() -> tuple[str, list]:
    results = validated()
    bad = [o for o, v in results if v.status == FAIL]
    warned = [o for o, v in results if v.status == WARN]
    if bad:
        tasks = ", ".join(sorted({o.task for o in bad}))
        return FAIL, ["Deliverables", f"{len(bad)} of {len(results)} missing or invalid ({tasks}): see outputs"]
    if warned:
        tasks = ", ".join(sorted({o.task for o in warned}))
        return WARN, ["Deliverables", f"all {len(results)} present; {len(warned)} to look at ({tasks})"]
    return OK, ["Deliverables", f"all {len(results)} present and valid"]


def cache_row() -> tuple[str, list]:
    sent = sum(p.stat().st_size for p in package_files() if p.is_relative_to(CACHE_DIR))
    raw = sum(p.stat().st_size for p in (CACHE_DIR / "socrata").rglob("*") if p.is_file())
    text = f"{size(sent)} in the ZIP (limit {MAX_CACHE_MB} MB); {size(raw)} of raw incident pages left out"
    return (OK if sent < MAX_CACHE_MB * 1024 ** 2 else FAIL), ["API cache", text]


def pins(requirements: str) -> set[str]:
    return set(re.findall(r"^([A-Za-z0-9_.-]+==[^\s;]+)", requirements, re.MULTILINE))


def requirements_row() -> tuple[str, list]:
    path = ROOT_DIR / "requirements.txt"
    if not path.exists():
        return WARN, ["requirements.txt", "missing (the README offers `pip install -r requirements.txt`)"]
    exported = subprocess.run(["uv", "export", "--format", "requirements-txt", "--no-hashes", "--no-header",
                               "--no-emit-project", "--frozen"], cwd=ROOT_DIR, capture_output=True, text=True,
                              check=True).stdout
    if differ := pins(exported) ^ pins(path.read_text(encoding="utf-8")):
        changed = len({pin.split("==")[0] for pin in differ})
        return WARN, ["requirements.txt", (f"{changed} packages differ from uv.lock: "
                                           "`uv export --format requirements-txt --no-hashes -o requirements.txt`")]
    return OK, ["requirements.txt", "matches uv.lock"]


def zip_row() -> tuple[str, list]:
    archives = sorted(ROOT_DIR.glob("*-GP2.zip"))
    if not archives:
        return SKIP, ["ZIP", f"not built yet: `./preflight package <group>` builds GroupNN-{CITY}-GP2.zip"]
    problems, built = [], []
    for archive in archives:
        if not re.fullmatch(rf"Group\d{{2}}-{CITY}-GP2\.zip", archive.name):
            problems.append(f"{archive.name} is not named GroupNN-{CITY}-GP2.zip")
        # members sit in one top folder; left_out() only looks at the path's parts
        if bad := [n for n in zipfile.ZipFile(archive).namelist() if left_out(ROOT_DIR.joinpath(*Path(n).parts[1:]))]:
            problems.append(f"{archive.name} holds {bad[0]}")
        mtime = dt.datetime.fromtimestamp(archive.stat().st_mtime, dt.timezone.utc)
        built.append(f"{archive.name} ({size(archive.stat().st_size)}, built {ago(mtime)})")
    if problems:
        return FAIL, ["ZIP", "; ".join(problems)]
    return OK, ["ZIP", ", ".join(built)]


def submission_section() -> Section:
    section = Section("Submission")
    section.table(["Check", "Result"], [
        safe(env_tracked_row, "`.env` not committed"), safe(example_secrets_row, "`.env.example`"), *secret_rows(),
        safe(readme_row, "README.md"), safe(report_row, "Report PDF"), safe(transcripts_row, "ai_transcripts/"),
        safe(deliverables_row, "Deliverables"), safe(cache_row, "API cache"),
        safe(requirements_row, "requirements.txt"),
        safe(git_row, "Committed code"), safe(zip_row, "ZIP"),
    ])
    return section


def package(group: int, dry_run: bool) -> Section:
    name = f"Group{group:02d}-{CITY}-GP2"
    files, tracked = package_files(), set(tracked_files())
    section = Section(f"Submission ZIP: {name}.zip")
    parts = (("Code, README, reference data (committed)", lambda p: p in tracked and not p.is_relative_to(OUTPUT_DIR)),
             ("outputs/", lambda p: p.is_relative_to(OUTPUT_DIR)),
             ("API cache", lambda p: p.is_relative_to(CACHE_DIR)),
             ("Report PDF", lambda p: p.parent == ROOT_DIR and p.suffix == ".pdf"),
             ("ai_transcripts/", lambda p: p.is_relative_to(ROOT_DIR / "ai_transcripts")))
    rows = []
    for label, belongs in parts:
        chosen = [p for p in files if belongs(p)]
        rows.append((OK if chosen else WARN, [label, len(chosen), size(sum(p.stat().st_size for p in chosen))]))
    section.table(["Contents", "Files", "Size"], rows)
    secrets = known_secrets()
    if leaks := scan_files(files, secrets):
        keys = FAIL, ["Keys", f"found in {'; '.join(leaks[:4])}: the ZIP is not written"]
    else:
        keys = OK, ["Keys", f"none found ({len(secrets)} key values; Groq, Google and OpenRouter key formats)"]
    section.table(["Check", "Result"], [keys])
    left = [f"`data/cache/{folder}/` ({why})" for folder, why in CACHE_LEFT_OUT.items()
            if (CACHE_DIR / folder).exists()]
    section.text("Left out: `.env`, `data/raw/` and `data/processed/` (the full raw incident data), "
                 + ", ".join(left) + ".")
    if git("status", "--porcelain", "--untracked-files=no").strip():
        section.text("The working tree has uncommitted changes: the ZIP holds them, the repository does not.")
    in_zip = set(files)
    untracked = [name for name in git("ls-files", "--others", "--exclude-standard").splitlines()
                 if not left_out(ROOT_DIR / name) and ROOT_DIR / name not in in_zip]
    if untracked:
        section.text("Not in the ZIP because git does not track them: " + ", ".join(f"`{n}`" for n in untracked) + ".")
    if not dry_run and section.status() != FAIL:
        archive = ROOT_DIR / f"{name}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
            for path in files:
                zipped.write(path, f"{name}/{rel(path)}")
        section.text(f"Wrote `{archive.name}` ({size(archive.stat().st_size)}, {len(files)} files).")
    return section


# ---- Command line ----

SECTIONS: dict[str, Callable[[argparse.Namespace], Section]] = {
    "env": lambda args: env_section(args.fresh),
    "data": lambda args: data_section(),
    "outputs": lambda args: outputs_section(),
    "demo": lambda args: demo_section(args.fresh),
    "submission": lambda args: submission_section(),
    "package": lambda args: package(args.group, args.dry_run),
}


def month_number(text: str) -> int:
    """argparse type for months: a list default with `choices` trips argparse, which checks the whole list."""
    if not text.isdigit() or not 1 <= int(text) <= 12:
        raise argparse.ArgumentTypeError(f"{text!r} is not a month number from 1 to 12")
    return int(text)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tools.preflight", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("env", "demo"):
        commands.add_parser(name).add_argument("--fresh", action="store_true", help="probe again; do not reuse probes")
    for name in ("data", "outputs", "submission"):
        commands.add_parser(name)
    commands.add_parser("plan").add_argument("--targets", nargs="+", choices=GENERATED)
    warm_parser = commands.add_parser("warm")
    warm_parser.add_argument("months", nargs="*", type=month_number, default=list(range(1, 13)), metavar="MONTH")
    warm_parser.add_argument("--dry-run", action="store_true")
    package_parser = commands.add_parser("package")
    package_parser.add_argument("--group", type=int, choices=range(1, 100), required=True, metavar="N")
    package_parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.getLogger("streamlit").setLevel(logging.ERROR)

    if args.command == "plan":
        plan(args.targets)
        return
    if args.command == "warm":
        sys.exit(warm(args.months, args.dry_run))
    with contextlib.redirect_stdout(sys.stderr):  # task code prints progress; stdout carries only the report
        section = SECTIONS[args.command](args)
    print(section.render())
    sys.exit(EXIT_CODES[section.status()])


if __name__ == "__main__":
    main()
