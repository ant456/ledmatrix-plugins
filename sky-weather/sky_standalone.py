"""Standalone data source: no Home Assistant required.

Used by manager.py whenever ``ha_token`` is empty -- the expected case for
a gift device at someone else's house, who will never set up Home
Assistant. Produces exactly the same shapes sky_data.py's HA-backed
fetch_state()/fetch_forecast() do (reusing its parsing functions directly),
so sky_render.py needs no changes at all regardless of where the data
came from.

Sources, all free and keyless:
* Open-Meteo (api.open-meteo.com)  current conditions + hourly/daily forecast
* api.weather.gov                  active NWS alerts for this point (US only;
                                    silently empty elsewhere, same as HA path
                                    when the alerts sensor is missing)
* ipapi.co                         best-effort IP geolocation, only used if
                                    the plugin's own config has no
                                    latitude/longitude set
* sky_astro.sun_altaz              sun position -- already computed locally
                                    from lat/lon/time, no network call at all
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import sky_astro as astro
import sky_data as data

UTC = timezone.utc

# WMO weather codes (Open-Meteo) -> this plugin's HA-style condition vocabulary
# (see sky_data.CONDITIONS). https://open-meteo.com/en/docs -- "WMO Weather code"
_WMO_COND = {
    0: "sunny", 1: "sunny", 2: "partlycloudy", 3: "cloudy",
    45: "fog", 48: "fog",
    51: "rainy", 53: "rainy", 55: "rainy",
    56: "snowy-rainy", 57: "snowy-rainy",
    61: "rainy", 63: "rainy", 65: "pouring",
    66: "snowy-rainy", 67: "snowy-rainy",
    71: "snowy", 73: "snowy", 75: "snowy", 77: "snowy",
    80: "rainy", 81: "rainy", 82: "pouring",
    85: "snowy", 86: "snowy",
    95: "lightning-rainy", 96: "lightning-rainy", 99: "lightning-rainy",
}


def _wmo_cond(code: Any, is_day: Any = 1) -> str:
    c = _WMO_COND.get(int(data.num(code) or -1), "")
    if c == "sunny" and not is_day:
        return "clear-night"
    return c


def _get_json(url: str, timeout: float = 12.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "ledmatrix-sky-weather (standalone mode)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed, well-known public APIs
        return json.load(r)


def geolocate_by_ip() -> Optional[Tuple[float, float, str]]:
    """Best-effort (lat, lon, tz) from the gift device's own internet
    connection -- only used when no latitude/longitude is configured, so a
    recipient with no idea what coordinates to enter still gets a working
    display out of the box. None on any failure (manager.py just retries
    next poll)."""
    try:
        j = _get_json("https://ipapi.co/json/", timeout=6.0)
        lat, lon = data.num(j.get("latitude")), data.num(j.get("longitude"))
        if lat is None or lon is None:
            return None
        return lat, lon, str(j.get("timezone") or "")
    except Exception:  # noqa: BLE001 - best-effort only
        return None


def fetch_state(lat: float, lon: float) -> Dict[str, Any]:
    """Current conditions + sun position + US alerts. Same return shape as
    sky_data.fetch_state()."""
    out: Dict[str, Any] = {}

    j = _get_json(
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,apparent_temperature,"
        "precipitation,weather_code,is_day,cloud_cover,pressure_msl,"
        "wind_speed_10m,wind_direction_10m,wind_gusts_10m,uv_index"
        "&temperature_unit=fahrenheit&wind_speed_unit=mph&precipitation_unit=inch"
    )
    cur = j.get("current") or {}
    # Re-shape into the same {"state": ..., "attributes": {...}} an HA
    # weather entity would have, so sky_data.parse_now() can parse it as-is.
    fake_ha_state = {
        "state": _wmo_cond(cur.get("weather_code"), cur.get("is_day", 1)),
        "attributes": {
            "temperature": cur.get("temperature_2m"),
            "apparent_temperature": cur.get("apparent_temperature"),
            "temperature_unit": "F",
            "humidity": cur.get("relative_humidity_2m"),
            "cloud_coverage": cur.get("cloud_cover"),
            "wind_speed": cur.get("wind_speed_10m"),
            "wind_gust_speed": cur.get("wind_gusts_10m"),
            "wind_speed_unit": "mph",
            "wind_bearing": cur.get("wind_direction_10m"),
            "uv_index": cur.get("uv_index"),
            "pressure": cur.get("pressure_msl"),
            "pressure_unit": "hPa",
        },
    }
    out["now"] = data.parse_now(fake_ha_state)

    now_utc = datetime.now(UTC)
    try:
        alt, az = astro.sun_altaz(now_utc, lat, lon)
        out["sun_elev"], out["sun_az"] = alt, az
    except Exception:  # noqa: BLE001
        out["sun_elev"] = out["sun_az"] = None

    try:
        alerts_j = _get_json(f"https://api.weather.gov/alerts/active?point={lat},{lon}")
        features = alerts_j.get("features") or []
        fake_attrs = {"alerts": [
            {
                "event": (f.get("properties") or {}).get("event"),
                "severity": (f.get("properties") or {}).get("severity"),
                "headline": (f.get("properties") or {}).get("headline"),
                "ends": (f.get("properties") or {}).get("ends") or (f.get("properties") or {}).get("expires"),
                "urgency": (f.get("properties") or {}).get("urgency"),
            }
            for f in features if isinstance(f, dict)
        ]}
        out["alerts"] = data.parse_alerts(fake_attrs)
        out["alerts_ok"] = True
    except Exception:  # noqa: BLE001 - no NWS coverage (outside the US) is not an error
        out["alerts"], out["alerts_ok"] = [], False

    return out


def fetch_forecast(lat: float, lon: float, kind: str) -> List[Dict[str, Any]]:
    """Same return shape as sky_data.fetch_forecast()."""
    daily = kind == "daily"
    if daily:
        j = _get_json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,wind_speed_10m_max,uv_index_max,precipitation_sum"
            "&temperature_unit=fahrenheit&wind_speed_unit=mph&precipitation_unit=inch&timezone=auto"
        )
        block = j.get("daily") or {}
        times = block.get("time") or []
        items = [
            {
                "datetime": t,
                "condition": _wmo_cond(_at(block.get("weather_code"), i)),
                "temperature": _at(block.get("temperature_2m_max"), i),
                "templow": _at(block.get("temperature_2m_min"), i),
                "precipitation_probability": _at(block.get("precipitation_probability_max"), i),
                "wind_speed": _at(block.get("wind_speed_10m_max"), i),
                "precipitation": _at(block.get("precipitation_sum"), i),
                "uv_index": _at(block.get("uv_index_max"), i),
            }
            for i, t in enumerate(times)
        ]
    else:
        j = _get_json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&hourly=temperature_2m,weather_code,is_day,precipitation_probability,"
            "wind_speed_10m,precipitation,uv_index"
            "&temperature_unit=fahrenheit&wind_speed_unit=mph&precipitation_unit=inch&timezone=auto"
        )
        block = j.get("hourly") or {}
        times = block.get("time") or []
        items = [
            {
                "datetime": t,
                "condition": _wmo_cond(_at(block.get("weather_code"), i), _at(block.get("is_day"), i, 1)),
                "temperature": _at(block.get("temperature_2m"), i),
                "precipitation_probability": _at(block.get("precipitation_probability"), i),
                "wind_speed": _at(block.get("wind_speed_10m"), i),
                "precipitation": _at(block.get("precipitation"), i),
                "uv_index": _at(block.get("uv_index"), i),
            }
            for i, t in enumerate(times)
        ]
    return data.parse_forecast(items, daily)


def _at(seq: Any, i: int, default: Any = None) -> Any:
    try:
        return seq[i]
    except (TypeError, IndexError):
        return default
