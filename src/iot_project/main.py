"""
Golemio waste stations -> local XML + ThingsBoard.

Tracked parameters per container:
    fill level, timestamp, next collection date, waste category

.env:
    GOLEMIO_API_KEY=...
    TB_HOST=thingsboard.cloud        # or your server
    TB_PORT=1883
    TB_GATEWAY_TOKEN=...             # access token of a device with "Is gateway" enabled

Install:
    pip install requests python-dotenv paho-mqtt
"""
import os
import sys
import json
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests
import paho.mqtt.client as mqtt
from dotenv import load_dotenv

# ==========================================
# 1. CONFIGURATION
# ==========================================

load_dotenv()

API_KEY = os.getenv("GOLEMIO_API_KEY")
TB_HOST = os.getenv("TB_HOST")
TB_PORT = int(os.getenv("TB_PORT", "1883"))
TB_TOKEN = os.getenv("TB_GATEWAY_TOKEN")

if not API_KEY:
    sys.exit("GOLEMIO_API_KEY not found in .env")

URL = "https://api.golemio.cz/v2/sortedwastestations"
HEADERS = {"X-Access-Token": API_KEY, "Accept": "application/json"}

PARAMS = {"latlng": "50.124935,14.457204", "range": 1000, "limit": 5}

OUTPUT_DIR = "waste_station_data"
XML_FILE = os.path.join(OUTPUT_DIR, "waste_stations.xml")
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ==========================================
# 2. FETCH ALL STATIONS (paginated)
# ==========================================

print("Fetching waste station data...")

all_features = []
offset = 0

while True:
    response = requests.get(
        URL, headers=HEADERS,
        params={**PARAMS, "offset": offset}, timeout=30,
    )
    response.raise_for_status()
    features = response.json().get("features", [])
    if not features:
        break
    all_features.extend(features)
    print(f"Retrieved {len(all_features)} stations...")
    if len(features) < PARAMS["limit"]:
        break
    offset += PARAMS["limit"]

print(f"Total stations retrieved: {len(all_features)}")


# ==========================================
# 3. EXTRACT + SAVE AS XML
# ==========================================

def add(parent, tag, value):
    if value is not None:
        ET.SubElement(parent, tag).text = str(value)


def to_ms(iso):
    """ISO timestamp -> epoch milliseconds (now if missing/invalid)."""
    try:
        return int(datetime.fromisoformat(
            iso.replace("Z", "+00:00")).timestamp() * 1000)
    except (AttributeError, ValueError):
        return int(time.time() * 1000)


root = ET.Element("wasteStations", {
    "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
})

tb_telemetry = {}   # device name -> [ {ts, values} ]
tb_attributes = {}  # device name -> {attrs}

for feature in all_features:
    props = feature.get("properties", {})
    coords = (feature.get("geometry") or {}).get("coordinates") or [None, None]
    lon = coords[0]
    lat = coords[1] if len(coords) > 1 else None

    st = ET.SubElement(root, "station", {"id": str(props.get("id"))})
    add(st, "name", props.get("name"))
    add(st, "latitude", lat)
    add(st, "longitude", lon)

    for c in props.get("containers", []):
        m = c.get("last_measurement") or {}
        cleaning = c.get("cleaning_frequency") or {}

        fill = m.get("percent_calculated")
        timestamp = m.get("measured_at_utc")
        next_pick = cleaning.get("next_pick")
        category = (c.get("trash_type") or {}).get("description")

        ce = ET.SubElement(st, "container", {"id": str(c.get("container_id"))})
        add(ce, "waste_category", category)
        add(ce, "fill_level", fill)
        add(ce, "timestamp", timestamp)
        add(ce, "next_collection", next_pick)

        # Only containers with a sensor reading go to ThingsBoard
        if c.get("is_monitored") and fill is not None:
            dev = f"waste_{c.get('container_id')}"
            values = {"fill_level": fill}
            if next_pick is not None:
                values["next_collection"] = str(next_pick)
            tb_telemetry[dev] = [{"ts": int(time.time() * 1000), "values": {
                **values,
                "measured_at": timestamp or "",
            }}]
            tb_attributes[dev] = {
                "waste_category": category,
                "station_name": props.get("name"),
                "latitude": lat,
                "longitude": lon,
            }

ET.indent(root)
ET.ElementTree(root).write(XML_FILE, encoding="utf-8", xml_declaration=True)
print(f"Saved XML: {XML_FILE}")


# ==========================================
# 4. PUSH TO THINGSBOARD (MQTT gateway API)
# ==========================================

if not (TB_HOST and TB_TOKEN):
    print("TB_HOST / TB_GATEWAY_TOKEN not set - skipping ThingsBoard upload.")
elif not tb_telemetry:
    print("No monitored containers with measurements - nothing to upload.")
else:
    connected = {"rc": None}


    def on_connect(client, userdata, flags, reason_code, properties):
        connected["rc"] = reason_code
        print("MQTT connect result:", reason_code)


    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(TB_TOKEN)
    client.on_connect = on_connect
    client.connect(TB_HOST, TB_PORT, keepalive=60)
    client.loop_start()

    for _ in range(100):  # wait up to 10 s for the login result
        if connected["rc"] is not None:
            break
        time.sleep(0.1)

    if connected["rc"] is None or connected["rc"].is_failure:
        print("Could not log in to ThingsBoard - check TB_GATEWAY_TOKEN and that the container is fully started.")
    else:
        for topic, payload in (("v1/gateway/attributes", tb_attributes),
                               ("v1/gateway/telemetry", tb_telemetry)):
            info = client.publish(topic, json.dumps(payload), qos=1)
            info.wait_for_publish(timeout=15)
            print(f"{topic}: {'ok' if info.is_published() else 'NOT confirmed'}")
        print(f"Sent {len(tb_telemetry)} containers to ThingsBoard.")

    client.loop_stop()
    client.disconnect()
print("DONE!")