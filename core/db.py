"""
Mock CRM built on SQLite.

Tables
  inventory, staff, calendar, customers, leads_history   <- loaded from data/*.csv
  conversations, messages, memory_versions, leads,
  appointments, activity_log                              <- written by the agents
"""
import csv
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, timedelta

import config

_lock = threading.Lock()
_conn = None


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
    return _conn


def q(sql, params=()):
    """Run a SELECT and return a list of dicts."""
    with _lock:
        cur = conn().execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def q1(sql, params=()):
    rows = q(sql, params)
    return rows[0] if rows else None


def x(sql, params=()):
    """Run an INSERT/UPDATE/DELETE and commit."""
    with _lock:
        cur = conn().execute(sql, params)
        conn().commit()
        return cur.lastrowid


SCHEMA = """
CREATE TABLE inventory (
  vin TEXT PRIMARY KEY, stock_no TEXT, year INT, make TEXT, model TEXT, trim TEXT,
  body_type TEXT, condition TEXT, mileage INT, color TEXT, mpg INT, seats INT,
  cargo_cuft INT, tow_lbs INT, features TEXT, list_price INT, floor_price INT,
  days_on_lot INT, status TEXT DEFAULT 'Available');
CREATE TABLE staff (rep_id TEXT PRIMARY KEY, name TEXT, title TEXT);
CREATE TABLE calendar (rep_id TEXT, slot_date TEXT, hour INT, is_booked INT,
  PRIMARY KEY (rep_id, slot_date, hour));
CREATE TABLE customers (customer_id TEXT PRIMARY KEY, name TEXT, email TEXT, phone TEXT,
  last_visit_days_ago INT, looked_at TEXT, notes TEXT);
CREATE TABLE lenders (lender TEXT PRIMARY KEY, new_only INT, apr_excellent REAL, apr_good REAL,
  apr_fair REAL, apr_rebuilding REAL, add_60 REAL, add_72 REAL);
CREATE TABLE leads_history (lead_id TEXT PRIMARY KEY, source TEXT, timeline TEXT,
  budget_known INT, has_trade_in INT, payment_method TEXT, response_time_min INT,
  test_drive_taken INT, converted INT);

CREATE TABLE conversations (id TEXT PRIMARY KEY, created_at REAL, current_agent TEXT,
  status TEXT DEFAULT 'active');
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT,
  role TEXT, agent TEXT, content TEXT, cards TEXT, created_at REAL);
CREATE TABLE memory_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT,
  version INT, source TEXT, memory TEXT, created_at REAL);
CREATE TABLE leads (conversation_id TEXT PRIMARY KEY, name TEXT, score INT, tier TEXT,
  interest TEXT, budget INT, status TEXT, updated_at REAL);
CREATE TABLE appointments (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT,
  customer_name TEXT, rep_id TEXT, rep_name TEXT, slot_date TEXT, hour INT,
  vehicle TEXT, vin TEXT, kind TEXT, created_at REAL);
CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT,
  turn INT, kind TEXT, title TEXT, detail TEXT, ms INT, created_at REAL);
"""


def _read_csv(name):
    with open(os.path.join(config.DATA_DIR, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def init_db(regenerate_data: bool = False):
    """(Re)build the database from the CSV files. Called on startup and on 'Reset demo'."""
    global _conn
    needed = ["inventory.csv", "staff.csv", "staff_calendar.csv", "customers.csv", "leads_history.csv", "lenders.csv"]
    if regenerate_data or not all(os.path.exists(os.path.join(config.DATA_DIR, n)) for n in needed):
        subprocess.run([sys.executable, os.path.join(config.DATA_DIR, "generate.py")], check=True)

    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None
        if os.path.exists(config.DB_PATH):
            os.remove(config.DB_PATH)
    c = conn()
    with _lock:
        c.executescript(SCHEMA)
        for r in _read_csv("inventory.csv"):
            c.execute(
                "INSERT INTO inventory VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'Available')",
                (r["vin"], r["stock_no"], int(r["year"]), r["make"], r["model"], r["trim"],
                 r["body_type"], r["condition"], int(r["mileage"]), r["color"], int(r["mpg"]),
                 int(r["seats"]), int(r["cargo_cuft"]), int(r["tow_lbs"]), r["features"],
                 int(r["list_price"]), int(r["floor_price"]), int(r["days_on_lot"])))
        for r in _read_csv("staff.csv"):
            c.execute("INSERT INTO staff VALUES (?,?,?)", (r["rep_id"], r["name"], r["title"]))
        today = date.today()
        for r in _read_csv("staff_calendar.csv"):
            d = (today + timedelta(days=int(r["day_offset"]))).isoformat()
            c.execute("INSERT INTO calendar VALUES (?,?,?,?)",
                      (r["rep_id"], d, int(r["hour"]), int(r["is_booked"])))
        for r in _read_csv("customers.csv"):
            c.execute("INSERT INTO customers VALUES (?,?,?,?,?,?,?)",
                      (r["customer_id"], r["name"], r["email"], r["phone"],
                       int(r["last_visit_days_ago"]), r["looked_at"], r["notes"]))
        num = lambda v: float(v) if v not in ("", None) else None
        for r in _read_csv("lenders.csv"):
            c.execute("INSERT INTO lenders VALUES (?,?,?,?,?,?,?,?)",
                      (r["lender"], int(r["new_only"]), num(r["apr_excellent"]), num(r["apr_good"]),
                       num(r["apr_fair"]), num(r["apr_rebuilding"]), float(r["add_60"]), float(r["add_72"])))
        for r in _read_csv("leads_history.csv"):
            c.execute("INSERT INTO leads_history VALUES (?,?,?,?,?,?,?,?,?)",
                      (r["lead_id"], r["source"], r["timeline"], int(r["budget_known"]),
                       int(r["has_trade_in"]), r["payment_method"], int(r["response_time_min"]),
                       int(r["test_drive_taken"]), int(r["converted"])))
        c.commit()


# ----------------------------------------------------------------- helpers

def log_activity(conversation_id, turn, kind, title, detail=None, ms=None):
    x("INSERT INTO activity_log (conversation_id, turn, kind, title, detail, ms, created_at) "
      "VALUES (?,?,?,?,?,?,?)",
      (conversation_id, turn, kind, title, json.dumps(detail, default=str) if detail is not None else None,
       ms, time.time()))


def add_message(conversation_id, role, content, agent=None, cards=None):
    x("INSERT INTO messages (conversation_id, role, agent, content, cards, created_at) VALUES (?,?,?,?,?,?)",
      (conversation_id, role, agent, content, json.dumps(cards) if cards else None, time.time()))


def save_memory(conversation_id, memory: dict, source: str):
    row = q1("SELECT MAX(version) AS v FROM memory_versions WHERE conversation_id=?", (conversation_id,))
    version = (row["v"] or 0) + 1
    x("INSERT INTO memory_versions (conversation_id, version, source, memory, created_at) VALUES (?,?,?,?,?)",
      (conversation_id, version, source, json.dumps(memory), time.time()))
    return version


def latest_memory(conversation_id):
    row = q1("SELECT memory, version, source FROM memory_versions WHERE conversation_id=? "
             "ORDER BY version DESC LIMIT 1", (conversation_id,))
    if not row:
        return None, 0, None
    return json.loads(row["memory"]), row["version"], row["source"]
