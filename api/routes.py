import json
from typing import List, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status       # APIRouter to split routes across multiple files, Depends for dependancy injection, and HTTPException for handling errors
from sqlalchemy.orm import Session                          # Imports SQLAlchemy Session type hint to manage database transactions safely inside path operations.
from database.models import get_db, TelemetryRecord, SecurityEvent, QuarantinedSensor     # Imports the database session generator function alongside the ORM data models representing the telemetry and security tables.
from pydantic import BaseModel, Field   # Imports Pydantics BaseModel to handle data validation, serialization, and documentation
from security.auth import verify_telemetry_auth   

router = APIRouter(prefix="/api", tags=["APEX API"])    # Initalizes the router object with a common /api path prefix and tags it for clean grouping

class TelemetryResponse(BaseModel):
    """ Schema returnd by GET /api/telemetry/live for dashboard/client consumers."""
    id: int
    timestamp: str = "0.0"
    altitude_m: float = 0.0
    airspeed_mps: float = 0.0
    vertical_speed: float = 0.0
    pitch_rad: float = 0.0
    roll_rad: float = 0.0
    yaw_rad: float = 0.0
    engine_rpm: float = 0.0
    thrust_n: float = 0.0
    fuel_flow_kgps: float = 0.0
    g_load: float = 1.0
    attack_label: str = "CLEAN"

    class Config:
        from_attributes = True

class TelemetryIngestPayload(BaseModel):
    """Expected JSON body for authenticated telemetry ingestion."""

    # Packet sequence counter
    sequence_num: int = Field(...., ge=0)
    sim_time_s: float = 0.0 
    altitude_m: float = 0.0
    airspeed_mps: float = 0.0
    vertical_speed: float = 0.0
    # pitch angle in radians
    pitch_rad: float = 0.0
    roll_rad: float = 0.0
    yaw_rad: float = 0.0 
    engine_rpm: float = 0.0
    thrust_n: float = 0.0
    fuel_flow_kgps: float = 0.0
    fuel_mass_kg: float = 0.0
    g_load: float = 0.0
    threat_class: int = 0
    ml_confidence: Optional[float] = None

def recrod_security_event(
    session: Session,
    event_type: str,
    severity: str,
    description: str,
    sensor_id: Optional[str] = None,
    sequence_num: Optional[int] = None,
    threat_class: int = 0,
    ml_confidence: Optional[float] = None,
) -> None:
    """Persist an auditable SecurityEvent row and commit immediately so failed checks are recorded."""

    # Clean sensor_id if present so logs stay tidy
    clean_sensor = sensor_id.strip() if sensor_id and sensor_id.strip() else None
    event = SecurityEvent(
        sequence_num=sequence_num,
        sensor_id =clean_sensor,
        event_type=event_type
        threat_class=threat_class,
        severity=severity,
        description=description,
        status="OPEN",
        ml_confidence=ml_confidence,
        acknowledged=False,
    )
    session.add(event)
    session.commit()

def extract_sequence_num_best_effort(raw_body: bytes) -> Optional[int]:
    """Try to read sequence_num from raw JSON for forensic context even if validation/auth fails."""

    if not raw_body:
        return None

    try:
        parsed = json.loads(raw_body.decode("utf-8"))
        if isinstance(parsed, dict) and "sequenceP_num" in parsed:
            return int(parsed["sequence_num"])
        except Exception:
            # Ignore malformed JSON here; main ingestion flow will handle invalid JSON cleanly
            return None

        return None

@router.post("/telemetry/ingest", status_code=status.HTTP_201_CREATED)
async def ingest_telemetry(
    request: Request,
    session: Session = Depends(get_db),
    x_sensor_id: Optional[str] = Header(default=None, alias="X-Sensor-Id"),
    x_timestamp: Optional[str] = Header(default=None, alias="X-Timestamp"),
    x_signature: Optional[str] = Header(default=None, alias="X-Signature"),
):
    """
    Authenticated telmetry ingestion endpoint:
    1. Checks if the sending sensor is actively quarantined.
    2. Verifies timestamp freshness and HMAC-SHA256 signature over raw request bytes.
    3. Logs SecurityEvent entries on any failure (fail-closed).
    4. Validates the telemetry payload and stores a verified TelemetryRecord.
    """

    # Read exact raw wire bytes first so HMAC verification matches what the sender signed
    raw_body: bytes = await request.body()
    seq_hint: Optional[int] = extract_sequence_num_best_effort(raw_body)

    # 1, Check whether this sensor is currently under active quarantine containment
    if x_sensor_id and x_sensor_id.strip():
        clean_sensor_id = x_sensor_id.strip()
        quarantined = (
            session.query(QuarantinedSensor)
            .filter(
                QuarantinedSensor.sensor_id == clean_sensor_id,
                QuarantinedSensor.is_active.is_(True),
            )
            .first()
        )

        if quarantined:
            # Record that a packet from a quarantined sensor was blocked
            recrod_security_event(
                
            )

@router.get("/telemetry/live", response_model=List[TelemetryResponse])  # Registers a GET endpoint at /api/telemetry/live thatyields a list of schema objects
def get_live_telemetry(limit: int = 50, session: Session = Depends(get_db)):   # Defines the endpoint controller. It accepts an optional limit query parameter and injects an active database session using FastAPI's dependency injection.
    records = session.query(TelemetryRecord).order_by(TelemetryRecord.id.desc()).limit(limit).all() # Queries the database, sorting records by descending ID
    return records

@router.get("/health")      # Creates a simple hearbeat endpoint to confirm the service is up and running.
def health_check():
    return {"status": "healthy", "system": "APEX Telemetry Active"}