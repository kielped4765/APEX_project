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
                session=session,
                event_type="QUARANTINED_DROP",
                severity="HIGH",
                description=(
                    f"Blocked telemetry from quarantined sensor "
                    f"'{clean_sensor_id}'."
                ),
                sensor_id=clean_sensor_id,
                sequence_num=seq_hint,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Sensor '{clean_sensor_id}' is currently quarantined."
            )

    # 2. Run timestamp freshness and HMAC-SHA256 signature verification (fail-closed)
    auth_result = verify_telemetry_auth(
        sensor_id=x_sensor_id,
        timestamp_raw=x_timestamp,
        signature_hex=x_signature,
        raw_payload=raw_body,
    )

    if not auth_result.ok:
        # Determines HTTP status code: 408 for stale/replay timestamps,
        # 500 for config key error, 401 otherwise
        if auth_result.reason == "REPLAY_DETECTED":
            http_status = status.HTTP_408_REQUEST_TIMEOUT
        elif auth_result.event_type == "CONFIG_ERROR":
            http_status = status.HTTP_500_INTERNAL_SERVER_ERROR
        else:
            http_status = status.HTTP_401_UNAUTHORIZED

        # Log a SecurtyEvent so incident response has an audit trail of the rejection
        record_security_event(
            session=session,
            event_type=auth_result.event_type or "HMAC_MISMATCH",
            severity=(
                "HIGH"
                if auth_result.event_type != "CONFIG_ERROR"
                else "CRITICAL"
            ),
            description=(
                f"Rejected telemetry ingest for sensor "
                f"'{x_sensor_id or 'unknown'}': "
                f"reason={auth_result.reason}, ts={x_timestamp}"
            ),
            sensor_id=x_sensor_id,
            sequence_num=seq_hint,
        )
 
        raise HTTPException(
            status_code=http_status,
            detail=f"Telemetry authentication failed: {auth_result.reason}",
        )

    # 3. Parse and validate the JSON telemetry body after authentication succeeds
    try:
        decoded_json = json.loads(raw_body.decode("utf-8"))
        payload = TelemetryIngestPayload.model_validate(decoded_json)
    except Exception as exc:
        # Log malformed/schema-invalid payload after auth passed
        record_security_event(
            session=session,
            event_type="MALFORMED_PAYLOAD",
            severity="MEDIUM",
            description=(
                f"Authenticated request from '{x_sensor_id}' "
                f"failed payload validation: {exc}"
            ),
            sensor_id=x_sensor_id,
            sequence_num=seq_hint,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"invalid telemetry payload: {exc}",
        )

    # 4. Persist verified telemetry record with sender attribution and hmac_verified=True
    record = TelemetryRecord(
        sequence_num=payload.sequence_num,
        sensor_id=x_sensor_id.strip(),
        hmac_verified=True,
        sim_time_s=payload.sim_time_s,
        altitude_m=payload.altitude_m,
        airspeed_mps=payload.airspeed_mps,
        vertical_speed=payload.vertical_speed,
        pitch_rad=payload.yaw_rad,
        engine_rpm=payload.engine_rpm,
        thrust_n=payload.thrust_n,
        fuel_flow_kgps=payload.fuel_flow_kgps,
        fuel_mass_kg=payload.fuel_mass_kg,
        g_load=payload.g_load,
        threat_class=payload.threat_class
        ml_confidence=payload.ml_confidence
    )
    session.add(record)
    session.commit()
    session.refresh(record)

    return (
        "status": "accepted",
        "id: record.id",
        "sequence_num": record.sequence_num,
        "sensor_id": record.sensor_id,
        "hmac_verified": record.hmac_verified,
    )    

@router.get("/telemetry/live", response_model=List[TelemetryResponse])  # Registers a GET endpoint at /api/telemetry/live thatyields a list of schema objects
def get_live_telemetry(limit: int = 50, session: Session = Depends(get_db)):   # Defines the endpoint controller. It accepts an optional limit query parameter and injects an active database session using FastAPI's dependency injection.
    """Returns the most recent telemetry records ordered by newest ID first."""
    records = session.query(TelemetryRecord).order_by(TelemetryRecord.id.desc()).limit(limit).all() # Queries the database, sorting records by descending ID
    return records

@router.get("/health")      # Creates a simple hearbeat endpoint to confirm the service is up and running.
def health_check():
    return {"status": "healthy", "system": "APEX Telemetry Active"}