# APEX: Real-Time Telemetry & Monitoring Platform

APEX is a production-grade, real-time telemetry and data-driven monitoring platform. It is architected around a containerized 3-tier microservices stack designed to simulate data generation, process it through a secure backend API, and visualize it dynamically via an interactive dashboard.

---

## Architecture & Services

* **Simulation Engine (`sim_test_pure.py`)**: Acts as the data producer, simulating live telemetry metrics and streaming them directly into the database.
* **FastAPI Backend (`api/main.py`)**: A robust, modular REST API built with FastAPI and SQLAlchemy that manages database sessions, endpoints, and data routing.
* **Streamlit Dashboard (`dashboard/app.py`)**: A modern web interface utilizing live auto-refreshing components to display system health, security metrics, and real-time telemetry.

---

## 🚀 Running via Docker Compose (Recommended)

Thanks to complete containerization, you no longer need multiple terminal windows or complex virtual environment setups. You can launch the entire stack with a single command.

### Prerequisites
* [Docker Desktop](https://www.docker.com/) installed and running (with WSL 2 integration enabled if you are on Windows/WSL).

### Quick Start
1. Open your terminal in the project root directory.
2. Build and launch all three services in the background:
   ```bash
   docker compose up --build -d