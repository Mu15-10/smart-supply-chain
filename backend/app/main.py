import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import smtplib
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal, NoReturn

import jwt
import redis
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .core.config import get_settings
from .core.policy import policy_for_route, validate_route_policy_table
from .email import EmailSender, OutgoingEmail, build_email_sender

settings = get_settings()
logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("madar.security")
email_sender: EmailSender = build_email_sender(settings)
SERVICE = settings.service
ENVIRONMENT = settings.environment
DATABASE_URL = settings.database_url
JWT_SECRET = settings.jwt_secret

_engine_kwargs = {
    "pool_pre_ping": settings.database_pool_pre_ping,
    "pool_timeout": settings.database_pool_timeout_seconds,
}
if not DATABASE_URL.startswith("sqlite"):
    _engine_kwargs.update(
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
    )
engine = create_engine(DATABASE_URL, **_engine_kwargs)


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    display_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    roles: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["viewer"])
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    family_id: Mapped[str] = mapped_column(String(36), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))


class Supplier(Base):
    __tablename__ = "suppliers"
    __table_args__ = (UniqueConstraint("tenant_id", "supplier_code", name="uq_supplier_tenant_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_code: Mapped[str] = mapped_column(String(80))
    legal_name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(30), default="active")
    lead_time_days: Mapped[int] = mapped_column(Integer, default=0)


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_warehouse_tenant_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("tenant_id", "sku", name="uq_product_tenant_sku"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    sku: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    unit_of_measure: Mapped[str] = mapped_column(String(30), default="unit")
    reorder_point: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)


class Inventory(Base):
    __tablename__ = "inventory_balances"
    warehouse_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    on_hand: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    reserved: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    on_order: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC)
    )


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "po_number", name="uq_po_tenant_number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    po_number: Mapped[str] = mapped_column(String(80))
    supplier_id: Mapped[str] = mapped_column(String(36))
    warehouse_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(30), default="draft")
    currency: Mapped[str] = mapped_column(String(3))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    total: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))


class POLine(Base):
    __tablename__ = "purchase_order_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    purchase_order_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"))
    product_id: Mapped[str] = mapped_column(String(36))
    line_no: Mapped[int] = mapped_column(Integer)
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=0)


class Outbox(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (Index("ix_outbox_events_delivery_claim", "status", "next_attempt_at", "locked_until"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    event_type: Mapped[str] = mapped_column(String(120))
    aggregate_id: Mapped[str] = mapped_column(String(36))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_tenant_occurred", "tenant_id", "occurred_at"),
        Index("ix_audit_log_action_occurred", "action", "occurred_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, server_default=text("CURRENT_TIMESTAMP")
    )
    actor_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(30))
    tenant_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(120))
    target_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ip_prefix: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip_key_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    subject_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("tenant_id", "route", "key", name="uq_idem_tenant_route_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    route: Mapped[str] = mapped_column(String(160))
    key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="processing")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))


class Invitation(Base):
    __tablename__ = "user_invitations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(30))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))


class EmailActionToken(Base):
    __tablename__ = "email_action_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_email_action_token_hash"),
        Index("ix_email_action_user_purpose", "user_id", "purpose"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    tenant_id: Mapped[str] = mapped_column(String(36))
    purpose: Mapped[str] = mapped_column(String(40))
    token_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class PlatformAdmin(Base):
    __tablename__ = "platform_admins"
    __table_args__ = (UniqueConstraint("email", name="uq_platform_admin_email"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(255))
    password_hash: Mapped[str] = mapped_column(String(255))
    totp_secret_ciphertext: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_used_totp_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class PlatformAdminRecoveryCode(Base):
    __tablename__ = "platform_admin_recovery_codes"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_platform_recovery_code_hash"),
        Index("ix_platform_recovery_admin", "platform_admin_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    platform_admin_id: Mapped[str] = mapped_column(ForeignKey("platform_admins.id"))
    code_hash: Mapped[str] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlatformTenantInvitation(Base):
    __tablename__ = "platform_tenant_invitations"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_platform_tenant_invitation_hash"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(255))
    tenant_code: Mapped[str] = mapped_column(String(80))
    tenant_name: Mapped[str] = mapped_column(String(200))
    token_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


password_hasher = PasswordHasher(
    time_cost=settings.argon2_time_cost,
    memory_cost=settings.argon2_memory_cost_kib,
    parallelism=settings.argon2_parallelism,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)
password_hash_semaphore = threading.BoundedSemaphore(settings.password_hash_concurrency)
password_hash_executor = ThreadPoolExecutor(
    max_workers=settings.password_hash_concurrency, thread_name_prefix="password-hash"
)
email_outbox_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="email-outbox")
email_outbox_worker_stop = threading.Event()
PASSWORD_HASH_IN_FLIGHT = 0
PASSWORD_HASH_MAX_IN_FLIGHT = 0
_password_hash_metrics_lock = threading.Lock()


class PasswordHashBusy(RuntimeError):
    """The bounded password-hash capacity is temporarily saturated."""


def _run_password_operation(operation):
    if not password_hash_semaphore.acquire(timeout=settings.password_hash_acquire_timeout_seconds):
        raise PasswordHashBusy from None
    global PASSWORD_HASH_IN_FLIGHT, PASSWORD_HASH_MAX_IN_FLIGHT
    with _password_hash_metrics_lock:
        PASSWORD_HASH_IN_FLIGHT += 1
        PASSWORD_HASH_MAX_IN_FLIGHT = max(PASSWORD_HASH_MAX_IN_FLIGHT, PASSWORD_HASH_IN_FLIGHT)
    try:
        return password_hash_executor.submit(operation).result()
    finally:
        with _password_hash_metrics_lock:
            PASSWORD_HASH_IN_FLIGHT -= 1
        password_hash_semaphore.release()


def _argon2_hash(value: str) -> str:
    return _run_password_operation(lambda: password_hasher.hash(value))


def _auth_busy() -> None:
    raise HTTPException(503, "AUTH_BUSY", headers={"Retry-After": "1"}) from None


def _legacy_b64decode(value: str) -> bytes:
    normalized = value.replace(".", "+")
    normalized += "=" * (-len(normalized) % 4)
    return base64.b64decode(normalized, altchars=b"./", validate=True)


def _verify_legacy_pbkdf2(value: str, encoded: str) -> bool:
    try:
        scheme, rounds_text, salt_text, digest_text = encoded.split("$", 4)[1:]
        if scheme != "pbkdf2-sha256":
            return False
        rounds = int(rounds_text)
        salt = _legacy_b64decode(salt_text)
        expected = _legacy_b64decode(digest_text)
        actual = hashlib.pbkdf2_hmac("sha256", value.encode(), salt, rounds, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, binascii.Error):
        return False


def _verify_password(value: str, encoded: str) -> tuple[bool, bool]:
    """Return (valid, needs_upgrade), including the pre-1-d PBKDF2 format."""
    if encoded.startswith("$argon2id$"):
        try:
            valid = _run_password_operation(lambda: password_hasher.verify(encoded, value))
            return valid, valid and password_hasher.check_needs_rehash(encoded)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False, False
    if encoded.startswith("$pbkdf2-sha256$"):
        return _verify_legacy_pbkdf2(value, encoded), True
    return False, False


DUMMY_PASSWORD_HASH = _argon2_hash(secrets.token_urlsafe(32))


def _access_token(user: User, now: datetime | None = None) -> str:
    issued_at = now or datetime.now(UTC)
    return jwt.encode(
        {
            "sub": user.id,
            "tenant_id": user.tenant_id,
            "roles": user.roles,
            "tv": user.token_version,
            "jti": str(uuid.uuid4()),
            "iss": "madar-auth",
            "aud": "madar-api",
            "exp": issued_at + timedelta(minutes=ACCESS_TOKEN_MINUTES),
        },
        JWT_SECRET,
        algorithm="HS256",
    )


def _platform_access_token(admin: PlatformAdmin, now: datetime | None = None) -> str:
    issued_at = now or datetime.now(UTC)
    return jwt.encode(
        {
            "sub": admin.id,
            "tv": admin.token_version,
            "jti": str(uuid.uuid4()),
            "iat": issued_at,
            "iss": settings.platform_admin_jwt_issuer,
            "aud": settings.platform_admin_jwt_audience,
            "scope": "platform_admin",
            "exp": issued_at + timedelta(minutes=ACCESS_TOKEN_MINUTES),
        },
        settings.platform_admin_jwt_secret,
        algorithm="HS256",
    )


def _platform_auth(request: Request) -> dict:
    authorization = request.headers.get("authorization")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "UNAUTHENTICATED")
    try:
        claims = jwt.decode(
            authorization[7:],
            settings.platform_admin_jwt_secret,
            algorithms=["HS256"],
            audience=settings.platform_admin_jwt_audience,
            issuer=settings.platform_admin_jwt_issuer,
            options={"require": ["sub", "tv", "exp", "iss", "aud", "jti", "scope"]},
        )
    except jwt.PyJWTError:
        raise HTTPException(401, "UNAUTHENTICATED") from None
    if claims.get("scope") != "platform_admin":
        raise HTTPException(403, "FORBIDDEN")
    with Session(engine) as db:
        admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.id == claims["sub"]))
        if admin is None or not admin.is_active or admin.token_version != claims["tv"]:
            raise HTTPException(401, "UNAUTHENTICATED")
    return claims


def _platform_totp_fernet() -> Fernet:
    try:
        return Fernet(settings.platform_admin_totp_encryption_key.encode())
    except (ValueError, TypeError) as exc:
        raise RuntimeError("PLATFORM_ADMIN_TOTP_ENCRYPTION_KEY_INVALID") from exc


def _totp_code(secret: bytes, counter: int) -> str:
    digest = hmac.new(secret, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def _verify_totp(secret: bytes, code: str, now: datetime | None = None) -> bool:
    return _matching_totp_step(secret, code, now) is not None


def _matching_totp_step(secret: bytes, code: str, now: datetime | None = None) -> int | None:
    if not re.fullmatch(r"\d{6}", code):
        return None
    counter = int((now or datetime.now(UTC)).timestamp()) // 30
    for delta in (-1, 0, 1):
        candidate = counter + delta
        if hmac.compare_digest(_totp_code(secret, candidate), code):
            return candidate
    return None


def _new_platform_totp() -> tuple[bytes, str]:
    secret = secrets.token_bytes(20)
    encoded = base64.b32encode(secret).decode().rstrip("=")
    return secret, encoded


def _new_recovery_codes(count: int | None = None) -> list[str]:
    return [secrets.token_urlsafe(12) for _ in range(count or settings.platform_admin_recovery_code_count)]


def _encrypt_platform_totp(encoded_secret: str) -> str:
    return _platform_totp_fernet().encrypt(encoded_secret.encode()).decode()


def _decrypt_platform_totp(admin: PlatformAdmin) -> bytes:
    if not admin.totp_secret_ciphertext:
        raise HTTPException(409, "PLATFORM_TOTP_NOT_ENROLLED")
    try:
        encoded_secret = _platform_totp_fernet().decrypt(admin.totp_secret_ciphertext.encode())
        return base64.b32decode(encoded_secret + b"=" * (-len(encoded_secret) % 8))
    except (InvalidToken, binascii.Error):
        raise HTTPException(503, "PLATFORM_AUTH_UNAVAILABLE") from None


def _verify_platform_step_up(db: Session, admin: PlatformAdmin, password: str, code: str) -> PlatformAdmin:
    if admin is None or not admin.is_active:
        raise HTTPException(401, "UNAUTHENTICATED")
    try:
        valid, _ = _verify_password(password, admin.password_hash)
    except PasswordHashBusy:
        _auth_busy()
    if not valid:
        raise HTTPException(401, "INVALID_CREDENTIALS")
    if admin.totp_secret_ciphertext:
        secret = _decrypt_platform_totp(admin)
        if _matching_totp_step(secret, code) is None:
            raise HTTPException(401, "SECOND_FACTOR_REQUIRED")
    else:
        recovery = db.scalar(
            select(PlatformAdminRecoveryCode)
            .where(
                PlatformAdminRecoveryCode.platform_admin_id == admin.id,
                PlatformAdminRecoveryCode.code_hash == _recovery_code_hash(code),
                PlatformAdminRecoveryCode.used_at.is_(None),
            )
            .with_for_update()
        )
        if recovery is None:
            raise HTTPException(401, "SECOND_FACTOR_REQUIRED")
        recovery.used_at = datetime.now(UTC)
    return admin


def _platform_step_up(db: Session, admin_id: str, password: str, code: str) -> PlatformAdmin:
    admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.id == admin_id).with_for_update())
    if admin is None:
        raise HTTPException(401, "UNAUTHENTICATED")
    return _verify_platform_step_up(db, admin, password, code)


def _replace_platform_recovery_codes(db: Session, admin: PlatformAdmin) -> list[str]:
    codes = _new_recovery_codes()
    db.query(PlatformAdminRecoveryCode).filter(
        PlatformAdminRecoveryCode.platform_admin_id == admin.id,
        PlatformAdminRecoveryCode.used_at.is_(None),
    ).update({"used_at": datetime.now(UTC)}, synchronize_session=False)
    db.add_all(
        PlatformAdminRecoveryCode(
            id=str(uuid.uuid4()),
            platform_admin_id=admin.id,
            code_hash=_recovery_code_hash(code),
        )
        for code in codes
    )
    return codes


def _recovery_code_hash(code: str) -> str:
    return hmac.new(settings.platform_admin_recovery_hmac_key.encode(), code.encode(), hashlib.sha256).hexdigest()


LOGIN_MAX_PER_IP = settings.login_max_per_ip
LOGIN_MAX_PER_ACCOUNT_IP = settings.login_max_per_account_ip
LOGIN_WINDOW_SECONDS = settings.login_window_seconds
ACCESS_TOKEN_MINUTES = settings.access_token_minutes
REFRESH_TOKEN_DAYS = settings.refresh_token_days
ALLOW_PUBLIC_REGISTRATION = settings.allow_public_registration
MAX_XFF_ENTRIES = 64
MAX_XFF_LENGTH = 8192
try:
    TRUSTED_PROXY_NETWORKS = tuple(
        ipaddress.ip_network(value.strip(), strict=False)
        for value in settings.trusted_proxy_cidrs.split(",")
        if value.strip()
    )
except ValueError as exc:
    raise ValueError("TRUSTED_PROXY_CIDRS contains an invalid CIDR") from exc
CLIENT_IP_FALLBACK_TOTAL: Counter[str] = Counter()
AUDIT_WRITE_FAILURE_TOTAL: Counter[str] = Counter()
PREAUTH_MISSING_TOTAL: Counter[str] = Counter()
PREAUTH_DROPPED_TOTAL: Counter[str] = Counter()
PLATFORM_LIMITER_AUDIT_TOTAL: Counter[str] = Counter()
EMAIL_OUTBOX_WORKER_FAILURE_TOTAL: Counter[str] = Counter()
EMAIL_OUTBOX_STUCK_TOTAL: Counter[str] = Counter()
email_outbox_worker_started = False
email_outbox_worker_last_success_at: datetime | None = None
if ENVIRONMENT == "production" and not TRUSTED_PROXY_NETWORKS:
    logger.warning("TRUSTED_PROXY_CIDRS is empty in production; X-Forwarded-For will be ignored")
try:
    rds = redis.from_url(settings.redis_url, decode_responses=True)
except (RedisError, ValueError, TypeError):
    rds = None
try:
    mongo: Database | None = None
    mongo = MongoClient(settings.mongo_url, serverSelectionTimeoutMS=500).supply_events
except (PyMongoError, ValueError):
    mongo = None


def enforce_route_policy(request: Request):
    """Apply the central route policy before a handler executes."""

    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    policy = policy_for_route(request.method, path)
    if policy is None:
        raise RuntimeError(f"No central policy for {request.method} {path}")
    if policy.access == "public":
        return None
    if policy.access == "platform":
        claims = _platform_auth(request)
        request.state.platform_claims = claims
        return claims
    claims = auth(request)
    if policy.requires_tenant and not claims.get("tenant_id"):
        raise HTTPException(401, "UNAUTHENTICATED")
    required_roles = policy.roles - {"authenticated"}
    if required_roles and not set(claims.get("roles", [])) & required_roles:
        raise HTTPException(403, "FORBIDDEN")
    request.state.auth_claims = claims
    return claims


app = FastAPI(
    title=f"Madar Supply Control - {SERVICE} service",
    version="0.3.0",
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
    dependencies=[Depends(enforce_route_policy)],
)
origins = [x.strip() for x in settings.allowed_origins.split(",") if x.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    max_age=600,
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    supplied = request.headers.get("X-Request-ID", "")
    request_id = supplied if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", supplied) else str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
    if request.url.path.startswith("/auth/"):
        response.headers["Cache-Control"] = "no-store"
    if ENVIRONMENT == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(IntegrityError)
def integrity_error_handler(request, exc):
    return fastapi_json_response(409, {"error": "CONFLICT", "message": "RESOURCE_CONFLICT"})


@app.exception_handler(SQLAlchemyTimeoutError)
def sqlalchemy_timeout_handler(request, exc):
    return fastapi_json_response(
        503,
        {"error": "SERVICE_BUSY", "message": "SERVICE_BUSY"},
        headers={"Retry-After": "1"},
    )


def fastapi_json_response(status_code: int, content: dict, headers: dict[str, str] | None = None):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=status_code, content=content, headers=headers)


def emit(db, tenant_id, event_type, aggregate_id, payload):
    event_id = str(uuid.uuid4())
    db.add(Outbox(id=event_id, tenant_id=tenant_id, event_type=event_type, aggregate_id=aggregate_id, payload=payload))
    try:
        if mongo is not None:
            mongo.events.insert_one(
                {
                    "_id": event_id,
                    "tenantId": tenant_id,
                    "type": event_type,
                    "aggregateId": aggregate_id,
                    "data": payload,
                    "occurredAt": datetime.now(UTC),
                }
            )
    except (PyMongoError, OSError):
        logger.warning("Mongo event delivery failed; transactional outbox retained")
    return event_id


def _record_client_ip_fallback(reason: str) -> None:
    CLIENT_IP_FALLBACK_TOTAL[reason] += 1
    # Counters remain per-process until the Prometheus multiprocess design is added.
    logger.debug("client_ip_fallback_total{reason=%s}", reason)


def _normalized_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _trusted_proxy(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in network for network in TRUSTED_PROXY_NETWORKS)


def get_client_ip(request: Request) -> str:
    fallback = request.client.host if request.client else "unknown"
    if not TRUSTED_PROXY_NETWORKS:
        _record_client_ip_fallback("peer_not_trusted")
        return fallback
    if not request.client:
        _record_client_ip_fallback("peer_not_trusted")
        return fallback
    try:
        peer = _normalized_ip(request.client.host)
    except ValueError:
        _record_client_ip_fallback("peer_not_trusted")
        return fallback
    if not _trusted_proxy(peer):
        _record_client_ip_fallback("peer_not_trusted")
        return fallback

    header_values = request.headers.getlist("x-forwarded-for")
    if not header_values or not any(header_values):
        _record_client_ip_fallback("no_xff")
        return fallback
    joined = ",".join(header_values)
    if len(joined) > MAX_XFF_LENGTH:
        _record_client_ip_fallback("too_many_entries")
        return fallback
    raw_values = [value.strip() for value in joined.split(",")]
    if len(raw_values) > MAX_XFF_ENTRIES:
        _record_client_ip_fallback("too_many_entries")
        return fallback
    saw_trusted = False
    for raw_value in reversed(raw_values):
        try:
            address = _normalized_ip(raw_value)
        except ValueError:
            _record_client_ip_fallback("invalid_entry")
            return fallback
        if _trusted_proxy(address):
            saw_trusted = True
            continue
        # Once selected, values to the left are attacker-controlled prefix data.
        return str(address)
    if saw_trusted:
        _record_client_ip_fallback("all_trusted")
        return fallback
    _record_client_ip_fallback("all_trusted")
    return fallback


def rate_limit_ip(value: str) -> str:
    try:
        address = _normalized_ip(value)
    except ValueError:
        return value
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{address}/64", strict=False).network_address) + "/64"
    return str(address)


def redis_available():
    try:
        if not rds:
            raise RuntimeError("redis unavailable")
        rds.ping()
        return True
    except (RedisError, RuntimeError, OSError):
        if ENVIRONMENT == "production":
            raise HTTPException(503, "AUTH_TEMPORARILY_UNAVAILABLE") from None
        logger.warning("Redis unavailable; development security controls are degraded")
        return False


def limiter_key(prefix, value):
    digest = hmac.new(JWT_SECRET.encode(), value.encode(), hashlib.sha256).hexdigest()
    return f"{prefix}:{digest}"


def check_limit(key, limit):
    if not redis_available():
        return
    try:
        if int(rds.get(key) or 0) >= limit:
            raise HTTPException(429, "TOO_MANY_ATTEMPTS", headers={"Retry-After": str(max(1, int(rds.ttl(key))))})
    except HTTPException:
        raise
    except (RedisError, OSError, ValueError, TypeError):
        if ENVIRONMENT == "production":
            raise HTTPException(503, "AUTH_TEMPORARILY_UNAVAILABLE") from None
        logger.warning("Redis limiter read failed")


def hit_limit(key, window=LOGIN_WINDOW_SECONDS):
    if not rds:
        return
    try:
        # Keep INCR and EXPIRE in one Redis transaction so a key cannot lose its TTL.
        pipe = rds.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, window)
        pipe.execute()
    except (RedisError, OSError, ValueError, TypeError):
        if ENVIRONMENT == "production":
            raise HTTPException(503, "AUTH_TEMPORARILY_UNAVAILABLE") from None
        logger.warning("Redis limiter write failed")


def _record_invitation_quota_trip(scope: str, actor_id: str | None, request: Request | None) -> None:
    """Aggregate invitation-quota audit rows to one row per actor/scope/minute."""
    minute = datetime.now(UTC).strftime("%Y%m%d%H%M")
    audit_key = limiter_key("audit-invitation-quota", f"{scope}:{actor_id or 'anonymous'}:{minute}")
    if rds is not None:
        try:
            if not rds.set(audit_key, "1", ex=120, nx=True):
                return
        except (RedisError, OSError, ValueError, TypeError):
            logger.warning("Invitation quota audit aggregation unavailable")
    try:
        with Session(engine) as db:
            write_audit(
                db,
                "invitation_quota_exceeded",
                request=request,
                actor_user_id=actor_id,
                actor_type="platform_admin" if scope == "platform" else "tenant_user",
                tenant_id=None if scope == "platform" else scope,
                details={"result": "quota_exceeded"},
            )
            db.commit()
    except SQLAlchemyError:
        AUDIT_WRITE_FAILURE_TOTAL["invitation_quota_exceeded"] += 1
        logger.error("Invitation quota audit write failed")


def _enforce_invitation_quota(
    scope: str,
    recipient: str,
    *,
    actor_id: str | None = None,
    request: Request | None = None,
) -> None:
    tenant_hour_key = limiter_key("invitation-tenant-hour", scope)
    tenant_day_key = limiter_key("invitation-tenant-day", scope)
    recipient_key = limiter_key("invitation-recipient", f"{scope}:{recipient.strip().lower()}")
    user_key = limiter_key("invitation-user", f"{scope}:{actor_id or 'anonymous'}")
    ip_value = rate_limit_ip(get_client_ip(request)) if request is not None else "unknown"
    ip_key = limiter_key("invitation-ip", f"{scope}:{ip_value}")
    limits = (
        (tenant_hour_key, settings.invitation_max_per_tenant, settings.invitation_window_seconds),
        (tenant_day_key, settings.invitation_max_per_tenant_day, settings.invitation_day_window_seconds),
        (user_key, settings.invitation_max_per_user, settings.invitation_window_seconds),
        (ip_key, settings.invitation_max_per_ip, settings.invitation_window_seconds),
        (recipient_key, settings.invitation_max_per_recipient, settings.invitation_window_seconds),
    )
    try:
        for key, limit, _window in limits:
            check_limit(key, limit)
    except HTTPException as exc:
        if exc.status_code == 429:
            _record_invitation_quota_trip(scope, actor_id, request)
            raise HTTPException(429, "INVITATION_QUOTA_EXCEEDED", headers=exc.headers) from None
        raise
    for key, _limit, window in limits:
        hit_limit(key, window)


def _current_token_version(user_id: str) -> tuple[int, bool]:
    """Return (version, active) from PostgreSQL, the auth invalidation source of truth."""
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.id == user_id))
        if user is None:
            raise HTTPException(401, "UNAUTHENTICATED") from None
        return user.token_version, user.is_active


def _bump_token_version(db: Session, user: User, reason: str, request: Request | None = None) -> int:
    now = datetime.now(UTC)
    user.token_version += 1
    db.query(RefreshToken).filter(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": now}, synchronize_session=False
    )
    emit(db, user.tenant_id, f"security.{reason}", user.id, {"tokenVersion": user.token_version})
    write_audit(
        db,
        reason,
        request=request,
        actor_user_id=user.id,
        tenant_id=user.tenant_id,
        target_type="user",
        target_id=user.id,
        details={"tokenVersion": user.token_version},
    )
    db.commit()
    return user.token_version


def auth(request: Request):
    cached_claims = getattr(request.state, "auth_claims", None)
    if cached_claims is not None:
        return cached_claims
    authorization = request.headers.get("authorization")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "UNAUTHENTICATED") from None
    try:
        claims = jwt.decode(
            authorization[7:],
            JWT_SECRET,
            algorithms=["HS256"],
            audience="madar-api",
            issuer="madar-auth",
            options={"require": ["sub", "tenant_id", "roles", "tv", "exp", "iss", "aud", "jti"]},
        )
        current_version, active = _current_token_version(str(claims["sub"]))
        if not active or int(claims["tv"]) != current_version:
            raise HTTPException(401, "UNAUTHENTICATED") from None
        try:
            if rds and rds.get(f"jwt-deny:{claims['jti']}"):
                raise HTTPException(401, "UNAUTHENTICATED") from None
        except HTTPException:
            raise
        except (RedisError, OSError, ValueError, TypeError):
            # Redis is an optional deny-list accelerator; PostgreSQL remains authoritative for auth.
            logger.warning("Redis JWT deny-list read failed; continuing with database auth")
        request.state.auth_claims = claims
        return claims
    except HTTPException:
        raise
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        raise HTTPException(401, "UNAUTHENTICATED") from None


def digest_body(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def money(value):
    return format(Decimal(value or 0).quantize(Decimal("0.0001")), "f")


def require_idem(key, tenant, route, body):
    if not key or len(key) > 200:
        raise HTTPException(400, "Idempotency-Key header is required")
    return digest_body(body)


def claim_idem(db, key, tenant, route, body):
    digest = require_idem(key, tenant, route, body)
    existing = db.scalar(
        select(IdempotencyKey)
        .where(IdempotencyKey.tenant_id == tenant, IdempotencyKey.route == route, IdempotencyKey.key == key)
        .with_for_update()
    )
    if existing:
        if existing.request_hash != digest:
            raise HTTPException(409, "IDEMPOTENCY_KEY_REUSED")
        if existing.status == "done":
            return existing, existing.response
        raise HTTPException(409, "IDEMPOTENCY_REQUEST_IN_PROGRESS") from None
    row = IdempotencyKey(
        id=str(uuid.uuid4()), tenant_id=tenant, route=route, key=key, request_hash=digest, status="processing"
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            # IntegrityError is constrained by uq_idem_tenant_route_key, so this
            # tenant predicate is equivalent after the conflicting insert.
            select(IdempotencyKey)
            .where(IdempotencyKey.tenant_id == tenant, IdempotencyKey.route == route, IdempotencyKey.key == key)
            .with_for_update()
        )
        if existing and existing.request_hash == digest and existing.status == "done":
            return existing, existing.response
        raise HTTPException(409, "IDEMPOTENCY_REQUEST_IN_PROGRESS") from None
    return row, None


AUDIT_DETAIL_KEYS_BY_ACTION = {
    "login_failed": {"result"},
    "login_succeeded": {"result"},
    "refresh_token_reuse": {"familyId"},
    "password_changed": {"tokenVersion"},
    "logout_all": {"tokenVersion"},
    "role_changed": {"tokenVersion", "role"},
    "account_disabled": {"tokenVersion", "is_active"},
    "invitation_created": {"role"},
    "invitation_cancelled": {"reason"},
    "email_verification_succeeded": set(),
    "password_reset_requested": {"result"},
    "password_reset_confirmed": set(),
    "platform_login_succeeded": set(),
    "platform_login_failed": {"result"},
    "platform_second_factor_failed": {"result"},
    "platform_login_limiter_tripped": {"result"},
    "platform_recovery_code_used": set(),
    "platform_tenant_invitation_created": set(),
    "platform_tenant_invitation_resent": set(),
    "platform_tenant_invitation_cancelled": set(),
    "platform_admin_bootstrapped": set(),
    "platform_totp_enrolled": set(),
    "platform_totp_rotated": set(),
    "platform_totp_revoked": set(),
    "platform_recovery_codes_replaced": set(),
    "platform_logout": set(),
    "platform_password_changed": set(),
    "platform_admin_status_changed": {"is_active"},
    "platform_break_glass": {"reason"},
    "platform_limiter_lock_cleared": set(),
    "invitation_quota_exceeded": {"result"},
    "preauth_events_dropped": {"result"},
}


def _audit_details(action: str, details: dict | None) -> dict:
    clean = details or {}
    allowed = AUDIT_DETAIL_KEYS_BY_ACTION.get(action, set())
    if any(key not in allowed for key in clean):
        raise ValueError("AUDIT_DETAILS_KEY_NOT_ALLOWED")
    # Keys are already constrained by the event-specific allow-list. Inspect only
    # values here so the approved metadata key ``tokenVersion`` is not rejected
    # merely because its name contains the word "token".
    serialized = json.dumps(list(clean.values()), sort_keys=True, default=str).lower()
    if any(secret in serialized for secret in ("password", "token", "secret", "email")):
        raise ValueError("AUDIT_DETAILS_SECRET_NOT_ALLOWED")
    return clean


def _audit_ip_fields(request: Request | None) -> tuple[str | None, str | None, str | None]:
    raw = get_client_ip(request) if request is not None else None
    if not raw or raw == "unknown":
        return None, None, None
    try:
        address = _normalized_ip(raw)
    except ValueError:
        return None, None, None
    prefix = str(ipaddress.ip_network(f"{address}/24" if address.version == 4 else f"{address}/48", strict=False))
    digest = hmac.new(settings.audit_ip_hmac_key.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return prefix, digest, settings.audit_ip_key_id


def write_audit(
    db: Session,
    action: str,
    *,
    request: Request | None = None,
    actor_user_id: str | None = None,
    actor_type: str | None = None,
    tenant_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    subject_email: str | None = None,
    details: dict | None = None,
) -> None:
    ip_prefix, ip_hash, ip_key_id = _audit_ip_fields(request)
    subject_hash = (
        hmac.new(
            settings.audit_subject_hmac_key.encode(),
            subject_email.strip().lower().encode(),
            hashlib.sha256,
        ).hexdigest()
        if subject_email
        else None
    )
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor_user_id=actor_user_id,
            actor_type=actor_type or ("tenant_user" if actor_user_id else "system"),
            tenant_id=tenant_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            ip_prefix=ip_prefix,
            ip_hash=ip_hash,
            ip_key_id=ip_key_id,
            subject_hash=subject_hash,
            request_id=getattr(request.state, "request_id", None) if request is not None else None,
            details=_audit_details(action, details),
        )
    )


def _write_platform_audit(
    action: str,
    request: Request,
    *,
    admin_id: str | None = None,
    subject_email: str | None = None,
) -> None:
    if action == "platform_login_limiter_tripped":
        _write_platform_limiter_audit_aggregated(request, admin_id=admin_id)
        return
    try:
        with Session(engine) as db:
            write_audit(
                db,
                action,
                request=request,
                actor_user_id=admin_id,
                actor_type="platform_admin" if admin_id else "anonymous",
                target_type="platform_admin" if admin_id else None,
                target_id=admin_id,
                subject_email=subject_email,
                details={"result": "failed"},
            )
            db.commit()
    except SQLAlchemyError:
        AUDIT_WRITE_FAILURE_TOTAL[action] += 1
        logger.error("Platform audit write failed", extra={"audit_action": action})


def _write_platform_limiter_audit_aggregated(request: Request, *, admin_id: str | None) -> None:
    """Bound pre-auth limiter audit rows while retaining a distributed counter."""
    minute = datetime.now(UTC).strftime("%Y%m%d%H%M")
    subject = admin_id or "anonymous"
    per_admin_key = limiter_key("audit-platform-limiter", f"{subject}:{minute}")
    global_key = limiter_key("audit-platform-limiter-cap", minute)
    try:
        if rds is None:
            raise RedisError("redis unavailable")
        admin_count = int(rds.incr(per_admin_key))
        if admin_count == 1:
            rds.expire(per_admin_key, 120)
        global_count = int(rds.incr(global_key))
        if global_count == 1:
            rds.expire(global_key, 120)
        PLATFORM_LIMITER_AUDIT_TOTAL["blocked"] += 1
        if global_count > settings.preauth_audit_max_rows_per_minute:
            PREAUTH_DROPPED_TOTAL["platform_login_limiter_tripped"] += 1
            logger.warning("platform second-factor limiter lock active", extra={"admin_id": admin_id})
            summary_key = limiter_key("audit-platform-limiter-summary", minute)
            if rds.set(summary_key, "1", ex=120, nx=True):
                with Session(engine) as db:
                    write_audit(
                        db,
                        "preauth_events_dropped",
                        request=request,
                        actor_type="anonymous",
                        details={"result": "platform_limiter_global_cap"},
                    )
                    db.commit()
            return
        if admin_count != 1:
            return
    except (RedisError, OSError, ValueError, TypeError):
        logger.warning("Platform limiter audit aggregation unavailable")
        if ENVIRONMENT == "production":
            return
    try:
        with Session(engine) as db:
            write_audit(
                db,
                "platform_login_limiter_tripped",
                request=request,
                actor_user_id=admin_id,
                actor_type="platform_admin" if admin_id else "anonymous",
                target_type="platform_admin" if admin_id else None,
                target_id=admin_id,
                details={"result": "aggregated_minute"},
            )
            db.commit()
    except SQLAlchemyError:
        AUDIT_WRITE_FAILURE_TOTAL["platform_login_limiter_tripped"] += 1
        logger.error("Platform limiter audit write failed")


def write_pre_auth_audit(
    action: str, *, request: Request, subject_email: str | None = None, target_id: str | None = None
) -> None:
    if action == "login_failed" and target_id is None:
        # Nonexistent-account probes are high-cardinality attacker input. Keep a
        # bounded Redis counter/metric instead of opening one DB transaction per email.
        PREAUTH_MISSING_TOTAL["login_failed"] += 1
        if rds is not None:
            try:
                counter_key = limiter_key("preauth-missing", datetime.now(UTC).strftime("%Y%m%d%H%M"))
                hit_limit(counter_key, 60)
            except (RedisError, OSError, ValueError, TypeError):
                logger.error("Pre-auth missing-account counter failed")
        return

    if rds is not None:
        prefix = _audit_ip_fields(request)[0] or "unknown"
        subject_key = target_id or prefix
        audit_key = limiter_key(
            "audit-preauth",
            f"{action}:{subject_key}:{prefix}",
        )
        try:
            # One event per action/account/IP per minute prevents audit-table flooding;
            # the login limiter still records and enforces every failed attempt.
            if not rds.set(audit_key, "1", ex=60, nx=True):
                return
            cap_key = limiter_key("audit-preauth-cap", datetime.now(UTC).strftime("%Y%m%d%H%M"))
            count = int(rds.incr(cap_key))
            if count == 1:
                rds.expire(cap_key, 60)
            if count > settings.preauth_audit_max_rows_per_minute:
                PREAUTH_DROPPED_TOTAL[action] += 1
                dropped_key = f"{cap_key}:summary"
                if rds.set(dropped_key, "1", ex=60, nx=True):
                    try:
                        with Session(engine) as summary_db:
                            write_audit(
                                summary_db,
                                "preauth_events_dropped",
                                request=request,
                                details={"result": "global_cap"},
                            )
                            summary_db.commit()
                    except SQLAlchemyError:
                        AUDIT_WRITE_FAILURE_TOTAL["preauth_events_dropped"] += 1
                        logger.error("Pre-auth drop summary write failed")
                return
        except (RedisError, OSError, ValueError, TypeError):
            logger.warning("Pre-auth audit rate limiter unavailable; writing event")
    try:
        with Session(engine) as audit_db:
            write_audit(
                audit_db,
                action,
                request=request,
                target_type="user" if target_id else None,
                target_id=target_id,
                subject_email=subject_email,
                details={"result": "failed"},
            )
            audit_db.commit()
    except SQLAlchemyError:
        AUDIT_WRITE_FAILURE_TOTAL[action] += 1
        logger.error("Pre-auth audit write failed", extra={"audit_action": action})


def finish_idem(row, response):
    row.response = response
    row.status = "done"


def password_is_weak(value: str, email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    if len(value) < 10 or len(value) > 128 or (local and local in value.lower()):
        return True
    if len(set(value)) == 1 or value in {"0123456789", "1234567890", "abcdefghijklmnopqrstuvwxyz", "qwertyuiop"}:
        return True
    try:
        with open(os.path.join(os.path.dirname(__file__), "common_passwords.txt"), encoding="utf-8") as f:
            if value.lower() in {line.strip().lower() for line in f if line.strip()}:
                return True
    except OSError:
        logger.warning("Common password list unavailable")
    return False


def _issue_email_action_token(db: Session, user: User, purpose: str, ttl_minutes: int) -> str:
    now = datetime.now(UTC)
    db.query(EmailActionToken).filter(
        EmailActionToken.user_id == user.id,
        EmailActionToken.purpose == purpose,
        EmailActionToken.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)
    # The raw bearer token is generated only by the outbox worker immediately
    # before delivery; the database stores only a non-usable placeholder hash.
    action_id = str(uuid.uuid4())
    db.add(
        EmailActionToken(
            id=action_id,
            user_id=user.id,
            tenant_id=user.tenant_id,
            purpose=purpose,
            token_hash=hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
            expires_at=now + timedelta(minutes=ttl_minutes),
        )
    )
    return action_id


def _user_action_email(email: str, purpose: str, raw_token: str) -> OutgoingEmail:
    if purpose == "email_verification":
        path = "/auth/verify-email"
        subject = "Verify your Madar email address"
        message = f"Verify your email with this one-time token: {raw_token}"
    elif purpose == "password_reset":
        path = "/auth/password-reset/confirm"
        subject = "Reset your Madar password"
        message = f"Reset your password with this one-time token: {raw_token}"
    else:
        raise ValueError("EMAIL_ACTION_PURPOSE_INVALID")
    return OutgoingEmail(
        to=email,
        subject=subject,
        text=f"{message}\nEndpoint: {settings.email_base_url}{path}",
    )


def _queue_email(db: Session, tenant_id: str, aggregate_id: str, payload: dict) -> str:
    event_id = str(uuid.uuid4())
    db.add(
        Outbox(
            id=event_id,
            tenant_id=tenant_id,
            event_type="email.send",
            aggregate_id=aggregate_id,
            payload=payload,
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(UTC),
        )
    )
    return event_id


def _claim_email_outbox() -> str | None:
    now = datetime.now(UTC)
    with Session(engine) as db:
        event = db.scalar(
            select(Outbox)
            .where(
                Outbox.event_type == "email.send",
                (
                    (Outbox.status == "pending")
                    & (Outbox.next_attempt_at <= now)
                    & (Outbox.locked_until.is_(None) | (Outbox.locked_until < now))
                )
                | ((Outbox.status == "processing") & (Outbox.locked_until < now)),
            )
            .order_by(Outbox.created_at)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            return None
        if event.status == "processing":
            EMAIL_OUTBOX_STUCK_TOTAL["lease_expired"] += 1
        if event.attempts >= settings.email_outbox_max_attempts:
            event.status = "dead"
            event.locked_until = None
            event.last_error = "OUTBOX_LEASE_EXPIRED_MAX_ATTEMPTS"
            db.commit()
            logger.error("Email outbox lease expired at retry limit", extra={"event_id": event.id})
            return None
        event.status = "processing"
        event.attempts += 1
        event.locked_until = now + timedelta(seconds=settings.email_outbox_lease_seconds)
        db.commit()
        return event.id


def _render_email_intent(db: Session, event: Outbox) -> tuple[OutgoingEmail, str | None]:
    payload = event.payload
    template = payload.get("template")
    if template in {"email_verification", "password_reset"}:
        action = db.get(EmailActionToken, payload["action_id"])
        if action is None:
            raise ValueError("EMAIL_ACTION_NOT_FOUND")
        user = db.get(User, action.user_id)
        if user is None:
            raise ValueError("EMAIL_ACTION_USER_NOT_FOUND")
        raw = secrets.token_urlsafe(48)
        ttl_minutes = int(
            payload.get(
                "ttl_minutes",
                settings.email_verification_minutes
                if template == "email_verification"
                else settings.password_reset_minutes,
            )
        )
        action.expires_at = datetime.now(UTC) + timedelta(minutes=ttl_minutes)
        action.token_hash = hashlib.sha256(raw.encode()).hexdigest()
        return _user_action_email(user.email, template, raw), raw
    if template == "platform_tenant_invitation":
        invitation = db.get(PlatformTenantInvitation, event.aggregate_id)
        if invitation is None or invitation.used_at is not None:
            raise ValueError("PLATFORM_INVITATION_NOT_FOUND")
        raw = secrets.token_urlsafe(48)
        invitation.expires_at = datetime.now(UTC) + timedelta(hours=72)
        invitation.token_hash = hashlib.sha256(raw.encode()).hexdigest()
        return (
            OutgoingEmail(
                to=invitation.email,
                subject="Create your Madar tenant",
                text=(
                    f"Create your tenant with this one-time token: {raw}\n"
                    f"Endpoint: {settings.email_base_url}/platform/tenants/accept-invitation"
                ),
            ),
            raw,
        )
    if template == "user_invitation":
        user_invitation = db.get(Invitation, event.aggregate_id)
        if user_invitation is None or user_invitation.used_at is not None:
            raise ValueError("USER_INVITATION_NOT_FOUND")
        raw = secrets.token_urlsafe(32)
        user_invitation.expires_at = datetime.now(UTC) + timedelta(hours=72)
        user_invitation.token_hash = hashlib.sha256(raw.encode()).hexdigest()
        return (
            OutgoingEmail(
                to=user_invitation.email,
                subject="You have been invited to Madar",
                text=(
                    f"Accept your invitation with this one-time token: {raw}\n"
                    f"Endpoint: {settings.email_base_url}/auth/accept-invitation"
                ),
            ),
            raw,
        )
    raise ValueError("EMAIL_TEMPLATE_INVALID")


def _permanent_email_error(exc: BaseException) -> bool:
    return isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError, smtplib.SMTPAuthenticationError))


def _deliver_email_outbox_once() -> str | None:
    event_id = _claim_email_outbox()
    if event_id is None:
        return None
    with Session(engine) as db:
        event = db.get(Outbox, event_id)
        if event is None:
            return None
        try:
            message, generated_token = _render_email_intent(db, event)
            db.commit()
        except (ValueError, KeyError, TypeError) as exc:
            event.status = "dead"
            event.last_error = str(exc)[:2000]
            event.locked_until = None
            db.commit()
            logger.error("Email outbox poison message dead-lettered", extra={"event_id": event.id})
            return None
    try:
        email_sender.send(message)
    except Exception as exc:  # noqa: BLE001 — sender boundary must classify every failure as retryable.
        with Session(engine) as db:
            event = db.get(Outbox, event_id)
            if event is not None:
                event.last_error = str(exc)[:2000]
                event.locked_until = None
                if _permanent_email_error(exc) or event.attempts >= settings.email_outbox_max_attempts:
                    event.status = "dead"
                else:
                    event.status = "pending"
                    delay = min(
                        settings.email_outbox_max_backoff_seconds,
                        settings.email_outbox_base_backoff_seconds * (2 ** (event.attempts - 1)),
                    )
                    event.next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
                db.commit()
        logger.error(
            "Email outbox delivery failed",
            extra={"event_id": event_id, "permanent": _permanent_email_error(exc)},
        )
        return None
    with Session(engine) as db:
        event = db.get(Outbox, event_id)
        if event is not None:
            db.delete(event)
            db.commit()
    return generated_token


def _dispatch_email_outbox() -> str | None:
    if ENVIRONMENT in {"development", "test"}:
        return _deliver_email_outbox_once()
    else:
        email_outbox_executor.submit(_deliver_email_outbox_once)
        return None


def _email_outbox_worker_loop() -> None:
    global email_outbox_worker_last_success_at
    while not email_outbox_worker_stop.wait(settings.email_outbox_poll_seconds):
        try:
            _deliver_email_outbox_once()
            email_outbox_worker_last_success_at = datetime.now(UTC)
        except Exception:
            EMAIL_OUTBOX_WORKER_FAILURE_TOTAL["iteration"] += 1
            logger.exception("Email outbox worker iteration failed")


if ENVIRONMENT in {"staging", "production"}:
    email_outbox_worker_started = True
    threading.Thread(target=_email_outbox_worker_loop, name="email-outbox-worker", daemon=True).start()


class StrictInputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Register(StrictInputModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    display_name: str
    tenant_code: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    tenant_name: str = Field(min_length=2, max_length=200)

    @model_validator(mode="after")
    def validate_password(self):
        if password_is_weak(self.password, str(self.email)):
            raise ValueError("PASSWORD_TOO_WEAK")
        return self


class Login(StrictInputModel):
    email: EmailStr
    password: str = Field(max_length=128)


class ChangePasswordIn(StrictInputModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)


class UserPatch(StrictInputModel):
    role: Literal["admin", "purchasing", "inventory", "viewer"] | None = None
    is_active: bool | None = None


class InvitationIn(StrictInputModel):
    email: EmailStr
    role: Literal["admin", "purchasing", "inventory", "viewer"]


class AcceptInvitation(StrictInputModel):
    token: str = Field(min_length=20)
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(min_length=1, max_length=200)


class VerifyEmailIn(StrictInputModel):
    token: str = Field(min_length=20, max_length=256)


class PasswordResetRequestIn(StrictInputModel):
    email: EmailStr


class PasswordResetConfirmIn(StrictInputModel):
    token: str = Field(min_length=20, max_length=256)
    new_password: str = Field(min_length=10, max_length=128)


class PlatformAdminLoginIn(StrictInputModel):
    email: EmailStr
    password: str = Field(max_length=128)
    totp_code: str = Field(min_length=6, max_length=32)


class PlatformAdminTOTPIn(StrictInputModel):
    current_password: str = Field(min_length=10, max_length=128)
    current_totp_code: str = Field(min_length=6, max_length=64)


class PlatformAdminPasswordIn(StrictInputModel):
    current_password: str = Field(min_length=10, max_length=128)
    current_totp_code: str = Field(min_length=6, max_length=64)
    new_password: str = Field(min_length=10, max_length=128)


class PlatformAdminActivationIn(StrictInputModel):
    current_password: str = Field(min_length=10, max_length=128)
    current_totp_code: str = Field(min_length=6, max_length=64)
    is_active: bool


class PlatformTenantInvitationIn(StrictInputModel):
    email: EmailStr
    tenant_code: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    tenant_name: str = Field(min_length=2, max_length=200)


class AcceptPlatformTenantInvitationIn(StrictInputModel):
    token: str = Field(min_length=20, max_length=256)
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(min_length=1, max_length=200)


class RefreshIn(StrictInputModel):
    refresh_token: str = Field(min_length=20, max_length=256)


class SupplierIn(StrictInputModel):
    supplier_code: str
    legal_name: str
    lead_time_days: int = Field(ge=0, default=0)


class ProductIn(StrictInputModel):
    sku: str
    name: str
    unit_of_measure: str = "unit"
    reorder_point: Decimal = Field(ge=0, default=Decimal("0"))


class WarehouseIn(StrictInputModel):
    code: str
    name: str


class AdjustIn(StrictInputModel):
    warehouse_id: str
    product_id: str
    quantity: Decimal
    movement_type: Literal["receipt", "adjustment", "issue"] = "receipt"


class LineIn(StrictInputModel):
    product_id: str
    ordered_qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(ge=0, le=1, default=Decimal("0"))


class POIn(StrictInputModel):
    supplier_id: str
    warehouse_id: str
    currency: str = Field(default="USD", min_length=3, max_length=3)
    lines: list[LineIn] = Field(min_length=1)
    notes: str | None = None


@app.get("/health/live")
async def health_live():
    return {"status": "ok"}


@app.get("/health/ready")
async def health_ready():
    checks = {"database": False, "redis": False, "email_outbox_worker": True}
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        checks["database"] = True
    except SQLAlchemyError:
        logger.warning("Readiness database check failed")
    try:
        if rds:
            rds.ping()
            checks["redis"] = True
    except (RedisError, OSError):
        logger.warning("Readiness Redis check failed")
    if ENVIRONMENT in {"staging", "production"}:
        checks["email_outbox_worker"] = email_outbox_worker_started and email_outbox_worker_last_success_at is not None
    if not all(checks.values()):
        raise HTTPException(503, {"status": "not_ready", "checks": checks})
    return {"status": "ready", "checks": checks}


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE, "environment": ENVIRONMENT}


@app.post("/auth/register", status_code=201)
def register(request: Request, x: Register):
    if not ALLOW_PUBLIC_REGISTRATION:
        raise HTTPException(403, "REGISTRATION_DISABLED")
    registration_key = limiter_key("registration", rate_limit_ip(get_client_ip(request)))
    check_limit(registration_key, settings.registration_max_per_ip)
    hit_limit(registration_key, settings.login_window_seconds)
    email = str(x.email).strip().lower()
    with Session(engine) as db:
        tenant_exists = db.scalar(select(Tenant).where(Tenant.code == x.tenant_code)) is not None
        email_exists = db.scalar(select(User).where(User.email == email)) is not None
        if tenant_exists or email_exists:
            logger.info("Registration conflict for normalized identity")
            raise HTTPException(409, "REGISTRATION_FAILED")
        tenant = Tenant(id=str(uuid.uuid4()), code=x.tenant_code, name=x.tenant_name)
        db.add(tenant)
        db.flush()
        try:
            password_hash = _argon2_hash(x.password)
        except PasswordHashBusy:
            _auth_busy()
        user = User(
            id=str(uuid.uuid4()),
            tenant_id=tenant.id,
            email=email,
            display_name=x.display_name,
            password_hash=password_hash,
            roles=["admin"],
        )
        db.add(user)
        verification_action_id = _issue_email_action_token(
            db, user, "email_verification", settings.email_verification_minutes
        )
        registered_user_id = user.id
        registered_tenant_id = tenant.id
        registered_email = user.email
        registered_roles = user.roles
        _queue_email(
            db,
            tenant.id,
            user.id,
            {
                "template": "email_verification",
                "action_id": verification_action_id,
                "ttl_minutes": settings.email_verification_minutes,
            },
        )
        db.commit()
    _dispatch_email_outbox()
    return {
        "data": {
            "id": registered_user_id,
            "tenant_id": registered_tenant_id,
            "email": registered_email,
            "roles": registered_roles,
        }
    }


@app.post("/auth/verify-email")
def verify_email(x: VerifyEmailIn):
    token_hash = hashlib.sha256(x.token.encode()).hexdigest()
    now = datetime.now(UTC)
    with Session(engine) as db:
        action = db.scalar(
            select(EmailActionToken)
            .where(
                EmailActionToken.token_hash == token_hash,
                EmailActionToken.purpose == "email_verification",
            )
            .with_for_update()
        )
        if action is None or action.consumed_at is not None or action.expires_at.replace(tzinfo=UTC) <= now:
            raise HTTPException(400, "EMAIL_VERIFICATION_INVALID_OR_EXPIRED")
        user = db.scalar(select(User).where(User.id == action.user_id, User.tenant_id == action.tenant_id))
        if user is None:
            raise HTTPException(400, "EMAIL_VERIFICATION_INVALID_OR_EXPIRED")
        user.email_verified_at = now
        action.consumed_at = now
        write_audit(
            db,
            "email_verification_succeeded",
            actor_user_id=user.id,
            tenant_id=user.tenant_id,
            target_type="user",
            target_id=user.id,
        )
        db.commit()
    return {"data": {"verified": True}}


@app.post("/auth/password-reset/request", status_code=202)
def request_password_reset(x: PasswordResetRequestIn, request: Request):
    # Models the anti-enumeration contract: every syntactically valid request has the same response.
    email = str(x.email).strip().lower()
    keys = (
        limiter_key("password-reset-ip", rate_limit_ip(get_client_ip(request))),
        limiter_key("password-reset-email", email),
    )
    try:
        check_limit(keys[0], settings.password_reset_max_per_ip)
        check_limit(keys[1], settings.password_reset_max_per_email)
    except HTTPException as exc:
        if exc.status_code == 429:
            return {"data": {"accepted": True}}
        raise
    for key in keys:
        hit_limit(key, settings.password_reset_window_seconds)
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
        if user is not None:
            user_email = user.email
            action_id = _issue_email_action_token(db, user, "password_reset", settings.password_reset_minutes)
            reset_user_id = user.id
            _queue_email(
                db,
                user.tenant_id,
                user.id,
                {
                    "template": "password_reset",
                    "action_id": action_id,
                    "ttl_minutes": settings.password_reset_minutes,
                },
            )
            db.commit()
        else:
            action_id = None
            user_email = None
            reset_user_id = None
    write_pre_auth_audit("password_reset_requested", request=request, target_id=reset_user_id)
    if user_email is not None and action_id is not None:
        _dispatch_email_outbox()
    return {"data": {"accepted": True}}


@app.post("/auth/password-reset/confirm")
def confirm_password_reset(x: PasswordResetConfirmIn, request: Request):
    token_hash = hashlib.sha256(x.token.encode()).hexdigest()
    now = datetime.now(UTC)
    with Session(engine) as db:
        action = db.scalar(
            select(EmailActionToken)
            .where(
                EmailActionToken.token_hash == token_hash,
                EmailActionToken.purpose == "password_reset",
            )
            .with_for_update()
        )
        if action is None or action.consumed_at is not None or action.expires_at.replace(tzinfo=UTC) <= now:
            raise HTTPException(400, "PASSWORD_RESET_INVALID_OR_EXPIRED")
        user = db.scalar(select(User).where(User.id == action.user_id, User.tenant_id == action.tenant_id))
        if user is None or not user.is_active:
            raise HTTPException(400, "PASSWORD_RESET_INVALID_OR_EXPIRED")
        if password_is_weak(x.new_password, user.email):
            raise HTTPException(422, "PASSWORD_TOO_WEAK")
        try:
            user.password_hash = _argon2_hash(x.new_password)
        except PasswordHashBusy:
            _auth_busy()
        action.consumed_at = now
        write_audit(
            db,
            "password_reset_confirmed",
            request=request,
            actor_user_id=user.id,
            tenant_id=user.tenant_id,
            target_type="user",
            target_id=user.id,
        )
        _bump_token_version(db, user, "password_changed", request)
    return {"data": {"reset": True}}


@app.post("/auth/login")
def login(request: Request, x: Login):
    email = str(x.email).strip().lower()
    ip = rate_limit_ip(get_client_ip(request))
    acct_key = limiter_key("login-fail:acct", f"{email}:{ip}")
    ip_key = limiter_key("login-fail:ip", ip)
    check_limit(ip_key, LOGIN_MAX_PER_IP)
    check_limit(acct_key, LOGIN_MAX_PER_ACCOUNT_IP)
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.email == email))
        stored_hash = user.password_hash if user else DUMMY_PASSWORD_HASH
        user_id = user.id if user else None
        user_active = user.is_active if user else False

    # Never hold a SQLAlchemy connection while Argon2 runs. Failed-login audit
    # opens its own short transaction only after this read Session is closed.
    try:
        valid, needs_upgrade = _verify_password(x.password, stored_hash)
    except PasswordHashBusy:
        _auth_busy()
    if (
        user is None
        or not user_active
        or not valid
        or (settings.require_verified_email and user.email_verified_at is None)
    ):
        hit_limit(ip_key)
        hit_limit(acct_key)
        write_pre_auth_audit(
            "login_failed",
            request=request,
            subject_email=email if user is None else None,
            target_id=user_id,
        )
        raise HTTPException(401, "INVALID_CREDENTIALS")
    if rds:
        try:
            rds.delete(acct_key)
        except (RedisError, OSError):
            logger.warning("Redis account limiter cleanup failed")
    upgraded_hash = None
    if needs_upgrade:
        try:
            upgraded_hash = _argon2_hash(x.password)
        except PasswordHashBusy:
            _auth_busy()

    # Re-open only for the short state-changing transaction.
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None or not user.is_active:
            raise HTTPException(401, "INVALID_CREDENTIALS") from None
        if upgraded_hash is not None:
            user.password_hash = upgraded_hash
        now = datetime.now(UTC)
        token = _access_token(user, now)
        raw_refresh = secrets.token_urlsafe(48)
        db.add(
            RefreshToken(
                id=str(uuid.uuid4()),
                user_id=user.id,
                tenant_id=user.tenant_id,
                token_hash=hashlib.sha256(raw_refresh.encode()).hexdigest(),
                family_id=str(uuid.uuid4()),
                expires_at=now + timedelta(days=REFRESH_TOKEN_DAYS),
            )
        )
        write_audit(
            db,
            "login_succeeded",
            request=request,
            actor_user_id=user.id,
            tenant_id=user.tenant_id,
            target_type="user",
            target_id=user.id,
            details={"result": "success"},
        )
        db.commit()
        return {"access_token": token, "refresh_token": raw_refresh, "token_type": "bearer", "roles": user.roles}


@app.post("/platform/auth/login")
def platform_admin_login(x: PlatformAdminLoginIn, request: Request):
    email = str(x.email).strip().lower()
    ip = rate_limit_ip(get_client_ip(request))
    ip_key = limiter_key("platform-login-ip", ip)
    admin_key = limiter_key("platform-login-admin-ip", f"{email}:{ip}")
    try:
        check_limit(ip_key, settings.platform_login_max_per_ip)
        check_limit(admin_key, settings.platform_login_max_per_admin)
    except HTTPException as exc:
        if exc.status_code == 429:
            _write_platform_audit("platform_login_limiter_tripped", request, subject_email=email)
        raise
    with Session(engine) as db:
        admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email))
        stored_hash = admin.password_hash if admin is not None else DUMMY_PASSWORD_HASH
        admin_id = admin.id if admin is not None else None
        active = admin.is_active if admin is not None else False
    try:
        valid, _ = _verify_password(x.password, stored_hash)
    except PasswordHashBusy:
        _auth_busy()
    if not valid or not active or admin_id is None:
        hit_limit(ip_key, settings.platform_login_window_seconds)
        hit_limit(admin_key, settings.platform_login_window_seconds)
        _write_platform_audit("platform_login_failed", request, admin_id=admin_id, subject_email=email)
        raise HTTPException(401, "INVALID_CREDENTIALS")

    second_factor_key = limiter_key("platform-second-factor", admin_id)
    try:
        check_limit(second_factor_key, settings.platform_second_factor_max)
    except HTTPException as exc:
        if exc.status_code == 429:
            _write_platform_audit("platform_login_limiter_tripped", request, admin_id=admin_id)
        raise

    def second_factor_failed() -> NoReturn:
        hit_limit(ip_key, settings.platform_login_window_seconds)
        hit_limit(second_factor_key, settings.platform_second_factor_window_seconds)
        _write_platform_audit("platform_second_factor_failed", request, admin_id=admin_id)
        raise HTTPException(401, "INVALID_CREDENTIALS")

    totp_step: int | None = None
    secret: bytes | None = None
    if x.totp_code.isdigit() and len(x.totp_code) == 6:
        with Session(engine) as db:
            admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.id == admin_id))
            if admin is None or not admin.is_active:
                second_factor_failed()
            if not admin.totp_secret_ciphertext:
                second_factor_failed()
            try:
                encoded_secret = _platform_totp_fernet().decrypt(admin.totp_secret_ciphertext.encode())
                secret = base64.b32decode(encoded_secret + b"=" * (-len(encoded_secret) % 8))
            except (InvalidToken, binascii.Error):
                raise HTTPException(503, "PLATFORM_AUTH_UNAVAILABLE") from None
            totp_step = _matching_totp_step(secret, x.totp_code)
            if totp_step is None or (admin.last_used_totp_step is not None and totp_step <= admin.last_used_totp_step):
                second_factor_failed()
            admin.last_used_totp_step = totp_step
            write_audit(
                db,
                "platform_login_succeeded",
                request=request,
                actor_user_id=admin.id,
                actor_type="platform_admin",
                target_type="platform_admin",
                target_id=admin.id,
            )
            token = _platform_access_token(admin)
            db.commit()
    else:
        with Session(engine) as db:
            admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.id == admin_id).with_for_update())
            recovery = db.scalar(
                select(PlatformAdminRecoveryCode)
                .where(
                    PlatformAdminRecoveryCode.platform_admin_id == admin_id,
                    PlatformAdminRecoveryCode.code_hash == _recovery_code_hash(x.totp_code),
                    PlatformAdminRecoveryCode.used_at.is_(None),
                )
                .with_for_update()
            )
            if admin is None or not admin.is_active or recovery is None:
                second_factor_failed()
            recovery.used_at = datetime.now(UTC)
            write_audit(
                db,
                "platform_recovery_code_used",
                request=request,
                actor_user_id=admin.id,
                actor_type="platform_admin",
                target_type="platform_admin",
                target_id=admin.id,
            )
            token = _platform_access_token(admin)
            db.commit()
    if rds:
        try:
            rds.delete(second_factor_key)
        except (RedisError, OSError):
            logger.warning("Redis second-factor limiter cleanup failed")
    hit_limit(ip_key, settings.platform_login_window_seconds)
    return {"access_token": token, "token_type": "bearer", "scope": "platform_admin"}


def _platform_secret_response(admin: PlatformAdmin, encoded_secret: str, recovery_codes: list[str]) -> dict:
    issuer = settings.platform_admin_jwt_issuer
    uri = f"otpauth://totp/{issuer}:{admin.email}?secret={encoded_secret}&issuer={issuer}"
    return {
        "admin_id": admin.id,
        "totp_seed": encoded_secret,
        "otpauth_uri": uri,
        "recovery_codes": recovery_codes,
    }


@app.post("/platform/admin/logout")
def platform_admin_logout(request: Request):
    claims = _platform_auth(request)
    with Session(engine) as db:
        admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.id == claims["sub"]).with_for_update())
        if admin is None:
            raise HTTPException(401, "UNAUTHENTICATED")
        admin.token_version += 1
        write_audit(
            db,
            "platform_logout",
            request=request,
            actor_user_id=admin.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
    return {"data": {"logged_out": True}}


@app.post("/platform/admin/totp/enroll")
def platform_totp_enroll(x: PlatformAdminTOTPIn, request: Request):
    claims = _platform_auth(request)
    with Session(engine) as db:
        admin = _platform_step_up(db, str(claims["sub"]), x.current_password, x.current_totp_code)
        if admin.totp_secret_ciphertext:
            raise HTTPException(409, "PLATFORM_TOTP_ALREADY_ENROLLED")
        _secret, encoded = _new_platform_totp()
        admin.totp_secret_ciphertext = _encrypt_platform_totp(encoded)
        recovery_codes = _replace_platform_recovery_codes(db, admin)
        write_audit(
            db,
            "platform_totp_enrolled",
            request=request,
            actor_user_id=admin.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
        response = _platform_secret_response(admin, encoded, recovery_codes)
    return {"data": response}


@app.post("/platform/admin/totp/rotate")
def platform_totp_rotate(x: PlatformAdminTOTPIn, request: Request):
    claims = _platform_auth(request)
    with Session(engine) as db:
        admin = _platform_step_up(db, str(claims["sub"]), x.current_password, x.current_totp_code)
        _secret, encoded = _new_platform_totp()
        admin.totp_secret_ciphertext = _encrypt_platform_totp(encoded)
        recovery_codes = _replace_platform_recovery_codes(db, admin)
        admin.token_version += 1
        write_audit(
            db,
            "platform_totp_rotated",
            request=request,
            actor_user_id=admin.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
        response = _platform_secret_response(admin, encoded, recovery_codes)
    return {"data": response}


@app.post("/platform/admin/totp/revoke")
def platform_totp_revoke(x: PlatformAdminTOTPIn, request: Request):
    claims = _platform_auth(request)
    with Session(engine) as db:
        admin = _platform_step_up(db, str(claims["sub"]), x.current_password, x.current_totp_code)
        admin.totp_secret_ciphertext = None
        db.query(PlatformAdminRecoveryCode).filter(
            PlatformAdminRecoveryCode.platform_admin_id == admin.id,
            PlatformAdminRecoveryCode.used_at.is_(None),
        ).update({"used_at": datetime.now(UTC)}, synchronize_session=False)
        admin.token_version += 1
        write_audit(
            db,
            "platform_totp_revoked",
            request=request,
            actor_user_id=admin.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
    return {"data": {"revoked": True}}


@app.post("/platform/admin/recovery-codes/replace")
def platform_recovery_codes_replace(x: PlatformAdminTOTPIn, request: Request):
    claims = _platform_auth(request)
    with Session(engine) as db:
        admin = _platform_step_up(db, str(claims["sub"]), x.current_password, x.current_totp_code)
        recovery_codes = _replace_platform_recovery_codes(db, admin)
        write_audit(
            db,
            "platform_recovery_codes_replaced",
            request=request,
            actor_user_id=admin.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
    return {"data": {"recovery_codes": recovery_codes}}


@app.post("/platform/admin/password")
def platform_admin_change_password(x: PlatformAdminPasswordIn, request: Request):
    claims = _platform_auth(request)
    if hmac.compare_digest(x.current_password, x.new_password):
        raise HTTPException(422, "NEW_PASSWORD_MUST_DIFFER")
    with Session(engine) as db:
        admin = _platform_step_up(db, str(claims["sub"]), x.current_password, x.current_totp_code)
        if password_is_weak(x.new_password, admin.email):
            raise HTTPException(422, "PASSWORD_TOO_WEAK")
        try:
            admin.password_hash = _argon2_hash(x.new_password)
        except PasswordHashBusy:
            _auth_busy()
        admin.token_version += 1
        write_audit(
            db,
            "platform_password_changed",
            request=request,
            actor_user_id=admin.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
    return {"data": {"changed": True}}


@app.post("/platform/admins/{admin_id}/status")
def platform_admin_status(admin_id: str, x: PlatformAdminActivationIn, request: Request):
    claims = _platform_auth(request)
    with Session(engine) as db:
        # Lock the complete small admin set before counting active rows; two concurrent
        # disable operations therefore cannot both observe the same last-active count.
        admins = list(db.scalars(select(PlatformAdmin).with_for_update()).all())
        actor = next((candidate for candidate in admins if candidate.id == str(claims["sub"])), None)
        if actor is None:
            raise HTTPException(401, "UNAUTHENTICATED")
        _verify_platform_step_up(db, actor, x.current_password, x.current_totp_code)
        target = next((candidate for candidate in admins if candidate.id == admin_id), None)
        if target is None:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        if target.is_active and not x.is_active:
            active_count = sum(candidate.is_active for candidate in admins)
            if active_count == 1:
                raise HTTPException(409, "CANNOT_DISABLE_LAST_ACTIVE_PLATFORM_ADMIN")
        target.is_active = x.is_active
        target.token_version += 1
        write_audit(
            db,
            "platform_admin_status_changed",
            request=request,
            actor_user_id=actor.id,
            actor_type="platform_admin",
            target_type="platform_admin",
            target_id=target.id,
            details={"is_active": x.is_active},
        )
        db.commit()
    return {"data": {"id": admin_id, "is_active": x.is_active}}


@app.post("/platform/tenants/invitations", status_code=201)
def create_platform_tenant_invitation(x: PlatformTenantInvitationIn, request: Request):
    email = str(x.email).strip().lower()
    actor_id = getattr(request.state, "platform_claims", {}).get("sub")
    _enforce_invitation_quota("platform", email, actor_id=actor_id, request=request)
    now = datetime.now(UTC)
    with Session(engine) as db:
        if db.scalar(select(Tenant).where(Tenant.code == x.tenant_code)) is not None:
            raise HTTPException(409, "TENANT_CODE_UNAVAILABLE")
        if db.scalar(
            select(PlatformTenantInvitation).where(
                PlatformTenantInvitation.tenant_code == x.tenant_code,
                PlatformTenantInvitation.used_at.is_(None),
                PlatformTenantInvitation.expires_at > now,
            )
        ):
            raise HTTPException(409, "TENANT_CODE_UNAVAILABLE")
        invitation = PlatformTenantInvitation(
            id=str(uuid.uuid4()),
            email=email,
            tenant_code=x.tenant_code,
            tenant_name=x.tenant_name,
            token_hash=hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
            expires_at=now + timedelta(hours=72),
        )
        db.add(invitation)
        write_audit(
            db,
            "platform_tenant_invitation_created",
            request=request,
            actor_user_id=getattr(request.state, "platform_claims", {}).get("sub"),
            actor_type="platform_admin",
            target_type="platform_tenant_invitation",
            target_id=invitation.id,
        )
        _queue_email(
            db,
            "platform",
            invitation.id,
            {"template": "platform_tenant_invitation"},
        )
        db.commit()
        invitation_id = invitation.id
    generated_token = _dispatch_email_outbox()
    result = {"id": invitation_id, "email": email, "tenant_code": x.tenant_code, "tenant_name": x.tenant_name}
    if settings.return_invitation_token and generated_token is not None:
        result["token"] = generated_token
    return {"data": result}


@app.get("/platform/tenants/invitations")
def list_platform_tenant_invitations():
    with Session(engine) as db:
        invitations = db.scalars(
            select(PlatformTenantInvitation).order_by(PlatformTenantInvitation.created_at.desc())
        ).all()
    return {
        "data": [
            {
                "id": invitation.id,
                "email": invitation.email,
                "tenant_code": invitation.tenant_code,
                "tenant_name": invitation.tenant_name,
                "expires_at": invitation.expires_at,
                "used": invitation.used_at is not None,
            }
            for invitation in invitations
        ]
    }


@app.post("/platform/tenants/invitations/{invitation_id}/resend")
def resend_platform_tenant_invitation(invitation_id: str, request: Request):
    now = datetime.now(UTC)
    with Session(engine) as db:
        invitation = db.scalar(
            select(PlatformTenantInvitation).where(PlatformTenantInvitation.id == invitation_id).with_for_update()
        )
        if invitation is None or invitation.used_at is not None:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        actor_id = getattr(request.state, "platform_claims", {}).get("sub")
        _enforce_invitation_quota("platform", invitation.email, actor_id=actor_id, request=request)
        invitation.token_hash = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
        invitation.expires_at = now + timedelta(hours=72)
        invitation_tenant_code = invitation.tenant_code
        invitation_tenant_name = invitation.tenant_name
        db.query(Outbox).filter(Outbox.event_type == "email.send", Outbox.aggregate_id == invitation.id).delete(
            synchronize_session=False
        )
        write_audit(
            db,
            "platform_tenant_invitation_resent",
            request=request,
            actor_user_id=getattr(request.state, "platform_claims", {}).get("sub"),
            actor_type="platform_admin",
            target_type="platform_tenant_invitation",
            target_id=invitation.id,
        )
        _queue_email(
            db,
            "platform",
            invitation.id,
            {"template": "platform_tenant_invitation"},
        )
        db.commit()
    generated_token = _dispatch_email_outbox()
    result = {"id": invitation_id, "tenant_code": invitation_tenant_code, "tenant_name": invitation_tenant_name}
    if settings.return_invitation_token and generated_token is not None:
        result["token"] = generated_token
    return {"data": result}


@app.post("/platform/tenants/invitations/{invitation_id}/cancel")
def cancel_platform_tenant_invitation(invitation_id: str, request: Request):
    now = datetime.now(UTC)
    with Session(engine) as db:
        invitation = db.scalar(
            select(PlatformTenantInvitation).where(PlatformTenantInvitation.id == invitation_id).with_for_update()
        )
        if invitation is None or invitation.used_at is not None:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        invitation.used_at = now
        write_audit(
            db,
            "platform_tenant_invitation_cancelled",
            request=request,
            actor_user_id=getattr(request.state, "platform_claims", {}).get("sub"),
            actor_type="platform_admin",
            target_type="platform_tenant_invitation",
            target_id=invitation.id,
        )
        db.commit()
    return {"data": {"cancelled": True}}


@app.post("/platform/tenants/accept-invitation", status_code=201)
def accept_platform_tenant_invitation(x: AcceptPlatformTenantInvitationIn):
    token_hash = hashlib.sha256(x.token.encode()).hexdigest()
    now = datetime.now(UTC)
    with Session(engine) as db:
        invitation = db.scalar(
            select(PlatformTenantInvitation).where(PlatformTenantInvitation.token_hash == token_hash).with_for_update()
        )
        if invitation is None or invitation.used_at is not None or invitation.expires_at.replace(tzinfo=UTC) <= now:
            raise HTTPException(400, "TENANT_INVITATION_INVALID_OR_EXPIRED")
        if db.scalar(select(Tenant).where(Tenant.code == invitation.tenant_code)) is not None:
            raise HTTPException(409, "TENANT_CODE_UNAVAILABLE")
        if db.scalar(select(User).where(User.email == invitation.email)) is not None:
            raise HTTPException(409, "REGISTRATION_FAILED")
        if password_is_weak(x.password, invitation.email):
            raise HTTPException(422, "PASSWORD_TOO_WEAK")
        try:
            password_hash = _argon2_hash(x.password)
        except PasswordHashBusy:
            _auth_busy()
        tenant = Tenant(id=str(uuid.uuid4()), code=invitation.tenant_code, name=invitation.tenant_name)
        db.add(tenant)
        db.flush()
        user = User(
            id=str(uuid.uuid4()),
            tenant_id=tenant.id,
            email=invitation.email,
            display_name=x.display_name,
            password_hash=password_hash,
            roles=["admin"],
            email_verified_at=now,
        )
        db.add(user)
        invitation.used_at = now
        db.commit()
        result = {"id": user.id, "tenant_id": tenant.id, "email": user.email, "roles": user.roles}
    return {"data": result}


@app.post("/auth/refresh")
def refresh(request: Request, x: RefreshIn):
    ip = rate_limit_ip(get_client_ip(request))
    refresh_key = limiter_key("refresh", ip)
    check_limit(refresh_key, settings.refresh_max_per_ip)
    hit_limit(refresh_key, settings.refresh_window_seconds)
    token_hash = hashlib.sha256(x.refresh_token.encode()).hexdigest()
    now = datetime.now(UTC)
    with Session(engine) as db:
        row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update())
        if not row or row.expires_at.replace(tzinfo=UTC) <= now:
            raise HTTPException(401, "UNAUTHENTICATED") from None
        if row.revoked_at:
            db.query(RefreshToken).filter(
                RefreshToken.family_id == row.family_id, RefreshToken.revoked_at.is_(None)
            ).update({"revoked_at": now})
            emit(
                db,
                row.tenant_id,
                "security.refresh_token_reuse_detected",
                row.user_id,
                {"familyId": row.family_id},
            )
            write_audit(
                db,
                "refresh_token_reuse",
                request=request,
                tenant_id=row.tenant_id,
                target_type="user",
                target_id=row.user_id,
                details={"familyId": row.family_id},
            )
            db.commit()
            raise HTTPException(401, "REFRESH_TOKEN_REUSE_DETECTED")
        # User.id is globally unique; row.tenant_id is retained as defense-in-depth.
        user = db.scalar(select(User).where(User.id == row.user_id, User.tenant_id == row.tenant_id))
        if not user:
            raise HTTPException(401, "UNAUTHENTICATED") from None
        row.revoked_at = now
        raw = secrets.token_urlsafe(48)
        db.add(
            RefreshToken(
                id=str(uuid.uuid4()),
                user_id=user.id,
                tenant_id=user.tenant_id,
                token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                family_id=row.family_id,
                expires_at=now + timedelta(days=REFRESH_TOKEN_DAYS),
            )
        )
        access = _access_token(user, now)
        db.commit()
        return {"access_token": access, "refresh_token": raw, "token_type": "bearer", "roles": user.roles}


@app.post("/auth/logout")
def logout(x: RefreshIn, request: Request):
    claims = auth(request)
    exp = int(claims["exp"]) - int(datetime.now(UTC).timestamp())
    if rds and exp > 0:
        try:
            rds.setex(f"jwt-deny:{claims['jti']}", exp, "1")
        except (RedisError, OSError):
            if ENVIRONMENT == "production":
                raise HTTPException(503, "AUTH_TEMPORARILY_UNAVAILABLE") from None
            logger.warning("Redis logout deny-list write failed")
    token_hash = hashlib.sha256(x.refresh_token.encode()).hexdigest()
    with Session(engine) as db:
        row = db.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash, RefreshToken.user_id == claims["sub"])
        )
        if row:
            db.query(RefreshToken).filter(
                RefreshToken.family_id == row.family_id,
                RefreshToken.user_id == claims["sub"],
                RefreshToken.revoked_at.is_(None),
            ).update({"revoked_at": datetime.now(UTC)}, synchronize_session=False)
            db.commit()
    return {"data": {"logged_out": True}}


@app.post("/auth/change-password")
def change_password(x: ChangePasswordIn, request: Request):
    claims = auth(request)
    password_key = limiter_key("change-password", rate_limit_ip(get_client_ip(request)))
    user_password_key = limiter_key("change-password-user", str(claims["sub"]))
    check_limit(password_key, LOGIN_MAX_PER_ACCOUNT_IP)
    check_limit(user_password_key, LOGIN_MAX_PER_ACCOUNT_IP)
    hit_limit(password_key, LOGIN_WINDOW_SECONDS)
    hit_limit(user_password_key, LOGIN_WINDOW_SECONDS)
    with Session(engine) as db:
        # Equivalent predicate: sub and tenant_id are jointly covered by the verified JWT claims.
        user = db.scalar(select(User).where(User.id == claims["sub"], User.tenant_id == claims["tenant_id"]))
        if user is None or not user.is_active:
            raise HTTPException(401, "UNAUTHENTICATED") from None
        valid, _ = _verify_password(x.current_password, user.password_hash)
        if not valid:
            raise HTTPException(401, "INVALID_CREDENTIALS") from None
        if hmac.compare_digest(x.current_password, x.new_password):
            raise HTTPException(422, "NEW_PASSWORD_MUST_DIFFER") from None
        if password_is_weak(x.new_password, user.email):
            raise HTTPException(422, "PASSWORD_TOO_WEAK") from None
        try:
            user.password_hash = _argon2_hash(x.new_password)
        except PasswordHashBusy:
            _auth_busy()
        _bump_token_version(db, user, "password_changed", request)
    return {"data": {"changed": True}}


@app.post("/auth/logout-all")
def logout_all(request: Request):
    claims = auth(request)
    with Session(engine) as db:
        # Equivalent predicate: sub and tenant_id are jointly covered by the verified JWT claims.
        user = db.scalar(select(User).where(User.id == claims["sub"], User.tenant_id == claims["tenant_id"]))
        if user is None:
            raise HTTPException(401, "UNAUTHENTICATED") from None
        _bump_token_version(db, user, "logout_all", request)
    return {"data": {"logged_out": True}}


def _user_response(user: User) -> dict:
    return {
        "id": user.id,
        "tenant_id": user.tenant_id,
        "email": user.email,
        "display_name": user.display_name,
        "roles": user.roles,
        "is_active": user.is_active,
    }


@app.get("/users")
def list_users(c=Depends(auth)):
    with Session(engine) as db:
        users = db.scalars(select(User).where(User.tenant_id == c["tenant_id"]).order_by(User.email)).all()
        return {"data": [_user_response(user) for user in users]}


@app.patch("/users/{user_id}")
def patch_user(user_id: str, x: UserPatch, request: Request, c=Depends(auth)):
    if x.role is None and x.is_active is None:
        raise HTTPException(422, "NO_CHANGES")
    if user_id == c["sub"] and x.role is not None:
        raise HTTPException(409, "CANNOT_CHANGE_OWN_ROLE")
    if user_id == c["sub"] and x.is_active is False:
        raise HTTPException(409, "CANNOT_DISABLE_SELF")
    with Session(engine) as db:
        # Serialize all role/activation changes within a tenant before counting admins.
        tenant = db.scalar(select(Tenant).where(Tenant.id == c["tenant_id"]).with_for_update())
        if tenant is None:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        user = db.scalar(select(User).where(User.id == user_id, User.tenant_id == c["tenant_id"]))
        if user is None:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        old_roles: list[str] = list(user.roles)
        new_roles: list[str] = [str(x.role)] if x.role is not None else old_roles
        new_active = x.is_active if x.is_active is not None else user.is_active
        removing_admin = "admin" in old_roles and ("admin" not in new_roles or not new_active)
        if removing_admin:
            tenant_users = db.scalars(select(User).where(User.tenant_id == c["tenant_id"])).all()
            active_admins = sum(1 for candidate in tenant_users if candidate.is_active and "admin" in candidate.roles)
            if active_admins <= 1:
                raise HTTPException(409, "CANNOT_REMOVE_LAST_ADMIN")
        changed = old_roles != new_roles or user.is_active != new_active
        user.roles = new_roles
        user.is_active = new_active
        if changed:
            reason = "account_disabled" if user.is_active is False else "role_changed"
            _bump_token_version(db, user, reason, request)
        else:
            db.commit()
        return {"data": _user_response(user)}


@app.post("/auth/invitations", status_code=201)
def create_invitation(x: InvitationIn, request: Request, c=Depends(auth)):
    invitation_email = str(x.email).strip().lower()
    _enforce_invitation_quota(c["tenant_id"], invitation_email, actor_id=c["sub"], request=request)
    with Session(engine) as db:
        invitation = Invitation(
            id=str(uuid.uuid4()),
            tenant_id=c["tenant_id"],
            email=invitation_email,
            role=x.role,
            token_hash=hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
            expires_at=datetime.now(UTC) + timedelta(hours=72),
        )
        db.add(invitation)
        write_audit(
            db,
            "invitation_created",
            request=request,
            actor_user_id=c["sub"],
            tenant_id=c["tenant_id"],
            target_type="invitation",
            target_id=invitation.id,
            details={"role": invitation.role},
        )
        _queue_email(db, c["tenant_id"], invitation.id, {"template": "user_invitation"})
        db.commit()
        result = {
            "id": invitation.id,
            "email": invitation.email,
            "role": invitation.role,
            "expiresAt": invitation.expires_at.isoformat(),
        }
    generated_token = _dispatch_email_outbox()
    if settings.return_invitation_token and generated_token is not None:
        result["token"] = generated_token
    return Response(
        content=json.dumps({"data": result}),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
        status_code=201,
    )


@app.post("/auth/invitations/{invitation_id}/cancel")
def cancel_invitation(invitation_id: str, request: Request, c=Depends(auth)):
    with Session(engine) as db:
        invitation = db.scalar(
            select(Invitation)
            .where(Invitation.id == invitation_id, Invitation.tenant_id == c["tenant_id"])
            .with_for_update()
        )
        if invitation is None:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        if invitation.used_at is not None:
            raise HTTPException(409, "INVITATION_ALREADY_USED")
        invitation.used_at = datetime.now(UTC)
        write_audit(
            db,
            "invitation_cancelled",
            request=request,
            actor_user_id=c["sub"],
            tenant_id=c["tenant_id"],
            target_type="invitation",
            target_id=invitation.id,
            details={"reason": "cancelled"},
        )
        db.commit()
    return {"data": {"cancelled": True}}


@app.post("/auth/accept-invitation", status_code=201)
def accept_invitation(x: AcceptInvitation):
    token_hash = hashlib.sha256(x.token.encode()).hexdigest()
    with Session(engine) as db:
        invite = db.scalar(select(Invitation).where(Invitation.token_hash == token_hash).with_for_update())
        if not invite or invite.used_at or invite.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
            raise HTTPException(400, "INVITATION_INVALID_OR_EXPIRED")
        if db.scalar(select(User).where(User.email == invite.email)):
            raise HTTPException(409, "REGISTRATION_FAILED")
        if password_is_weak(x.password, invite.email):
            raise HTTPException(422, "PASSWORD_TOO_WEAK")
        try:
            password_hash = _argon2_hash(x.password)
        except PasswordHashBusy:
            _auth_busy()
        user = User(
            id=str(uuid.uuid4()),
            tenant_id=invite.tenant_id,
            email=invite.email,
            display_name=x.display_name,
            password_hash=password_hash,
            roles=[invite.role],
            email_verified_at=datetime.now(UTC),
        )
        db.add(user)
        invite.used_at = datetime.now(UTC)
        db.commit()
        return {"data": {"id": user.id, "tenant_id": user.tenant_id, "email": user.email, "roles": user.roles}}


@app.post("/suppliers", status_code=201)
def create_supplier(x: SupplierIn, c=Depends(auth)):
    with Session(engine) as db:
        s = Supplier(id=str(uuid.uuid4()), tenant_id=c["tenant_id"], **x.model_dump())
        db.add(s)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "SUPPLIER_CODE_ALREADY_EXISTS") from None
        return {"data": {"id": s.id, **x.model_dump(), "status": s.status}}


@app.get("/suppliers")
def suppliers(c=Depends(auth)):
    with Session(engine) as db:
        return {
            "data": [
                {"id": s.id, "supplierCode": s.supplier_code, "legalName": s.legal_name, "status": s.status}
                for s in db.scalars(select(Supplier).where(Supplier.tenant_id == c["tenant_id"])).all()
            ]
        }


@app.post("/products", status_code=201)
def create_product(x: ProductIn, c=Depends(auth)):
    with Session(engine) as db:
        p = Product(id=str(uuid.uuid4()), tenant_id=c["tenant_id"], **x.model_dump())
        db.add(p)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "SKU_ALREADY_EXISTS") from None
        return {"data": {"id": p.id, **x.model_dump(mode="json")}}


@app.get("/products")
def products(c=Depends(auth)):
    with Session(engine) as db:
        return {
            "data": [
                {
                    "id": p.id,
                    "sku": p.sku,
                    "name": p.name,
                    "unitOfMeasure": p.unit_of_measure,
                    "reorderPoint": str(p.reorder_point),
                }
                for p in db.scalars(
                    select(Product).where(Product.tenant_id == c["tenant_id"]).order_by(Product.name)
                ).all()
            ]
        }


@app.post("/warehouses", status_code=201)
def create_warehouse(x: WarehouseIn, c=Depends(auth)):
    with Session(engine) as db:
        w = Warehouse(id=str(uuid.uuid4()), tenant_id=c["tenant_id"], **x.model_dump())
        db.add(w)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "WAREHOUSE_CODE_ALREADY_EXISTS") from None
        return {"data": {"id": w.id, **x.model_dump()}}


@app.get("/warehouses")
def warehouses(c=Depends(auth)):
    with Session(engine) as db:
        return {
            "data": [
                {"id": w.id, "code": w.code, "name": w.name}
                for w in db.scalars(
                    select(Warehouse).where(Warehouse.tenant_id == c["tenant_id"]).order_by(Warehouse.code)
                ).all()
            ]
        }


@app.get("/inventory")
def inventory(warehouse_id: str | None = None, product_id: str | None = None, low_stock: bool = False, c=Depends(auth)):
    with Session(engine) as db:
        q = select(Inventory).where(Inventory.tenant_id == c["tenant_id"])
        if warehouse_id:
            q = q.where(Inventory.warehouse_id == warehouse_id)
        if product_id:
            q = q.where(Inventory.product_id == product_id)
        rows = []
        for i in db.scalars(q):
            # Defense-in-depth for a corrupt cross-tenant inventory/product link.
            p = db.scalar(select(Product).where(Product.id == i.product_id, Product.tenant_id == c["tenant_id"]))
            available = i.on_hand - i.reserved
            if low_stock and p and available > p.reorder_point:
                continue
            rows.append(
                {
                    "warehouseId": i.warehouse_id,
                    "productId": i.product_id,
                    "onHand": str(i.on_hand),
                    "reserved": str(i.reserved),
                    "available": str(available),
                    "onOrder": str(i.on_order),
                    "reorderPoint": str(p.reorder_point if p else 0),
                }
            )
        return {"data": rows}


@app.post("/inventory/adjust", status_code=201)
def adjust(x: AdjustIn, key: str | None = Header(None, alias="Idempotency-Key"), c=Depends(auth)):
    if x.movement_type != "adjustment" and x.quantity <= 0:
        raise HTTPException(422, "QUANTITY_MUST_BE_POSITIVE")
    if x.movement_type == "adjustment" and x.quantity == 0:
        raise HTTPException(422, "ADJUSTMENT_CANNOT_BE_ZERO")
    body = x.model_dump(mode="json")
    with Session(engine) as db:
        row, old = claim_idem(db, key, c["tenant_id"], "inventory/adjust", body)
        if old:
            return old
        p = db.scalar(select(Product).where(Product.id == x.product_id, Product.tenant_id == c["tenant_id"]))
        w = db.scalar(select(Warehouse).where(Warehouse.id == x.warehouse_id, Warehouse.tenant_id == c["tenant_id"]))
        if not p or not w:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        i = db.scalar(
            select(Inventory)
            .where(
                Inventory.warehouse_id == x.warehouse_id,
                Inventory.product_id == x.product_id,
                # Required defense-in-depth if a corrupt row has another tenant owner.
                Inventory.tenant_id == c["tenant_id"],
            )
            .with_for_update()
        )
        if not i:
            i = Inventory(
                warehouse_id=x.warehouse_id,
                product_id=x.product_id,
                tenant_id=c["tenant_id"],
                on_hand=0,
                reserved=0,
                on_order=0,
            )
            db.add(i)
            db.flush()
        if x.movement_type == "receipt":
            i.on_hand += x.quantity
        elif x.movement_type == "adjustment":
            if i.on_hand + x.quantity < i.reserved:
                raise HTTPException(409, "BELOW_RESERVED_STOCK")
            i.on_hand += x.quantity
        elif i.on_hand - i.reserved < x.quantity:
            raise HTTPException(409, "INSUFFICIENT_AVAILABLE_STOCK")
        else:
            i.on_hand -= x.quantity
        emit(db, c["tenant_id"], "supply.inventory.adjusted.v1", x.product_id, body)
        out = {
            "data": {
                "warehouseId": x.warehouse_id,
                "productId": x.product_id,
                "onHand": str(i.on_hand),
                "reserved": str(i.reserved),
                "available": str(i.on_hand - i.reserved),
            }
        }
        finish_idem(row, out)
        db.commit()
        return out


@app.post("/purchase-orders", status_code=201)
def create_po(x: POIn, key: str | None = Header(None, alias="Idempotency-Key"), c=Depends(auth)):
    body = x.model_dump(mode="json")
    with Session(engine) as db:
        row, old = claim_idem(db, key, c["tenant_id"], "purchase-orders", body)
        if old:
            return old
        s = db.scalar(select(Supplier).where(Supplier.id == x.supplier_id, Supplier.tenant_id == c["tenant_id"]))
        w = db.scalar(select(Warehouse).where(Warehouse.id == x.warehouse_id, Warehouse.tenant_id == c["tenant_id"]))
        ids = {line_input.product_id for line_input in x.lines}
        products_found = {
            p.id for p in db.scalars(select(Product).where(Product.tenant_id == c["tenant_id"], Product.id.in_(ids)))
        }
        if not s or not w:
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        if len(products_found) != len(ids):
            raise HTTPException(404, "RESOURCE_NOT_FOUND")
        po = PurchaseOrder(
            id=str(uuid.uuid4()),
            tenant_id=c["tenant_id"],
            po_number=f"PO-{datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}",
            supplier_id=x.supplier_id,
            warehouse_id=x.warehouse_id,
            currency=x.currency.upper(),
            created_by=c["sub"],
        )
        db.add(po)
        db.flush()
        subtotal = Decimal(0)
        lines = []
        for n, line_input in enumerate(x.lines, 1):
            subtotal += line_input.ordered_qty * line_input.unit_price
            line = POLine(id=str(uuid.uuid4()), purchase_order_id=po.id, line_no=n, **line_input.model_dump())
            db.add(line)
            lines.append(
                {
                    "id": line.id,
                    "lineNo": n,
                    "productId": line.product_id,
                    "orderedQty": str(line.ordered_qty),
                    "unitPrice": str(line.unit_price),
                }
            )
        po.subtotal = subtotal
        po.tax_total = sum(
            (line_input.ordered_qty * line_input.unit_price * line_input.tax_rate for line_input in x.lines),
            Decimal(0),
        )
        po.total = po.subtotal + po.tax_total
        emit(
            db,
            c["tenant_id"],
            "supply.purchase-order.created.v1",
            po.id,
            {"poId": po.id, "poNumber": po.po_number, "status": po.status, "total": money(po.total), "lines": lines},
        )
        out = {
            "data": {
                "id": po.id,
                "poNumber": po.po_number,
                "status": po.status,
                "supplierId": po.supplier_id,
                "warehouseId": po.warehouse_id,
                "subtotal": money(po.subtotal),
                "taxTotal": money(po.tax_total),
                "total": money(po.total),
                "lines": lines,
            }
        }
        finish_idem(row, out)
        db.commit()
        return out


@app.get("/purchase-orders")
def list_po(c=Depends(auth)):
    with Session(engine) as db:
        return {
            "data": [
                {
                    "id": p.id,
                    "poNumber": p.po_number,
                    "status": p.status,
                    "total": money(p.total),
                    "supplierId": p.supplier_id,
                    "warehouseId": p.warehouse_id,
                }
                for p in db.scalars(
                    select(PurchaseOrder)
                    .where(PurchaseOrder.tenant_id == c["tenant_id"])
                    .order_by(PurchaseOrder.created_at.desc())
                ).all()
            ]
        }


def transition_po(po_id, target, roles, c, key=None):
    with Session(engine) as db:
        po = db.scalar(
            select(PurchaseOrder)
            .where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == c["tenant_id"])
            .with_for_update()
        )
        if not po:
            raise HTTPException(404, "PURCHASE_ORDER_NOT_FOUND")
        route = f"purchase-orders/{po_id}/{target}"
        body = {"id": po_id, "target": target}
        row, old = claim_idem(db, key, c["tenant_id"], route, body) if key else (None, None)
        if old:
            return old
        allowed = {
            "submit": {"draft": "pending_approval"},
            "approve": {"pending_approval": "approved"},
            "receive": {"approved": "received"},
        }
        if po.status not in allowed[target]:
            raise HTTPException(409, "INVALID_PURCHASE_ORDER_TRANSITION")
        po.status = allowed[target][po.status]
        if target == "approve":
            for line in db.scalars(select(POLine).where(POLine.purchase_order_id == po.id)):
                inv = db.scalar(
                    select(Inventory)
                    .where(
                        Inventory.warehouse_id == po.warehouse_id,
                        Inventory.product_id == line.product_id,
                        # Required defense-in-depth for corrupted cross-tenant rows.
                        Inventory.tenant_id == c["tenant_id"],
                    )
                    .with_for_update()
                )
                if not inv:
                    inv = Inventory(
                        warehouse_id=po.warehouse_id,
                        product_id=line.product_id,
                        tenant_id=c["tenant_id"],
                        on_hand=0,
                        reserved=0,
                        on_order=0,
                    )
                    db.add(inv)
                    db.flush()
                inv.on_order += line.ordered_qty
        elif target == "receive":
            for line in db.scalars(select(POLine).where(POLine.purchase_order_id == po.id)):
                inv = db.scalar(
                    select(Inventory)
                    .where(
                        Inventory.warehouse_id == po.warehouse_id,
                        Inventory.product_id == line.product_id,
                        # Required defense-in-depth for corrupted cross-tenant rows.
                        Inventory.tenant_id == c["tenant_id"],
                    )
                    .with_for_update()
                )
                if not inv or inv.on_order < line.ordered_qty:
                    raise HTTPException(409, "INVALID_ON_ORDER_BALANCE")
                inv.on_order -= line.ordered_qty
                inv.on_hand += line.ordered_qty
        emit(db, c["tenant_id"], f"supply.purchase-order.{target}.v1", po.id, {"poId": po.id, "status": po.status})
        out = {"data": {"id": po.id, "poNumber": po.po_number, "status": po.status}}
        if row:
            finish_idem(row, out)
        db.commit()
        return out


@app.post("/purchase-orders/{po_id}/submit")
def submit_po(po_id: str, c=Depends(auth)):
    return transition_po(po_id, "submit", ("admin", "purchasing"), c)


@app.post("/purchase-orders/{po_id}/approve")
def approve_po(po_id: str, c=Depends(auth)):
    return transition_po(po_id, "approve", ("admin",), c)


@app.post("/purchase-orders/{po_id}/receive")
def receive_po(po_id: str, key: str | None = Header(None, alias="Idempotency-Key"), c=Depends(auth)):
    return transition_po(po_id, "receive", ("admin", "inventory"), c, key)


if SERVICE != "all":
    service_prefixes = {
        "auth": ("/auth",),
        "supplier": ("/suppliers", "/products", "/warehouses"),
        "inventory": ("/inventory",),
        "order": ("/purchase-orders",),
    }
    allowed = service_prefixes.get(SERVICE, ())
    app.router.routes = [
        route
        for route in app.router.routes
        if getattr(route, "path", "") == "/health"
        or any(getattr(route, "path", "").startswith(prefix) for prefix in allowed)
    ]

validate_route_policy_table(app.routes)
