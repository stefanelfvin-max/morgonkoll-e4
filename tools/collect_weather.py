"""Hämtar aktuella mätvärden från Trafikverkets vägväderstationer längs E4
och lägger till dem i en CSV-fil per månad (data/weather-ÅÅÅÅ-MM.csv).

Körs av GitHub Actions, som i praktiken bara startar skriptet ungefär en gång
i timmen. Därför hämtas alla mätningar från de senaste två timmarna
(WeatherObservation), inte bara den senaste. Samma mätning sparas bara en
gång, så överlappet mellan körningarna gör inget.

Om historikfrågan skulle misslyckas sparas bara den senaste mätningen,
som förut.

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

# Hur långt bakåt varje körning hämtar. Ska vara längre än det längsta
# glappet mellan två körningar (just nu upp till ca 1,5 timme).
HISTORY = "-0.02:00:00"   # dagar.timmar:minuter:sekunder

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


def post(api_key, query_body):
    query = f"""
<REQUEST>
  <LOGIN authenticationkey="{api_key}" />
{query_body}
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
    return result


def fetch_points(api_key):
    """Stationerna i sökrutan, var och en med sin senaste mätning."""
    result = post(api_key, f"""  <QUERY objecttype="WeatherMeasurepoint" schemaversion="2.1">
    <FILTER>
      <WITHIN name="Geometry.WGS84" shape="box" value="{BBOX}" />
    </FILTER>
  </QUERY>""")
    return result.get("WeatherMeasurepoint", [])


def fetch_history(api_key, ids):
    """Alla mätningar från de senaste två timmarna för stationerna i ids."""
    eq = "\n".join(f'        <EQ name="Measurepoint.Id" value="{i}" />' for i in ids)
    result = post(api_key, f"""  <QUERY objecttype="WeatherObservation" schemaversion="2.1">
    <FILTER>
      <AND>
        <GT name="Sample" value="$dateadd({HISTORY})" />
        <OR>
{eq}
        </OR>
      </AND>
    </FILTER>
  </QUERY>""")
    return result.get("WeatherObservation", [])


def with_retry(func, *args, attempts=3, wait_s=20):
    """Försöker igen om Trafikverket inte svarar – enstaka hack ska inte ge rött kryss."""
    for attempt in range(1, attempts + 1):
        try:
            return func(*args)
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


def to_row(obs, station, collected_at):
    return {
        "sample_time": obs.get("Sample"),
        "station": station,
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
    points = with_retry(fetch_points, api_key)
    wanted = [p for p in points if (p.get("Name") or "").strip().lower() in STATIONS]
    names = {p.get("Id"): p.get("Name") for p in wanted}
    print(f"Hämtade {len(points)} stationer, {len(wanted)} i listan")

    # Den senaste mätningen per station – den har vi alltid
    rows = [
        to_row(p["Observation"], p.get("Name"), collected_at)
        for p in wanted
        if (p.get("Observation") or {}).get("Sample")
    ]

    # Plus allt från de senaste två timmarna. Går det inte, nöjer vi oss med ovan.
    try:
        history = with_retry(fetch_history, api_key, list(names), attempts=2)
        for obs in history:
            mp = obs.get("Measurepoint") or {}
            station = names.get(mp.get("Id")) or mp.get("Name")
            if station and obs.get("Sample"):
                rows.append(to_row(obs, station, collected_at))
        print(f"Historik: {len(history)} mätningar")
    except Exception as e:
        print(f"Historiken gick inte att hämta, sparar bara senaste mätningen: {e}")

    rows.sort(key=lambda r: (r["sample_time"], r["station"]))

    added = 0
    seen_by_path = {}
    for row in rows:
        month = row["sample_time"][:7]  # "2026-12"
        path = os.path.join(out_dir, "data", f"weather-{month}.csv")
        os.makedirs(os.path.dirname(path), exist_ok=True)

        # Läs en gång per fil vilka mätningar som redan finns
        if path not in seen_by_path:
            seen = set()
            if os.path.exists(path):
                with open(path, newline="", encoding="utf-8") as f:
                    seen = {(r["station"], r["sample_time"]) for r in csv.DictReader(f)}
            seen_by_path[path] = seen
        seen = seen_by_path[path]

        key = (row["station"], row["sample_time"])
        if key in seen:
            continue
        seen.add(key)

        exists = os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            if not exists:
                writer.writeheader()
            writer.writerow(row)
        added += 1

    print(f"Nya rader: {added}")


if __name__ == "__main__":
    main()
