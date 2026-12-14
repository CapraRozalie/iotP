# Waste station collector

Collects live data about Prague's sorted-waste containers from the
[Golemio API](https://api.golemio.cz/docs/openapi/) and exports it every 5 minutes to:

- **an XML file**, `waste_station_data/waste_stations.xml` (all stations and containers), and
- **ThingsBoard**, over MQTT: one device per sensor-equipped container, with its fill level,
  ready for dashboards.

For every container it tracks the **fill level**, the **measurement time**, the **next
collection date** and the **waste category**.

```mermaid
flowchart LR
    G[Golemio API<br/>sortedwastestations] -- HTTPS, paginated --> C[collector<br/>python -m iot_project.main]
    C -- atomic write --> X[(waste_stations.xml)]
    C -- MQTT gateway API --> T[ThingsBoard<br/>devices waste_&lt;id&gt;]
    T --> D[Dashboard]
```

## How it works

Each run (every `INTERVAL_SECONDS`, default 300 s):

1. **Fetch**: `golemio.py` pages through all stations within `GOLEMIO_RANGE` metres of
   `GOLEMIO_LATLNG`. It retries on 429/5xx errors and connection problems, and stops with an
   error after `GOLEMIO_MAX_PAGES` pages.
2. **Validate and flatten**: `models.py` checks the JSON with pydantic. A malformed station or
   container is logged and skipped, not fatal. The result is one `ContainerReading` per container.
3. **Export**: `service.py` runs each exporter independently, so if ThingsBoard is down the XML
   is still written.
   - `exporters/xml_exporter.py` writes the XML through a temporary file, so readers never see a
     half-written file.
   - `exporters/thingsboard.py` publishes the monitored containers that have a fill level, in
     batches of 10 devices, and waits for every message to be confirmed.

`main.py` loops until SIGTERM or Ctrl+C. A failed run is logged and the next interval tries
again, so the loop never dies.

| Path | Purpose |
|---|---|
| `src/iot_project/config.py` | Settings from environment and `.env` (pydantic-settings) |
| `src/iot_project/golemio.py` | HTTP client: retries, timeouts, pagination |
| `src/iot_project/models.py` | API models and `to_readings()` |
| `src/iot_project/exporters/` | XML and ThingsBoard exporters |
| `src/iot_project/service.py` | One run: fetch, map, export |
| `src/iot_project/main.py` | Entrypoint: logging, loop, signals |
| `tests/` | Unit and end-to-end tests (no network needed) |

## Quick start (Docker)

**Requirements:** Linux (or macOS) with `git`, `make`, `sudo`, Docker Engine with the Compose
plugin, and a [Golemio API key](https://api.golemio.cz/api-keys). On Windows, see
[Windows](#windows) first.

> **Linux and Docker Desktop:** use the native Docker Engine (`docker context use default`).
> With Docker Desktop's file sharing, ThingsBoard cannot access its `799:799`-owned data
> folder and fails with `Permission denied` (see [Troubleshooting](#troubleshooting)).

### 1. Set up

```bash
git clone <repo-url> iot-project && cd iot-project
make setup
```

`make setup` is safe to run again at any time: it never overwrites `.env` or existing data. It:

- creates `.env` from `.env.example`
- creates ThingsBoard's data folders `~/.mytb-data` and `~/.mytb-logs`, owned by uid `799`
  (ThingsBoard's user). This step **asks for your sudo password**.
- creates `waste_station_data/` for the XML output
- checks that Docker is usable and that the Docker context isn't Docker Desktop

Then edit `.env` and set `GOLEMIO_API_KEY`. Leave `TB_GATEWAY_TOKEN` empty for now; it comes
in step 3.

### 2. Start ThingsBoard and the collector

```bash
make up
make logs        # Ctrl+C to stop following
```

`make up` first re-runs the checks and stops with a clear message if something is missing. It
then builds the collector to run as your own uid/gid, so it can write `waste_station_data/`.
Without `make`, run `scripts/setup.sh --check`, then
`HOST_UID=$(id -u) HOST_GID=$(id -g) docker compose up -d --build`.

Until the token is set, every run logs `TB_HOST / TB_GATEWAY_TOKEN not set - skipping
ThingsBoard upload` and `Run OK ... exported to xml`. The XML is already being written.
ThingsBoard takes 1–2 minutes to start the first time.

### 3. Create the gateway device in ThingsBoard

1. Open <http://localhost:8080> and log in as the tenant administrator. On a fresh install
   that's `tenant@thingsboard.org` / `tenant`; change the password.
2. Go to **Entities → Devices → + → Add new device**:
   - Name: e.g. `golemio-gateway`. Don't start it with `waste`: ThingsBoard's name filter treats
     `_` as a wildcard, so the gateway would show up in the `containers` alias below.
   - Tick **Is gateway**. This is required: the collector uses the gateway API to create one
     device per container.
   - Click **Add**.
3. Open the new device and click **Copy access token**.
4. Put the token in `.env` as `TB_GATEWAY_TOKEN=...`, then run:

   ```bash
   make up          # recreates the collector with the new .env
   make logs        # wait for "Run OK ... exported to xml, thingsboard"
   ```

Devices named `waste_<container_id>` now appear under **Entities → Devices**.

### 4. Build the dashboard

Each container device has:

| Kind | Key | Example |
|---|---|---|
| Telemetry | `fill_level` | `45` (percent) |
| Telemetry | `next_collection` | `2026-12-04` |
| Telemetry | `measured_at` | `2026-11-03T17:29:01.000Z` (when the sensor measured) |
| Attribute (client) | `waste_category` | `Kovy` |
| Attribute (client) | `station_name` | `Krausova 604` |
| Attribute (client) | `latitude`, `longitude` | `50.1417`, `14.5076` |

1. **Dashboards → + → Create new dashboard**, e.g. "Waste containers", then open it and click
   **Edit**.
2. **Entity aliases** (the alias icon in the toolbar):
   - `containers`: filter type **Entity name**, type **Device**, name starts with `waste_`.
     This matches all container devices.
   - `one_container`: filter type **Single entity**, type **Device**, then pick one
     `waste_...` device. For click-through from a table, use **Entity from dashboard state**
     instead.
3. **Widgets** (**+ Add widget**):
   - **Radial gauge** (Analogue gauges): alias `one_container`, data key `fill_level`, range
     0–100, units `%`.
   - **Time series chart** (Charts): alias `one_container` (or `containers` to compare them),
     data key `fill_level`, time window e.g. the last 7 days.
   - Optional: **Entities table** on `containers` with the columns `fill_level`,
     `waste_category`, `station_name` and `next_collection`.
4. **Save**. A new point arrives every 5 minutes, but the value only changes when a sensor
   reports. The `measured_at` key shows when that last happened.

### Everyday commands

```bash
make up      # build (for your uid) and start everything
make logs    # follow the collector logs
make down    # stop everything (data is kept in ~/.mytb-data)
```

## Windows

Run the project inside Linux on your Windows machine: an Ubuntu virtual machine (recommended) or
WSL2. Native Windows (PowerShell) is not supported, because `make setup` needs Linux tools and
ThingsBoard's database cannot run on a Windows folder.

### Option A: Ubuntu virtual machine (recommended)

1. Install a hypervisor: VirtualBox, VMware Workstation Player or Hyper-V.
2. Create an Ubuntu 24.04 VM (Desktop is easiest) with at least **4 GB RAM**, **2 CPUs** and
   **20 GB disk**. ThingsBoard alone uses about 2 GB of memory.
3. Inside the VM, install Docker Engine following
   [Docker's Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/), then let your
   user run it without `sudo`:

   ```bash
   sudo usermod -aG docker $USER     # then log out and back in
   sudo apt install -y git make
   ```

4. Follow the [Quick start](#quick-start-docker) inside the VM.

Things to know:

- **Keep the project on the VM's own disk** (e.g. `~/iot-project`). Not in a VirtualBox or VMware
  shared folder (`/media/sf_...`, `/mnt/hgfs/...`): those don't support the `799:799` owner that
  ThingsBoard needs.
- **Opening the dashboard:** ThingsBoard listens only on the VM's own `localhost`. Use a browser
  inside the VM (Ubuntu Desktop), or tunnel it from Windows and open `http://localhost:8080`
  there:

  ```bash
  ssh -L 8080:localhost:8080 <user>@<vm-ip>    # run in Windows PowerShell; needs SSH in the VM
  ```

- **Data is collected only while the VM is running.** After a pause or reboot, both containers
  restart by themselves.

### Option B: WSL2

1. In PowerShell as administrator: `wsl --install`, then reboot. This installs Ubuntu.
2. Install Docker Engine inside Ubuntu as in option A, step 3. Alternatively, use Docker Desktop
   with "WSL integration" enabled for Ubuntu; if ThingsBoard then fails with
   `initdb ... Permission denied`, switch to Docker Engine inside Ubuntu.
3. In the Ubuntu terminal, clone the project into your Linux home (`~/`), **not** under
   `/mnt/c/...`, and follow the [Quick start](#quick-start-docker).
4. Open `http://localhost:8080` in your normal Windows browser; WSL forwards it.

## Running locally (without Docker)

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
make install             # creates .venv from uv.lock (runtime + dev tools)
make once                # one run, then exit (exit code 0 = success, 1 = a step failed)
make run                 # loop every INTERVAL_SECONDS; Ctrl+C to stop cleanly
```

When ThingsBoard runs in Docker, keep `TB_HOST=localhost` in `.env`: port 1883 is published on
`127.0.0.1`. Don't run the local loop and the Docker collector at the same time, or every
reading reaches ThingsBoard twice.

Options: `python -m iot_project.main [--once] [-v|--verbose] [--version]`.
Exit codes: `0` success, `1` a run step failed (`--once`), `2` invalid configuration,
`130` forced stop (second Ctrl+C or SIGTERM during a run).

## Configuration

Set these in `.env` or as environment variables. `.env.example` lists them all.

| Variable | Default | Description |
|---|---|---|
| `GOLEMIO_API_KEY` | **required** | Golemio API key |
| `GOLEMIO_URL` | `https://api.golemio.cz/v2/sortedwastestations` | API endpoint |
| `GOLEMIO_LATLNG` | `50.124935,14.457204` | Centre point, `lat,lng` |
| `GOLEMIO_RANGE` | `1000` | Search radius in metres |
| `GOLEMIO_PAGE_LIMIT` | `5` | Stations per page |
| `GOLEMIO_MAX_PAGES` | `100` | Safety stop: error if there are more pages |
| `HTTP_CONNECT_TIMEOUT` | `10` | Seconds to connect to Golemio |
| `HTTP_READ_TIMEOUT` | `120` | Seconds to wait for a Golemio response |
| `TB_HOST` | *(empty)* | ThingsBoard host; empty means no upload. Compose sets `thingsboard` |
| `TB_PORT` | `1883` | ThingsBoard MQTT port |
| `TB_GATEWAY_TOKEN` | *(empty)* | Access token of the gateway device; empty means no upload |
| `OUTPUT_DIR` | `waste_station_data` | Folder for `waste_stations.xml` |
| `INTERVAL_SECONDS` | `300` | Seconds between runs, start to start |

## XML output

```xml
<?xml version='1.0' encoding='utf-8'?>
<wasteStations fetched_at="2026-12-14T18:24:52+00:00">
  <station id="251">
    <name>Krausova 604</name>
    <latitude>50.141753958661766</latitude>
    <longitude>14.50767979348467</longitude>
    <container id="42952">
      <waste_category>Kovy</waste_category>
      <fill_level>45</fill_level>
      <timestamp>2026-11-03T17:29:01.000Z</timestamp>
      <next_collection>2026-12-04</next_collection>
    </container>
  </station>
</wasteStations>
```

Elements without a value are left out; for example, unmonitored containers have no
`fill_level` or `timestamp`.

## Development and testing

```bash
make check       # lint + typecheck + test; run before committing
make format      # auto-fix lint issues and reformat
make help        # list all targets
```

The tests need no network, `.env` or ThingsBoard. They use a saved API response
(`tests/fixtures/golemio_sample.json`), mocks, and small local HTTP servers. They include an
end-to-end test that starts the real collector process and stops it with SIGTERM and SIGINT.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Collector: `Cannot reach ThingsBoard at thingsboard:1883: Connection refused` | ThingsBoard is still starting (1–2 min). The next run will succeed. If it persists, check `docker compose logs thingsboard`. |
| Collector: `ThingsBoard login failed: Not authorized` | Wrong `TB_GATEWAY_TOKEN`. Copy it again from the device, then run `docker compose up -d collector`. |
| Connected, but no `waste_...` devices appear | The device doesn't have **Is gateway** ticked. Edit the device and enable it, or create a new gateway device and use its token. |
| `docker compose up`: port 8080 or 1883 `already in use` | Another ThingsBoard is running, e.g. an old `mytb` container: `docker stop mytb && docker rm mytb`. |
| ThingsBoard log: `initdb ... /data/db: Permission denied` | The data folder isn't owned by `799:799`, or you're on Docker Desktop. Run `docker compose down`, then `make setup` (it fixes the owner and flags Docker Desktop), then `make up`. |
| Collector: `PermissionError` writing `waste_station_data/waste_stations.xml` | The image was built for another uid. Rebuild with `make up`, or `HOST_UID=$(id -u) HOST_GID=$(id -g) docker compose up -d --build`. If Docker created `waste_station_data/` as root, run `sudo chown $(id -u):$(id -g) waste_station_data` first. |
| `Fetching from Golemio failed: ... Read timed out` | Golemio is slow. Each page is retried once more after a read timeout, and the next run tries again. Raise `HTTP_READ_TIMEOUT` if it happens often. |
| `Fetching from Golemio failed: 401` / `403` | Missing or invalid `GOLEMIO_API_KEY`. |
| `More than 100 full pages` | `GOLEMIO_RANGE` is very large. Raise `GOLEMIO_MAX_PAGES` if that many stations are expected. |
| `Skipping invalid container ...` warnings | The API returned a malformed record. It's skipped and the rest of the run continues. |
| Readings arrive in ThingsBoard twice | Two collectors are running, e.g. an old cron job or `make run` alongside Docker. Check `crontab -l` and `pgrep -af iot_project`. |
| `scripts/setup.sh`: `$'\r': command not found` | The repo was cloned with Windows line endings. Clone it again from inside Linux (VM or WSL), or run `sed -i 's/\r$//' scripts/setup.sh`. |
| `docker compose build`: `error getting credentials ... gpg: decryption failed` | Docker's credential store (`pass`) is locked. Re-initialise it with a new GPG key (`pass init <key-id>`), or remove `credsStore` from `~/.docker/config.json`. |
