from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker

import config


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


Base = declarative_base()


class TelemetryRecord(Base):
    """Stores ingested telemetry packets and verification metadata."""
    __tablename__ = "telemetry"

    # Primary key and arrival timestamp
    id = Column(Integer, primary_key=True, autoincrement=True)
    received_at = Column(DateTime(timezone=True), default=utc_now, index=True)
    # Sender attribution and signature verification status
    sensor_id = Column(String(64), index=True, nullable=True)
    hmac_verified = Column(Boolean, default=False, nullable=False)
    # Flight and simulation telemetry fields
    sequence_num = Column(Integer, index=True)
    sim_time_s = Column(Float)
    altitude_m = Column(Float)
    airspeed_mps = Column(Float)
    vertical_speed = Column(Float)
    pitch_rad = Column(Float)
    roll_rad = Column(Float)
    yaw_rad = Column(Float)
    engine_rpm = Column(Float)
    thrust_n = Column(Float)
    fuel_flow_kgps = Column(Float)
    fuel_mass_kg = Column(Float)
    g_load = Column(Float)
    threat_class = Column(Integer, default=0)
    ml_confidence = Column(Float, nullable=True)


class SecurityEvent(Base):
    """Stores authentication failures, quarantine drops, and detection alerts."""
    __tablename__ = "security_events"

    # Primary key and detection timestamp
    id = Column(Integer, primary_key=True, autoincrement=True)
    detected_at = Column(DateTime(timezone=True), default=utc_now, index=True)
    # Attribution and incident classification fields
    sequence_num = Column(Integer, nullable=True)
    sensor_id = Column(String(64), index=True, nullable=True)
    event_type = Column(String(64), index=True, nullable=True)
    threat_class = Column(Integer, default=0)
    severity = Column(String(16))
    description = Column(Text)
    status = Column(String(32), default="OPEN", index=True)
    ml_confidence = Column(Float, nullable=True)
    acknowledged = Column(Boolean, default=False)


class QuarantinedSensor(Base):
    """Tracks sensors currently isolated by incident response containment."""
    __tablename__ = "quarantined_sensors"

    # Primary key for each quarantine record
    id = Column(Integer, primary_key=True, autoincrement=True)
    # Sensor identifier under containment; unique so each sensor has a single row
    sensor_id = Column(String(64), unique=True, index=True, nullable=False)
    # UTC timestamp when containment started
    quarantined_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    # Explanation of why the sensor was quarantined
    reason = Column(Text, nullable=False)
    # True while packets from this sensor are blocked; False once cleared
    is_active = Column(Boolean, default=True, index=True, nullable=False)
    # UTC timestamp when quarantine was lifted (None while active)
    released_at = Column(DateTime(timezone=True), nullable=True)


_engine = None


def get_engine():
    """Create and cache the SQLAlchemy engine and ensure tables exist."""
    global _engine
    if _engine is None:
        _engine = create_engine(config.DB_URL, echo=False)
        Base.metadata.create_all(_engine)
    return _engine


_SessionLocal = None


def get_session_factory():
    """Create and cache the session factory bound to the database engine."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine())
    return _SessionLocal


@contextmanager
def get_session():
    """Context manager for CRUD background tasks: with get_session() as s:"""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db():
    """Standard generator function for FastAPI Depends(get_db)"""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()