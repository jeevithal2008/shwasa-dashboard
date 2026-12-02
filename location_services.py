"""
SHWASA - Nearest Station & Location Lookup Service
1. Reads the user's latest GPS coordinates from `location_records`.
2. Computes great-circle distance (km) to Bengaluru stations in `stations`.
3. Selects the nearest station with a valid (non-null) PM2.5 reading from `environmental_readings`.
4. Uses an hourly cache check so live CPCB + Open-Meteo fetching runs once per hour
   unless manually refreshed.
"""

import math
from datetime import datetime, timedelta, timezone

try:
    from database import get_connection, initialize_database
except ModuleNotFoundError:
    # pyrefly: ignore[missing-import]
    from Database import get_connection, initialize_database

try:
    from cpcb_fetcher import IST, fetch_and_store_all_stations
except ImportError:
    IST = timezone(timedelta(hours=5, minutes=30))
    fetch_and_store_all_stations = None

__all__ = [
    "haversine_km",
    "get_latest_location",
    "ensure_hourly_env_data",
    "find_nearest_station_with_pm25",
    "get_nearby_air_quality",
]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two (lat, lon) points."""
    earth_radius_km = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * earth_radius_km * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def get_latest_location(conn) -> dict | None:
    """Return the most recent GPS coordinate row from `location_records`."""
    row = conn.execute(
        """
        SELECT id, timestamp, latitude, longitude
        FROM location_records
        WHERE latitude IS NOT NULL AND longitude IS NOT NULL
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "timestamp": row["timestamp"],
        "latitude": float(row["latitude"]),
        "longitude": float(row["longitude"]),
    }

def ensure_hourly_env_data(force_refresh: bool = False) -> dict:
    """
    Fetch Open-Meteo data only if `force_refresh` is True or no valid PM2.5
    reading exists for the current IST hour. Keeps 5-minute GPS updates fast.
    """
    if fetch_and_store_all_stations is None:
        return {"fetched": False, "reason": "cpcb_fetcher unavailable"}

    initialize_database()
    conn = get_connection()
    try:
        now_ist = datetime.now(IST)
        current_hour_str = now_ist.strftime("%Y-%m-%d %H:00:00")

        if not force_refresh:
            existing = conn.execute(
                """
                SELECT 1 FROM environmental_readings
                WHERE pm25 IS NOT NULL
                  AND timestamp >= ?
                LIMIT 1
                """,
                (current_hour_str,),
            ).fetchone()
            if existing is not None:
                return {
                    "fetched": False,
                    "reason": "fresh_hourly_cache",
                    "current_hour_ist": current_hour_str,
                }
    finally:
        conn.close()

    rows = fetch_and_store_all_stations()
    inserted_count = sum(1 for r in rows if r.get("inserted"))
    return {
        "fetched": True,
        "reason": "manual_refresh" if force_refresh else "new_hour_needed",
        "inserted_count": inserted_count,
        "station_count": len(rows),
    }

def find_nearest_station_with_pm25(
    user_lat: float, user_lon: float, conn=None
) -> dict | None:
    """
    Find the nearest station to `(user_lat, user_lon)` that has a non-null `pm25`
    reading in `environmental_readings`. Falls back to the next closest active
    station if the closest station's PM2.5 is currently NULL.
    """
    owns_conn = conn is None
    if owns_conn:
        initialize_database()
        conn = get_connection()

    try:
        stations = conn.execute(
            """
            SELECT station_id, station_name, latitude, longitude, cpcb_site_code
            FROM stations
            WHERE latitude IS NOT NULL AND longitude IS NOT NULL
            """
        ).fetchall()

        ranked = []
        for st in stations:
            dist_km = haversine_km(
                user_lat, user_lon, float(st["latitude"]), float(st["longitude"])
            )

            valid_reading = conn.execute(
                """
                SELECT timestamp, pm25, temperature, humidity, wind_speed, wind_direction
                FROM environmental_readings
                WHERE station_id = ? AND pm25 IS NOT NULL
                ORDER BY timestamp DESC, id DESC
                LIMIT 1
                """,
                (st["station_id"],),
            ).fetchone()

            ranked.append({
                "station_id": st["station_id"],
                "station_name": st["station_name"],
                "cpcb_site_code": st["cpcb_site_code"],
                "distance_km": round(dist_km, 2),
                "valid_reading": dict(valid_reading) if valid_reading else None,
            })

        ranked.sort(key=lambda item: item["distance_km"])
        if not ranked:
            return None

        closest_any = ranked[0]
        for candidate in ranked:
            if candidate["valid_reading"] is not None:
                vr = candidate["valid_reading"]
                return {
                    "station_id": candidate["station_id"],
                    "station_name": candidate["station_name"],
                    "cpcb_site_code": candidate["cpcb_site_code"],
                    "distance_km": candidate["distance_km"],
                    "pm25": float(vr["pm25"]),
                    "temperature": vr["temperature"],
                    "humidity": vr["humidity"],
                    "wind_speed": vr["wind_speed"],
                    "wind_direction": vr["wind_direction"],
                    "reading_timestamp": vr["timestamp"],
                    "fallback_used": candidate["station_id"] != closest_any["station_id"],
                    "closest_station_name": closest_any["station_name"],
                }

        return None
    finally:
        if owns_conn:
            conn.close()


def get_nearby_air_quality(force_refresh: bool = False) -> dict:
    """
    High-level helper for `app.py`:
    1. Ensures hourly CPCB + Open-Meteo data is present (once per hour unless forced).
    2. Reads the latest GPS record from `location_records`.
    3. Returns the nearest station's live PM2.5 and weather.
    """
    refresh_info = ensure_hourly_env_data(force_refresh=force_refresh)

    initialize_database()
    conn = get_connection()
    try:
        latest_loc = get_latest_location(conn)
        if not latest_loc:
            return {
                "status": "no_gps",
                "message": "Start GPS tracking to detect nearby PM2.5.",
                "refresh_info": refresh_info,
            }

        match = find_nearest_station_with_pm25(
            latest_loc["latitude"], latest_loc["longitude"], conn=conn
        )
        if not match:
            return {
                "status": "no_pm25_data",
                "message": "No valid PM2.5 readings found in database yet.",
                "user_location": latest_loc,
                "refresh_info": refresh_info,
            }

        return {
            "status": "ok",
            "user_location": latest_loc,
            "station": match,
            "refresh_info": refresh_info,
        }
    finally:
        conn.close()


if __name__ == "__main__":
    print(get_nearby_air_quality(force_refresh=False))