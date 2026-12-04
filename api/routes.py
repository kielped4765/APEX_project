import json
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database.models import QuarantinedSensor, SecurityEvent, TelemetryRecord, get_db
from security.auth import verify_telemetry_auth

# Create router with /api prefix so routes live under /api/...
router = APIRouter(prefix="/api", tags=["APEX API"])


class TelemetryResponse(BaseModel):
    """Schema returned by GET /api/telemetry/live for dashboard/client consumers."""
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
    fuel_mass_kg: float = 0.0
    g_load: float = 1.0
    attack_label: str = "CLEAN"

    class Config:
        from_attributes = True


class TelemetryIngestPayload(BaseModel):
    """Expected JSON body for authenticated telemetry ingestion."""
    sequence_num: int = Field(..., ge=0)          # Required non-negative packet sequence number
    sim_time_s: float = 0.0                       # Simulation elapsed time in seconds
    altitude_m: float = 0.0                       # Altitude in meters
    airspeed_mps: float = 0.0                     # Airspeed in meters per second
    vertical_speed: float = 0.0                   # Vertical climb/descent rate
    pitch_rad: float = 0.0                        # Pitch angle in radians
    roll_rad: float = 0.0                         # Roll angle in radians
    yaw_rad: float = 0.0                          # Yaw angle in radians
    engine_rpm: float = 0.0                       # Engine RPM
    thrust_n: float = 0.0                         # Thrust in Newtons
    fuel_flow_kgps: float = 0.0                   # Fuel burn rate (kg/s)
    fuel_mass_kg: float = 0.0                     # Remaining fuel mass (kg)
    g_load: float = 1.0                           # Load factor in Gs
    threat_class: int = 0                         # Optional threat classification tag
    ml_confidence: Optional[float] = None         # Optional ML detector confidence score


def record_security_event(
    session: Session,
    event_type: str,
    severity: str,
    description: str,
    sensor_id: Optional[str] = None,
    sequence_num: Optional[int] = None,
    threat_class: int = 0,
    ml_confidence: Optional[float] = None,
) -> None:
    """Persist an auditable SecurityEvent row and commit immediately so rejections are recorded."""
    # Trim whitespace from sensor_id if present
    clean_sensor = sensor_id.strip() if sensor_id and sensor_id.strip() else None
    event = SecurityEvent(
        sequence_num=sequence_num,
        sensor_id=clean_sensor,
        event_type=event_type,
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
    """Extract sequence_num from raw JSON for forensic logging without failing on bad JSON."""
    if not raw_body:
        return None
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
        if isinstance(parsed, dict) and "sequence_num" in parsed:
            return int(parsed["sequence_num"])
    except Exception:
        # Ignore malformed payloads here; ingestion validation handles invalid JSON cleanly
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
    Authenticated telemetry ingestion endpoint:
    1. Blocks sensors with an active quarantine record.
    2. Verifies timestamp freshness and HMAC-SHA256 signature over raw request bytes.
    3. Logs SecurityEvent entries on any failure (fail-closed).
    4. Validates the telemetry payload and stores a verified TelemetryRecord.
    """
    # Read exact raw wire bytes first so HMAC verification matches what the sender signed
    raw_body: bytes = await request.body()
    seq_hint: Optional[int] = extract_sequence_num_best_effort(raw_body)

    # 1. Check whether this sensor currently has an active quarantine record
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
            # Record blocked telemetry attempt from a quarantined sensor
            record_security_event(
                session=session,
                event_type="QUARANTINED_DROP",
                severity="HIGH",
                description=f"Blocked telemetry from quarantined sensor '{clean_sensor_id}'.",
                sensor_id=clean_sensor_id,
                sequence_num=seq_hint,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Sensor '{clean_sensor_id}' is currently quarantined.",
            )

    # 2. Run timestamp freshness and HMAC-SHA256 signature verification (fail-closed)
    auth_result = verify_telemetry_auth(
        sensor_id=x_sensor_id,
        timestamp_raw=x_timestamp,
        signature_hex=x_signature,
        raw_payload=raw_body,
    )
    if not auth_result.ok:
        # Map verification failures to appropriate HTTP status codes
        if auth_result.reason == "REPLAY_DETECTED":
            http_status = status.HTTP_408_REQUEST_TIMEOUT
        elif auth_result.event_type == "CONFIG_ERROR":
            http_status = status.HTTP_500_INTERNAL_SERVER_ERROR
        else:
            http_status = status.HTTP_401_UNAUTHORIZED

        # Log a SecurityEvent for incident response auditing
        record_security_event(
            session=session,
            event_type=auth_result.event_type or "HMAC_MISMATCH",
            severity="HIGH" if auth_result.event_type != "CONFIG_ERROR" else "CRITICAL",
            description=(
                f"Rejected telemetry ingest for sensor '{x_sensor_id or 'unknown'}': "
                f"reason={auth_result.reason}, ts={x_timestamp}"
            ),
            sensor_id=x_sensor_id,
            sequence_num=seq_hint,
        )
        raise HTTPException(
            status_code=http_status,
            detail=f"Telemetry authentication failed: {auth_result.reason}",
        )

    # 3. Parse and validate the JSON telemetry body after authentication passes
    try:
        decoded_json = json.loads(raw_body.decode("utf-8"))
        payload = TelemetryIngestPayload.model_validate(decoded_json)
    except Exception as exc:
        # Log schema or JSON validation failures after authentication succeeds
        record_security_event(
            session=session,
            event_type="MALFORMED_PAYLOAD",
            severity="MEDIUM",
            description=f"Authenticated request from '{x_sensor_id}' failed payload validation: {exc}",
            sensor_id=x_sensor_id,
            sequence_num=seq_hint,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid telemetry payload: {exc}",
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
        pitch_rad=payload.pitch_rad,
        roll_rad=payload.roll_rad,
        yaw_rad=payload.yaw_rad,
        engine_rpm=payload.engine_rpm,
        thrust_n=payload.thrust_n,
        fuel_flow_kgps=payload.fuel_flow_kgps,
        fuel_mass_kg=payload.fuel_mass_kg,
        g_load=payload.g_load,
        threat_class=payload.threat_class,
        ml_confidence=payload.ml_confidence,
    )
    session.add(record)
    session.commit()
    session.refresh(record)

    return {
        "status": "accepted",
        "id": record.id,
        "sequence_num": record.sequence_num,
        "sensor_id": record.sensor_id,
        "hmac_verified": record.hmac_verified,
    }


@router.get("/telemetry/live", response_model=List[TelemetryResponse])
def get_live_telemetry(limit: int = 50, session: Session = Depends(get_db)):
    """Return the most recent telemetry records ordered by newest ID first."""
    records = (
        session.query(TelemetryRecord)
        .order_by(TelemetryRecord.id.desc())
        .limit(limit)
        .all()
    )
    return records


@router.get("/health")
def health_check():
    """Simple liveness/heartbeat endpoint to confirm the API service is running."""
    return {"status": "healthy", "system": "APEX Telemetry Active"}