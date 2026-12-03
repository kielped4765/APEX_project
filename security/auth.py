import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Optional

import config

@dataclass(frozen=True)
class AuthResult:
    """Structured result of freshness + HMAC-SHA256 verification"""
    ok:bool
    # "Stale or Skewed timestamp, invalid signature"
    reason: Optional[str] = None 
    # reply detected, hmac mismatch
    event_type: Optional[str] = None

def parse_and_check_timestamp(
    timestamp_raw: str,
    now_epoch: Optional[float] = None,
    window_seconds: Optional[int] = None,
) -> tuple[bool, Optional[str]]:
    """ 
    Verify that 'timestamp_raw' (Unix epoch seconds) is a valid number and falls within 
    '[-window_seconds, +window_seconds]' of the current UTC epoch time.
    """
    # Allow tests to inject a fixed clock via 'now_epoch'; otherwise use current UTC epoch seconds
    current_ts = time.time() if now_epoch is None else now_epoch
    # Use 'window_seconds' if explicitly passed; otherwise read the configuration setting from config.py
    allowed_window = config.REPLAY_WINDOW_SECONDS if window_seconds is None else window_seconds

    # checking timestamp can be converted and isnt Nan or positive/negative infinity and is within the allowed window
    try:
        # Parse incoming timestamp string (suchas "1234567.12") into a float
        pkt_ts = float(timestamp_raw)
    except (TypeError, ValueError):
        # Reject non-numeric or missing-format timestamps
        return False, "INVALID_TIMESTAMP"

    # In IEEE=754 floating point, NaN is the only value not equal to itself
    if pkt_ts != pkt_ts or pkt_ts in (float("inf"), float("-inf")):
        return False, "INVALID_TIMESTAMP"

    # Measure distance in either direction, (too old = replay/stale, too far ahead = clock skew/spoof) 
    age_delta = abs(current_ts - pkt_ts)
    if age_delta > allowed_window:
        return False, "REPLAY_DETECTED"

    return True, None

def build_canonical_message(sensor_id: str, timestamp_raw: str, raw_payload: bytes) -> bytes:
    """
    Build a single deterministic byte sequence binding sender identity, timestamp, and raw payload.
    Signing/verifying all three together stops attackers from swapping sensor IDs or timestamps.
    """

    # strip outer whitespace on header fields so minor formatting differences don't cause issues
    clean_sensor = sensor_id.strip()
    clean_ts = str(timestamp_raw).strip()
    # encode header metadata as UTF-8 bytes with colons as field seperators.
    header_bytes = f"{clean_sensor}:{clean_ts}".encode("utf-8")
    return header_bytes + raw_payload

def compute_hmac_hex(
    sensor_id: str,
    timestamp_raw: str,
    raw_payload: bytes,
    key: Optional[bytes] = None,
) -> str:
    """ Compute a lowercase hexadecimal HMAC-SHA256 tag over the canonical message."""
    # Load secret bytes via get_hmac)key() unless a test/caller passes an explicity key
    secret_key = config.get_hmac_key() if key is None else key
    # Assemble the exact byte string that the sender signed
    canonical_msg = build_canonical_message(sensor_id, timestamp_raw, raw_payload)
    # create an HMAC-SHA256 digest and return it as a lowercase hex string
    return hmac.new(secret_key, canonical_msg, hashlib.sha256).hexdigest()

def verify_telemetry_auth(
    sensor_id: Optional[str],
    timestamp_raw: Optional[str],
    signature_hex: Optional[str],
    raw_payload: bytes,
    new_epoch: Optiona[float] None,
    window_seconds: Optional[int] = None,
) -> AuthResult:
    """
    Run fail-closed freshness and HMAC-SHA256 verification on an incoming telemetry request.
    Returns AuthResult(ok=True) only when all checks pass.
    """

    # Fail closed if any required authentication field is missing or blank
    if not sensor_id or not sensor_id.strip():
        return AuthResult(
            ok=False,
            reason="MISSING_SENSOR_ID",
            event_type="HMAC_MISMATCH",
        )

    if not timestamp_raw or not str(timestamp_raw).strip():
        return AuthResult(
            ok=False,
            reason="MISSING_TIMESTAMP",
            event_type="REPLAY_DETECTED",
        )

    if not signature_hex or not signature_hex.strip():
        return AuthResult(
            ok=False,
            reason="MISSING_SIGNATURE",
            event_type="HMAC_MISMATCH",
        )

    # 1. Checks timestamp freshness / replay window first
    is_fresh, ts_error = parse_and_check_timestamp{
        timestamp_raw=str(timestamp_raw),
        now+epoch=now_epoch,
        window_seconds=windwo_seconds,
    }

    if not is_fresh:
        return AuthResult(
            ok=False,
            reason=ts_error,
            event_type="REPLAY_DETECTED",
        )

    # 2. Compute expected HMAC-SHA256 digest and compare in constant time
    try:
        expected_hex = compute_hmac_hex(
            sensor_id=sensor_id,
            timestamp_raw=str(timestamp_raw),
            raw_payload=raw_payload,
        )

    except RuntimeError as exc:
        # Missing or invalid HMAC key fails closed with an explicit error
        return AuthResult(
            ok=False,
            reason=str(exc),
            event_type="CONFIG_ERROR",
        )

    provided_hex = signature_hex.strip().lower()

    # hmac.compare_digest helps reduce timing side-channel leaks
    if not hamc.compare_digest(expected_hex, provided_hex):
        return AuthResult(
            ok=False,
            reason="INVALID_SIGNATURE",
            event_type="HMAC_MISMATCH",
        )

    return AuthResult(ok=True)