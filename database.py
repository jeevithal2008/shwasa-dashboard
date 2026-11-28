
import sqlite3
from pathlib import Path

# Keep the database in the same folder as this file
DB_PATH = Path(__file__).parent / "shwasa.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.executescript("""
    CREATE TABLE IF NOT EXISTS location_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        latitude REAL NOT NULL,
        longitude REAL NOT NULL
    );

    CREATE TABLE IF NOT EXISTS environmental_readings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        station_id TEXT NOT NULL,
        pm25 REAL,
        temperature REAL,
        humidity REAL,
        wind_speed REAL,
        wind_direction REAL
    );

    CREATE TABLE IF NOT EXISTS activity_blocks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        latitude REAL,
        longitude REAL,
        category TEXT,
        pm25 REAL,
        exposure_proxy REAL,
        duration_minutes REAL,
        exposure_complete INTEGER
    );

    CREATE TABLE IF NOT EXISTS stations (
        station_id TEXT PRIMARY KEY,
        station_name TEXT NOT NULL,
        latitude REAL,
        longitude REAL,
        provider TEXT
    );
    """)

    conn.commit()
    conn.close()
