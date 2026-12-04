import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Optional

import config


@dataclass(frozen=True)
class AuthResult:
    """Stores the outcome of checking timestamp freshness and HMAC-SHA256 authenticity."""
    ok: bool                          # True only when timestamp and signature both pass
    reason: Optional[str] = None      # Short code explaining why verification failed
    event_type: Optional[str] = None  # Incident category for SecurityEvent logging


def parse_and_check_timestamp(
    timestamp_raw: str,
    now_epoch: Optional[float] = None,
    window_seconds: Optional[int] = None,
) -> tuple[bool, Optional[str]]:
    """
    Verify that `timestamp_raw` is a valid Unix timestamp within `[-window_seconds, +window_seconds]`
    of the current UTC time so stale/replayed or heavily skewed packets are rejected.
    """
    # Allow tests to inject a fixed clock via `now_epoch`; otherwise use current UTC epoch seconds
    current_ts = time.time() if now_epoch is None else now_epoch
    # Use `window_seconds` if explicitly passed; otherwise read the setting from config.py
    allowed_window = config.REPLAY_WINDOW_SECONDS if window_seconds is None else window_seconds

    try:
        # Parse incoming timestamp string into a float
        pkt_ts = float(timestamp_raw)
    except (TypeError, ValueError):
        return False, "INVALID_TIMESTAMP"

    # Reject NaN or infinite floats before comparing against the replay window
    if pkt_ts != pkt_ts or pkt_ts in (float("inf"), float("-inf")):
        return False, "INVALID_TIMESTAMP"

    # Measure absolute difference so both old (replay) and far-future (skewed) timestamps are caught
    age_delta = abs(current_ts - pkt_ts)
    if age_delta > allowed_window:
        return False, "REPLAY_DETECTED"

    return True, None


def build_canonical_message(sensor_id: str, timestamp_raw: str, raw_payload: bytes) -> bytes:
    """
    Build a deterministic byte sequence binding sender identity, timestamp, and raw payload.
    Signing/verifying all three together prevents attackers from swapping sensor IDs or timestamps.
    """
    # Strip outer whitespace on header metadata and encode as UTF-8 bytes
    clean_sensor = sensor_id.strip()
    clean_ts = str(timestamp_raw).strip()
    header_bytes = f"{clean_sensor}:{clean_ts}:".encode("utf-8")
    return header_bytes + raw_payload


def compute_hmac_hex(
    sensor_id: str,
    timestamp_raw: str,
    raw_payload: bytes,
    key: Optional[bytes] = None,
) -> str:
    """Compute a lowercase hexadecimal HMAC-SHA256 tag over the canonical message."""
    # Load secret bytes via get_hmac_key() unless a test/caller passes an explicit key
    secret_key = config.get_hmac_key() if key is None else key
    canonical_msg = build_canonical_message(sensor_id, timestamp_raw, raw_payload)
    # Generate HMAC-SHA256 hex digest
    return hmac.new(secret_key, canonical_msg, hashlib.sha256).hexdigest()


def verify_telemetry_auth(
    sensor_id: Optional[str],
    timestamp_raw: Optional[str],
    signature_hex: Optional[str],
    raw_payload: bytes,
    now_epoch: Optional[float] = None,
    window_seconds: Optional[int] = None,
) -> AuthResult:
    """
    Execute fail-closed authentication and replay checks for an incoming telemetry packet.
    Any missing field, stale timestamp, bad key, or signature mismatch fails cleanly.
    """
    # Fail closed if sender ID is missing or blank
    if not sensor_id or not sensor_id.strip():
        return AuthResult(ok=False, reason="MISSING_SENSOR_ID", event_type="HMAC_MISMATCH")

    # Fail closed if timestamp is missing or blank
    if not timestamp_raw or not str(timestamp_raw).strip():
        return AuthResult(ok=False, reason="MISSING_TIMESTAMP", event_type="REPLAY_DETECTED")

    # Fail closed if signature header is missing or blank
    if not signature_hex or not signature_hex.strip():
        return AuthResult(ok=False, reason="MISSING_SIGNATURE", event_type="HMAC_MISMATCH")

    # Check timestamp freshness against the replay window first
    is_fresh, ts_reason = parse_and_check_timestamp(
        timestamp_raw=str(timestamp_raw),
        now_epoch=now_epoch,
        window_seconds=window_seconds,
    )
    if not is_fresh:
        return AuthResult(ok=False, reason=ts_reason, event_type="REPLAY_DETECTED")

    # Compute expected HMAC-SHA256 digest using the configured key and raw request bytes
    try:
        expected_hex = compute_hmac_hex(
            sensor_id=sensor_id,
            timestamp_raw=str(timestamp_raw),
            raw_payload=raw_payload,
        )
    except RuntimeError as exc:
        # Fail closed if HMAC_KEY_HEX is missing or invalid
        return AuthResult(ok=False, reason=str(exc), event_type="CONFIG_ERROR")

    # Normalize incoming signature and compare in constant time to mitigate timing side channels
    provided_hex = signature_hex.strip().lower()
    if not hmac.compare_digest(expected_hex, provided_hex):
        return AuthResult(ok=False, reason="INVALID_SIGNATURE", event_type="HMAC_MISMATCH")

    return AuthResult(ok=True)