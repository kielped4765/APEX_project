import sys
import json
import time
import urllib.error
import urllib.request

import config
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

if __name__ == "__main__":
    main()

 