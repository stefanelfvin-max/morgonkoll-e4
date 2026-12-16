"""Hämtar aktuella mätvärden från Trafikverkets vägväderstationer längs E4
och lägger till dem i en CSV-fil per månad (data/weather-ÅÅÅÅ-MM.csv).

Körs av GitHub Actions var tionde minut. Samma mätning sparas bara en gång,
även om skriptet körs flera gånger innan stationen rapporterat nytt värde.

Användning:  python collect_weather.py <mapp där data/ ska ligga>
API-nyckeln läses från miljövariabeln TRAFIKVERKET_KEY.
"""

import csv
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

ENDPOINT = "https://api.trafikinfo.trafikverket.se/v2/data.json"

# Samma sökruta och stationer som i index.html
BBOX = "16.70 58.65, 17.66 59.205"
STATIONS = {"svärta", "brohagen", "lillsjön", "järna", "södertälje"}

COLUMNS = [
    "sample_time",      # mättid från stationen (svensk tid med tidszon)
    "station",
    "air_temp",         # °C
    "surface_temp",     # °C
    "dewpoint",         # °C
    "grip",             # 0–0.82, tom om stationen saknar sensor
    "visibility_m",
    "precipitation",    # Trafikverkets kod, t.ex. no, rain, snow
    "surface_ice",      # True/False
    "surface_snow",
    "surface_water",
    "water_depth_mm",   # vattendjup på vägbanan (bara stationer med vägbanesensor)
    "ice_depth_mm",
    "snow_depth_mm",    # snödjup som vattenmängd
    "humidity_pct",     # relativ luftfuktighet
    "rain_10min_mm",    # regnmängd senaste 10 min
    "precip_10min_mm",  # total nederbörd senaste 10 min (regn + snö som vatten)
    "wind_avg_10min",   # m/s
    "wind_max_10min",   # byvind, m/s
    "collected_at",     # när skriptet hämtade värdet (UTC)
]


def fetch(api_key):
    query = f"""
<REQUEST>
  <LOGIN authenticationkey="{api_key}" />
  <QUERY objecttype="WeatherMeasurepoint" schemaversion="2.1">
    <FILTER>
      <WITHIN name="Geometry.WGS84" shape="box" value="{BBOX}" />
    </FILTER>
  </QUERY>
</REQUEST>"""
    req = urllib.request.Request(
        ENDPOINT,
        data=query.encode("utf-8"),
        headers={"Content-Type": "text/xml"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as res:
        data = json.load(res)
    result = data["RESPONSE"]["RESULT"][0]
    if "ERROR" in result:
        raise RuntimeError(result["ERROR"].get("MESSAGE", result["ERROR"]))
    return result.get("WeatherMeasurepoint", [])


def fetch_with_retry(api_key, attempts=3, wait_s=20):
    """Försöker igen om Trafikverket inte svarar – enstaka hack ska inte ge rött kryss."""
    for attempt in range(1, attempts + 1):
        try:
            return fetch(api_key)
        except Exception as e:
            print(f"Försök {attempt} av {attempts} misslyckades: {e}")
            if attempt == attempts:
                raise
            time.sleep(wait_s)


def value(obj, *path):
    """Plockar ut ett nästlat värde, eller None om något led saknas."""
    for key in path:
        if not isinstance(obj, dict) or key not in obj:
            return None
        obj = obj[key]
    return obj


def to_row(point, collected_at):
    obs = point.get("Observation") or {}
    return {
        "sample_time": obs.get("Sample"),
        "station": point.get("Name"),
        "air_temp": value(obs, "Air", "Temperature", "Value"),
        "surface_temp": value(obs, "Surface", "Temperature", "Value"),
        "dewpoint": value(obs, "Air", "Dewpoint", "Value"),
        "grip": value(obs, "Surface", "Grip", "Value"),
        "visibility_m": value(obs, "Air", "VisibleDistance", "Value"),
        "precipitation": value(obs, "Weather", "Precipitation"),
        "surface_ice": value(obs, "Surface", "Ice"),
        "surface_snow": value(obs, "Surface", "Snow"),
        "surface_water": value(obs, "Surface", "Water"),
        "water_depth_mm": value(obs, "Surface", "WaterDepth", "Value"),
        "ice_depth_mm": value(obs, "Surface", "IceDepth", "Value"),
        "snow_depth_mm": value(obs, "Surface", "SnowDepth", "WaterEquivalent", "Value"),
        "humidity_pct": value(obs, "Air", "RelativeHumidity", "Value"),
        "rain_10min_mm": value(obs, "Aggregated10minutes", "Precipitation", "RainSum", "Value"),
        "precip_10min_mm": value(obs, "Aggregated10minutes", "Precipitation", "TotalWaterEquivalent", "Value"),
        "wind_avg_10min": value(obs, "Aggregated10minutes", "Wind", "SpeedAverage", "Value"),
        "wind_max_10min": value(obs, "Aggregated10minutes", "Wind", "SpeedMax", "Value"),
        "collected_at": collected_at,
    }


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    api_key = os.environ.get("TRAFIKVERKET_KEY")
    if not api_key:
        sys.exit("TRAFIKVERKET_KEY saknas")

    collected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    points = fetch_with_retry(api_key)

    rows = [
        to_row(p, collected_at)
        for p in points
        if (p.get("Name") or "").strip().lower() in STATIONS
        and (p.get("Observation") or {}).get("Sample")
    ]
    print(f"Hämtade {len(points)} stationer, {len(rows)} i listan")

    added = 0
    for row in rows:
        month = row["sample_time"][:7]  # "2026-12"
        path = os.path.join(out_dir, "data", f"weather-{month}.csv")
        os.makedirs(os.path.dirname(path), exist_ok=True)

        # Läs vilka mätningar som redan finns, så att inget sparas två gånger
        seen = set()
        exists = os.path.exists(path)
        if exists:
            with open(path, newline="", encoding="utf-8") as f:
                seen = {(r["station"], r["sample_time"]) for r in csv.DictReader(f)}
        if (row["station"], row["sample_time"]) in seen:
            continue

        with open(path, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            if not exists:
                writer.writeheader()
            writer.writerow(row)
        added += 1

    print(f"Nya rader: {added}")


if __name__ == "__main__":
    main()
