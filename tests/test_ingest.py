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
    header = {
        
    }

 