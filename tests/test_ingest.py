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

def send_raw_request(
        raw_body: bytes,
        headers: dict[str, str],
) -> tuple[int, str]:
    """Send raw payload bytes and explicit headers to test malformed inputs and edge cases."""
    # Transmit raw bytes directly so malformed JSON and schema errors hit FastAPI untoched
    req = urllib.request.Request(BASE_URL, data=raw_body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")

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
) -> None:
    """Create or update a QuarantinedSensor record for deterministic containment testing"""
    # Toggle is_active is quarantined_sensors so containment and release can be verified
    with get_session() as db:
        row = db.query(QuarantinedSensor).filter(QuarantinedSensor.sensor_id == sensor_id).first()
        if row is None:
            row = QuarantinedSensor(
                sensor_id=sensor_id,
                reason=reason,
                is_active=active,
                quarantined_at=datetime.now(timezone.utc),
                released_at=None if active else datetime.now(timezone.utc),
            )
            db.add(row)
        else:
            row.is_active = active
            row.reason = reason
            if active:
                row.quarantined_at = datetime.now(timezone.utc)
                row.released_at = None
            else:
                row.released_at = datetime.now(timezone.utc)
        db.commit()

def get_security_state(sensor_id: str) -> tuple[int, tuple[bool, str] | None, list[str]]:
    """Return telemetry row count, quarantine tuple, and ordered SecurityEvent types."""
    # Read current SQLite state for deterministic assertion checks after each request 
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
        event_types = [e.event_type for e in events]
    return telemetry_count, q_status, event_types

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
    sensor_id = "flight-sim-01"
    now_str = f"{time.time():.3f}"
    sample_payload = {
        "sequence_num": 101,
        "sim_time_s": 12.5,
        "altitude_m": 4500.0,
        "airspeed_mps": 210.0,
        "g_load": 1.1,
    }

    # Capture baseline telemetry count before running end-to-end checks
    initial_count, _, _ = get_security_state(sensor_id)

    # 1. Valid fresh packet with authentic HMAC signature should return 201
    status, body = send_signed_request("flight-sim-01", now_str, sample_payload)
    print(f"[1] Valid packet -> HTTP {status}: {body}")
    assert status == 201, f"Expected 201, got {status}: {body}"
    count_after_1, _, _ = get_security_state(sensor_id)
    assert count_after_1 == initial_count + 1, (
        f"Expected {initial_count + 1} telemetry rows, got {count_after_1}"
    )

    # 2. Tampered/invalid signature should fail closed with HTTP 401 and log HMAC_MISMATCH
    status, body = send_signed_request(
        "flight-sim-01",
        now_str,
        sample_payload,
        signature_override="0" * 64,
    )
    print(f"[2] Bad HMAC signature -> HTTP {status}: {body}")
    assert status == 401, f"Expected 401, got {status}: {body}"
    _, _, events_after_2 = get_security_state(sensor_id)
    assert "HMAC_MISMATCH" in events_after_2, "Expected HMAC_MISMATCH event in security_events"
    
    # 3. Stale timestamp outside REPLAY_WINDOW_SECONDS should fail with HTTP 408 and log REPLAY_DETECTED
    stale_ts = f"{time.time() - (config.REPLAY_WINDOW_SECONDS + 30):.3f}"
    stale_payload = {**sample_payload, "sequence_num": 102}
    status, body = send_signed_request("flight-sim-01", stale_ts, stale_payload)
    print(f"[3] Stale/replay timestamp -> HTTP {status}: {body}")
    assert status == 408, f"Expected 408, got {status}: {body}"
    _, _, events_after_3 = get_security_state(sensor_id)
    assert "REPLAY_DETECTED" in events_after_3, "Expected REPLAY_DETECTED event in security_events"

    # Define target sensor ID and payload template for the containment and release checks
    sensor_id = "flight-sim-01"
    base_payload = sample_payload

    # 4. Quarantined sensor with valid timestamp and HMAC -> expect HTTP 403
    # and a QUARANTINED_DROP security event
    set_sensor_quarantine(sensor_id, active=True, reason="CONTAINMENT_TEST")
    try:
        quarantined_payload = {**base_payload, "sequence_num": 104}
        status, body = send_signed_request(
            sensor_id,
            f"{time.time():.3f}",
            quarantined_payload,
        )
        print(f"[4] Quarantined sensor -> HTTP {status}: {body}")
        inspect_security_state(sensor_id)
        assert status == 403, f"Expected 403, got {status}: {body}"
        count_after_4, q_after_4, events_after_4 = get_security_state(sensor_id)
        assert count_after_4 == count_after_1, (
            "Quarantined packet must not insert a TelemetryRecord"
        )
        assert q_after_4 == (True, "CONTAINMENT_TEST"), f"Unexpected quarantine state {q_after_4}"
        assert events_after_4[-1] == "QUARANTINED_DROP", (
            f"Expected QUARANTINED_DROP last, got {events_after_4}"
        )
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
    assert status == 201, f"Expected 201, got {status}: {body}"
    count_after_5, q_after_5, _ = get_security_state(sensor_id)
    assert count_after_5 == count_after_1 + 1, (
        f"Expected {count_after_1 + 1} rows after recovery, got {count_after_5}"
    )
    assert q_after_5 == (False, "TEST_CLEARED"), f"Unexpected post-release state: {q_after_5}"

    # 6. Malformed JSON body with valid HMAC -> reject cleanly without inserting telemetry
    bad_ts = f"{time.time():.3f}"
    bad_raw = b'{"sequence_num": 106, bad_json'
    bad_headers = {
        "Content-Type": "application/json",
        "X-Sensor-ID": sensor_id,
        "X-Timestamp": bad_ts,
        "X-Signature": compute_hmac_hex(sensor_id, bad_ts, bad_raw),
    }
    status, body = send_raw_request(bad_raw, bad_headers)
    print(f"[6] Malformed JSON -> HTTP {status}: {body}")
    assert status in (400, 422), f"Expected 400 or 422 for malformed JSON, got {status}"
    count_after_6, _, _ = get_security_state(sensor_id)
    assert count_after_6 == count_after_5, "Malformed JSON must not insert a TelemetryRecord"

    # 7. Invalid field type in schema -> reject cleanly without inserting telemetry
    bad_schema_payload = {**sample_payload, "sequence_num": "not-an-int"}
    status, body = send_signed_request(sensor_id, f"{time.time():.3f}", bad_schema_payload)
    print(f"[7] Invalid schema field -> HTTP {status}: {body}")
    assert status == 422, f"Expected 422 for invalid schema type, got {status}: {body}"
    count_after_7, _, _ = get_security_state(sensor_id)
    assert count_after_7 == count_after_5, "Invalid schema packet must not insert a TelemetryRecord"

if __name__ == "__main__":
    main()