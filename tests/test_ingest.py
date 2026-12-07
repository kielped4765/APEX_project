from datetime import datetime, timezone
from pathlib import Path
import sys
import json
import time
import urllib.error
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
from database.models import QuarantinedSensor, SecurityEvent, TelemetryRecord, get_session
from security.auth import compute_hmac_hex

BASE_URL = f"http://{config.API_HOST}:{config.API_PORT}/api/telemetry/ingest"

def send_signed_request(
        sensor_id: str,
        timestamp_str: str,
        payload_dict: dict,
        signature_override: str | None = None,
) -> tuple[int, str]:
    """Send a JSON telemetry packet with HMAC-SHA256 headers and return (status_code, body)."""
    # Serialize payload to compact UTF-8 bytes so wire bytes match the HMAC calculations 
    raw_body = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")

    # Use explicit override for negative tests; otherwise sign with the configured HMAC Key
    if signature_override is not None:
        signature = signature_override
    else:
        signature = compute_hmac_hex(
            sensor_id=sensor_id,
            timestamp_raw=timestamp_str,
            raw_payload=raw_body,
        )

    # Set sender identiy, timestamp, and HMAC signature headers expected by the endpoint
    headers = {
        "Content-Type": "application/json",
        "X-Sensor-ID": sensor_id,
        "X-Timestamp": timestamp_str,
        "X-Signature": signature,
    }

    req = urllib.request.Request(BASE_URL, data=raw_body, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        # Return HTTP error status and body so expected 401/403/408 rejections can be checked
        return exc.code, exc.read().decode("utf-8")

def set_sensor_quarantine(
        sensor_id: str,
        active: bool,
        reason: str = "TEST_CONTAINMENT",
        event_id: int | None = None,
) -> None:
    """Create or update a QuarantinedSensor record for deterministic containment testing"""
    # Toggle is_active is quarantined_sensors so containment and release can be verified
    with get_session() as db:
        row = db.query(QuarantinedSensor).filter(QuarantinedSensor.sensor_id == sensor_id).first()
        if row is None:
            row = QuarantinedSensor(
                sensor_id=sensor_id,
                reason=reason,
                event_id=event_id,
                is_active=active,
                quarantined_at=datetime.now(timezone.utc),
                released_at=None if active else datetime.now(timezone.utc),
            )
            db.add(row)
        else:
            row.is_active = active
            row.reason = reason
            if event_id is not None:
                row.event_id = event_id
            if active:
                row.quarantined_at = datetime.now(timezone.utc)
                row.released_at = None
            else:
                row.released_at = datetime.now(timezone.utc)
        db.commit()

def inspect_security_state(sensor_id: str) -> None:
    """Print telemetry count, quarantine state, and security_events for verification"""
    # Query SQLite tables directly to confirm persistence and incident logging behavior
    with get_session() as db:
        telemetry_count = db.query(TelemetryRecord).filter(TelemetryRecord.sensor_id == sensor_id).count()
        q_row = db.query(QuarantinedSensor).filter(QuarantinedSensor.sensor_id == sensor_id).first()
        events = (
            db.query(SecurityEvent)
            .filter(SecurityEvent.sensor_id == sensor_id)
            .order_by(SecurityEvent.id.asc())
            .all()
        )
        q_status = None if q_row is None else (q_row.is_active, q_row.reason)
        event_summary = [(e.id, e.event_type, e.severity, e.status) for e in events]
    print(f"    DB check [{sensor_id}]: telemetry_rows={telemetry_count}, quarantine={q_status}")
    print(f"    SecurityEvent rows [{sensor_id}]: {event_summary}")
    
def main() -> None:
    now_str = f"{time.time():.3f}"
    sample_payload = {
        "sequence_num": 101,
        "sim_time_s": 12.5,
        "altitude_m": 4500.0,
        "airspeed_mps": 210.0,
        "g_load": 1.1,
    }

    # 1. Valid fresh packet with authentic HMAC signature should return 201
    status, body = send_signed_request("flight-sim-01", now_str, sample_payload)
    print(f"[1] Valid packet -> HTTP {status}: {body}")

    # 2. Tampered/invalid signature should fail closed with HTTP 401 and log HMAC_MISMATCH
    status, body = send_signed_request(
        "flight-sim-01",
        now_str,
        sample_payload,
        signature_override="0" * 64,
    )
    print(f"[2] Bad HMAC signature -> HTTP {status}: {body}")

    # 3. Stale timestamp outside REPLAY_WINDOW_SECONDS should fail with HTTP 408 and log REPLAY_DETECTED
    stale_ts = f"{time.time() - (config.REPLAY_WINDOW_SECONDS + 30):.3f}"
    stale_payload = {**sample_payload, "sequence_num": 102}
    status, body = send_signed_request("flight-sim-01", stale_ts, stale_payload)
    print(f"[3] Stale/replay timestamp -> HTTP {status}: {body}")

    # Define target sensor ID and payload template for the containment and release checks
    sensor_id = "flight-sim-01"
    base_payload = sample_payload

    # 4. Quarantined sensor with valid timestamp and HMAC -> expect HTTP 403
    # and a QUARANTINED_DROP secruity event
    set_sensor_quarantine(sensor_id, active=True, reason="CONTAINMENT_TEST")
    try:
        quarantined_payload = {**base_payload, "sequence_num": 104}
        ststus, body = send_signed_request(
            sensor_id,
            f"{time.time():.3f}",
            quarantined_payload,
        )
        print(f"[4] Quarantined sensor -> HTTP {status}: {body}")
        inspect_security_state(sensor_id)
    finally:
        # Always clear test quarantine so subsequent runs or live traffic are not left blocked
        set_sensor_quarantine(sensor_id, active=False, reason="TEST_CLEARED")

    # 5. Post-release valid packet from previously quarantined sensor -> expect HTTP 201
    recovered_payload = {**base_payload, "sequence_num": 105}
    status, body = send_signed_request(
        sensor_id,
        f"{time.time():.3f}",
        recovered_payload,
    )

    print(f"[5] Post-release valid packet -> HTTP {status}: {body}")
    inspect_security_state(sensor_id)

if __name__ == "__main__":
    main()