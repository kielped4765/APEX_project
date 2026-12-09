# APEX: Telemetry Simulation and Monitoring

APEX is a development/demo project for generating aircraft-style telemetry, storing it in SQLite, exposing it through a FastAPI service, and viewing it in a Streamlit dashboard.

The recommended Docker Compose setup runs a Python telemetry simulator, API, and dashboard. The simulator currently generates synthetic data; it does not connect to a real aircraft or run the native C++ engine.

## What Runs in Docker Compose

| Service | Technology | Purpose | Host address |
| --- | --- | --- | --- |
| `simulator` | Python, SQLite | Generates 198 synthetic telemetry records, about one record per second, and writes them directly to `telemetry.db`. | No web port |
| `api` | FastAPI, Uvicorn, SQLAlchemy, SQLite | Creates/reads telemetry tables and serves health and telemetry endpoints. | [http://localhost:8000](http://localhost:8000) |
| `dashboard` | Streamlit, pandas, NumPy | Requests recent telemetry from the API and refreshes the display every second. | [http://localhost:8501](http://localhost:8501) |

Data flow:

```text
sim_test_pure.py -> telemetry.db -> FastAPI -> Streamlit dashboard
```

The simulator writes to SQLite directly; it does not send records to the API. Compose bind-mounts the project directory into each container, so all three services use the same project `telemetry.db` file. The simulator finishes after its finite batch, so it may show as `Exited (0)` after roughly 3 minutes and 18 seconds; that is expected.

### Other code in this repository

The repository also contains native C++ targets (`apex_engine` and `apex_broker`), Python monitor/ingestion modules, and ML training scripts. The current Compose configuration does **not** build or start those components. The Docker product described above uses `sim_test_pure.py` as its data source. Running `ml/train.py` separately also requires `scikit-learn`, which is not in the container runtime requirements.

## Technology Stack and Dependencies

### Dockerized Python services

The Docker image uses Python 3.10 on Debian slim. Python package dependencies are declared in [`requirements.txt`](requirements.txt):

- FastAPI and Uvicorn — API and ASGI server
- SQLAlchemy — SQLite ORM and database access
- python-dotenv — loads optional values from `.env`
- Streamlit and streamlit-autorefresh — dashboard and periodic refresh
- pandas, NumPy, requests, and joblib — dashboard data handling and optional model-artifact loading
- pytest and httpx — Python tests and HTTP testing

The runtime image also installs `curl` for the API health check and `sqlite3` as a command-line utility. Python's SQLite support itself is built in.

### Host requirements

For the recommended container workflow:

- Docker Desktop with the Docker Compose v2 plugin
- On Windows, WSL 2 and WSL integration enabled for the Linux distribution where you run the commands
- An available host port `8000` and `8501`

You do not need to install Python or the Python packages on the host to use Docker Compose.

For the optional native C++ build, use Linux or WSL with CMake 3.20+, a C++17 compiler, and OpenSSL development files. The broker target links OpenSSL. These C++ executables are separate from the Compose workflow.

## Run with Docker Compose (Recommended)

### 1. Start Docker

Start Docker Desktop and wait until its engine reports that it is running. Keep the engine running while you use the containers; the Docker Desktop window itself can be closed if Docker Desktop continues running in the background.

### 2. Open the project directory

In WSL, change to the project root (adjust the path if your checkout is elsewhere):

```bash
cd /mnt/c/Users/peder/APEX_project
```

Confirm that this directory contains `docker-compose.yml`.

### 3. Build and start the services

```bash
docker compose up --build -d
```

The first build downloads the Python base image and installs dependencies; it can take a few minutes. Later builds may use Docker's cache.

### 4. Check service status

```bash
docker compose ps
```

Expected status:

- `apex_api`: `Up` and `healthy`
- `apex_dashboard`: `Up`
- `apex_simulator`: `Up` while generating records, then possibly `Exited (0)` after its batch completes

### 5. Open the product

- Dashboard: [http://localhost:8501](http://localhost:8501)
- API health: [http://localhost:8000/api/health](http://localhost:8000/api/health)
- Interactive API documentation: [http://localhost:8000/docs](http://localhost:8000/docs)

The dashboard should show telemetry after the simulator has inserted records. Its API connection uses the Compose service name `api` from inside the dashboard container; from your host browser, use `localhost`.

### 6. Verify telemetry from the terminal

The health endpoint should return HTTP 200 and a JSON status. The telemetry endpoint should return a JSON list (which may briefly be empty before records are inserted):

```bash
curl -i http://localhost:8000/api/health
curl -i "http://localhost:8000/api/telemetry/live?limit=5"
```

The API returns up to 50 records by default. Use `limit` to request a different number.

### 7. View logs

```bash
docker compose logs --tail=50 api dashboard simulator
```

To follow one service's logs live, for example:

```bash
docker compose logs -f api
```

Press `Ctrl+C` to stop following logs; this does not stop the containers.

### 8. Stop or restart

Stop and remove the Compose containers and network:

```bash
docker compose down
```

Start the existing images again without rebuilding:

```bash
docker compose up -d
```

The project directory is bind-mounted, and `telemetry.db` is stored there. `docker compose down` does not delete that file.

## Run Locally Without Docker (Optional)

Install Python 3.10 or later, then from the project root create and activate a virtual environment. On Linux/WSL:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows PowerShell, activate with:

```powershell
.\.venv\Scripts\Activate.ps1
```

Start each component in a separate terminal, from the project root:

1. Start the API:

   ```bash
   python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
   ```

2. Start the dashboard:

   ```bash
   streamlit run dashboard/app.py --server.address=127.0.0.1 --server.port=8501
   ```

3. Start the finite telemetry simulator:

   ```bash
   python sim_test_pure.py
   ```

The local dashboard defaults to `http://127.0.0.1:8000` for the API. The simulator and API both use the project-root `telemetry.db`.

## Database and Configuration

- `database/models.py` defines the telemetry and security-event tables.
- On startup, the API creates missing tables in SQLite.
- `config.py` currently sets the database path to `telemetry.db` beside the project code.
- Compose sets a `DATABASE_URL` environment variable, but the current `config.py` does not read that variable; changing it will not change the database path.
- `config.py` loads `.env` and reads `AES_KEY_HEX` and `HMAC_KEY_HEX` for the separate monitor/ingestion code. These keys are not required by the Compose simulator/API/dashboard path. Do not commit real keys or secrets.

## API Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Health check used by Docker Compose |
| `GET` | `/api/telemetry/live?limit=50` | Returns recent telemetry records |
| `GET` | `/docs` | FastAPI interactive API documentation |

## Tests

With the Python dependencies installed locally, run the verifier tests with:

```bash
python -m pytest tests/test_verifier.py
```

## Optional Native C++ Build

The C++ programs are not started by Docker Compose. To build their targets separately on Linux/WSL, install the compiler and libraries:

```bash
sudo apt-get update
sudo apt-get install -y build-essential cmake libssl-dev
```

Then configure and build from the repository root:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel
```

The executables are written under `build/bin/`. The engine and broker use shared memory and a Unix-domain socket; building them does not automatically connect them to the Python Compose services.

## Cybersecurity Controls & Ingestion Verification

The telemetry ingestion endpoint (`POST /api/telemetry/ingest`) enforces cryptographic sender authentication, replay protection, active sensor containment, and strict schema validation before persisting records to SQLite (`TelemetryRecord`, `SecurityEvent`, `QuarantinedSensor`).

### Security & Incident Response Contracts

| Check | Condition | HTTP Status | Audit & State Behavior |
| :--- | :--- | :---: | :--- |
| **Valid Telemetry** | Fresh timestamp + valid HMAC-SHA256 + valid schema | `201` | Inserts `TelemetryRecord` row |
| **Authentication Failure** | Missing or invalid `X-Signature` | `401` | Logs `HMAC_MISMATCH` (`HIGH` / `OPEN`) in `SecurityEvent` |
| **Replay Protection** | `X-Timestamp` outside `REPLAY_WINDOW_SECONDS` | `408` | Logs `REPLAY_DETECTED` (`HIGH` / `OPEN`) in `SecurityEvent` |
| **Active Containment** | Sensor marked active in `QuarantinedSensor` | `403` | Drops packet, freezes `TelemetryRecord` count, logs `QUARANTINED_DROP` |
| **Post-Release Recovery** | Sensor released (`is_active=False`) + valid packet | `201` | Restores normal ingestion and inserts `TelemetryRecord` |
| **Payload & Schema Integrity** | Malformed JSON syntax or invalid field types | `422` | Rejects request via Pydantic validation without writing telemetry |

### Running the Regression & Security Suite

Start the FastAPI service in one terminal:

```bash
uvicorn main:app --host 127.0.0.1 --port 8000

Then in another terminal:

PYTHONPATH=. python tests/test_ingest.py

## Troubleshooting

- **`docker compose` cannot connect to Docker:** Start Docker Desktop and confirm its WSL integration is enabled for your Linux distribution.
- **API is unhealthy:** Check `docker compose logs --tail=100 api`. The health check calls `/api/health`.
- **Dashboard cannot reach API:** In Compose, the dashboard must use `http://api:8000/...`; `127.0.0.1` inside a container refers to that same container.
- **Dashboard shows no records:** Check the simulator logs and call `/api/telemetry/live?limit=5`. The simulator only generates a finite batch.
- **Port is already allocated:** Stop the other process using port `8000` or `8501`, or change the corresponding host-side port mapping in `docker-compose.yml`.
- **Compose warns that `version` is obsolete:** This is a non-fatal warning; modern Compose ignores the legacy `version` field.
