"""Central environment validation for the foundation gate."""

import os
from functools import lru_cache
from typing import get_args, get_origin

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    service: str = "all"
    environment: str = "development"
    database_url: str = "sqlite:///./supply.db"
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=10, ge=0)
    database_pool_timeout_seconds: float = Field(default=5.0, gt=0)
    database_pool_pre_ping: bool = True
    jwt_secret: str = Field(default="", min_length=32)
    redis_url: str = "redis://localhost:6379/0"
    mongo_url: str = "mongodb://localhost:27017"
    allowed_origins: str = "http://localhost:5173"
    allowed_hosts: str = "localhost,127.0.0.1"
    docs_enabled: bool = True
    log_level: str = "INFO"
    trusted_proxy_cidrs: str = ""
    login_max_per_ip: int = Field(default=20, gt=0)
    login_max_per_account_ip: int = Field(default=5, gt=0)
    login_window_seconds: int = Field(default=900, gt=0)
    registration_max_per_ip: int = Field(default=5, gt=0)
    refresh_max_per_ip: int = Field(default=30, gt=0)
    refresh_window_seconds: int = Field(default=60, gt=0)
    access_token_minutes: int = Field(default=15, gt=0)
    refresh_token_days: int = Field(default=7, gt=0)
    argon2_memory_cost_kib: int = Field(default=19456, ge=19456)
    argon2_time_cost: int = Field(default=2, ge=2)
    argon2_parallelism: int = Field(default=1, ge=1)
    password_hash_concurrency: int = Field(default=4, ge=1)
    password_hash_acquire_timeout_seconds: float = Field(default=1.0, gt=0)
    allow_public_registration: bool | None = None
    return_invitation_token: bool | None = None
    audit_ip_hmac_key: str = "audit-ip-test-key-change-me"
    audit_subject_hmac_key: str = "audit-subject-test-key-change-me"
    audit_ip_key_id: str = "audit-ip-v1"
    preauth_audit_max_rows_per_minute: int = Field(default=100, gt=0)
    email_sender_backend: str = "log"
    email_from: str = "no-reply@example.invalid"
    email_base_url: str = "http://localhost:5173"
    email_verification_minutes: int = Field(default=30, gt=0)
    password_reset_minutes: int = Field(default=30, gt=0)
    password_reset_max_per_ip: int = Field(default=20, gt=0)
    password_reset_max_per_email: int = Field(default=5, gt=0)
    password_reset_window_seconds: int = Field(default=900, gt=0)
    email_outbox_max_attempts: int = Field(default=5, ge=1, le=20)
    email_outbox_base_backoff_seconds: int = Field(default=30, ge=1)
    email_outbox_max_backoff_seconds: int = Field(default=3600, ge=1)
    email_outbox_lease_seconds: int = Field(default=300, ge=1)
    email_outbox_poll_seconds: float = Field(default=5.0, gt=0)
    invitation_max_per_tenant: int = Field(default=100, gt=0)
    invitation_max_per_tenant_day: int = Field(default=500, gt=0)
    invitation_max_per_user: int = Field(default=50, gt=0)
    invitation_max_per_ip: int = Field(default=100, gt=0)
    invitation_max_per_recipient: int = Field(default=3, gt=0)
    invitation_window_seconds: int = Field(default=3600, gt=0)
    invitation_day_window_seconds: int = Field(default=86400, gt=0)
    smtp_host: str = "localhost"
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    smtp_implicit_tls: bool = False
    smtp_tls_verify: bool = True
    smtp_ca_file: str = ""
    require_verified_email: bool | None = None
    platform_admin_jwt_secret: str = Field(
        default="CHANGE_ME_TEST_PLATFORM_JWT_SECRET_12345678901234567890", min_length=32
    )
    platform_admin_jwt_issuer: str = "madar-platform-auth"
    platform_admin_jwt_audience: str = "madar-platform"
    platform_admin_totp_encryption_key: str = "OJyTyepe6-qt7lRKszMahXDgSwZ5co7iGtFBtmwV2CE="
    platform_admin_recovery_hmac_key: str = "CHANGE_ME_TEST_PLATFORM_RECOVERY_HMAC_12345678901234567890"
    platform_login_max_per_ip: int = Field(default=20, gt=0)
    platform_login_max_per_admin: int = Field(default=5, gt=0)
    platform_login_window_seconds: int = Field(default=900, gt=0)
    platform_second_factor_max: int = Field(default=5, gt=0)
    platform_second_factor_window_seconds: int = Field(default=900, gt=0)
    platform_admin_recovery_code_count: int = Field(default=10, ge=5, le=20)

    @field_validator("environment")
    @classmethod
    def known_environment(cls, value: str) -> str:
        if value not in {"development", "test", "staging", "production"}:
            raise ValueError("ENVIRONMENT must be development, test, staging, or production")
        return value

    @model_validator(mode="before")
    @classmethod
    def reject_removed_proxy_count(cls, values: object) -> object:
        if isinstance(values, dict) and any(str(key).lower() == "trusted_proxy_count" for key in values):
            raise ValueError("TRUSTED_PROXY_COUNT was removed; configure TRUSTED_PROXY_CIDRS")
        if "TRUSTED_PROXY_COUNT" in os.environ:
            raise ValueError("TRUSTED_PROXY_COUNT was removed; configure TRUSTED_PROXY_CIDRS")
        return values

    def model_post_init(self, __context: object, /) -> None:
        if self.allow_public_registration is None:
            self.allow_public_registration = self.environment != "production"
        if self.return_invitation_token is None:
            self.return_invitation_token = self.environment != "production"
        if self.require_verified_email is None:
            self.require_verified_email = self.environment == "production"

    def validate_production(self) -> None:
        origins = [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]
        if self.environment == "production" and (
            not origins or "*" in origins or any(origin.startswith("http://") for origin in origins)
        ):
            raise ValueError("Production ALLOWED_ORIGINS must contain explicit HTTPS origins")
        if self.environment == "production" and self.docs_enabled:
            raise ValueError("DOCS_ENABLED must be false in production")
        if self.environment == "production" and self.allow_public_registration:
            raise ValueError("ALLOW_PUBLIC_REGISTRATION must be false in production")
        if self.environment == "production" and self.return_invitation_token:
            raise ValueError("RETURN_INVITATION_TOKEN must be false in production")
        if self.environment == "production" and self.email_sender_backend != "smtp":
            raise ValueError("EMAIL_SENDER_BACKEND must be smtp in production")
        if self.email_sender_backend not in {"log", "smtp"}:
            raise ValueError("EMAIL_SENDER_BACKEND must be log or smtp")
        if self.email_sender_backend == "smtp" and self.email_from.endswith(".invalid"):
            raise ValueError("EMAIL_FROM must be configured for smtp delivery")
        if self.environment == "production" and self.platform_admin_jwt_secret.startswith("CHANGE_ME_"):
            raise ValueError("PLATFORM_ADMIN_JWT_SECRET must be replaced in production")
        if self.environment == "production" and self.platform_admin_totp_encryption_key == (
            "OJyTyepe6-qt7lRKszMahXDgSwZ5co7iGtFBtmwV2CE="
        ):
            raise ValueError("PLATFORM_ADMIN_TOTP_ENCRYPTION_KEY must be replaced in production")
        if self.environment not in {"development", "test"} and self.platform_admin_totp_encryption_key == (
            "OJyTyepe6-qt7lRKszMahXDgSwZ5co7iGtFBtmwV2CE="
        ):
            raise ValueError("PLATFORM_ADMIN_TOTP_ENCRYPTION_KEY must be replaced outside development/test")
        if (
            self.environment == "production"
            and self.smtp_username
            and not ((self.smtp_starttls or self.smtp_implicit_tls) and self.smtp_tls_verify)
        ):
            raise ValueError("SMTP credentials require verified TLS in production")
        self.validate_secret_settings()

    @classmethod
    def sensitive_string_fields(cls) -> set[str]:
        """Return name-marked string/SecretStr fields; numeric limits are never secrets."""
        sensitive_names: set[str] = set()
        for name, field in cls.model_fields.items():
            annotation = field.annotation
            annotation_args = get_args(annotation) if get_origin(annotation) else (annotation,)
            is_string = any(item in {str, SecretStr} for item in annotation_args)
            if is_string and any(marker in name.lower() for marker in ("key", "secret", "password", "hmac")):
                if not name.lower().endswith("_key_id"):
                    sensitive_names.add(name)
        return sensitive_names

    def validate_secret_settings(self) -> None:
        """Validate marked string secrets without confusing numeric limits for credentials."""
        if self.environment in {"development", "test"}:
            return
        sensitive_names = type(self).sensitive_string_fields()
        values: dict[str, str] = {}
        for name in sorted(sensitive_names):
            value = getattr(self, name)
            raw_value = value.get_secret_value() if isinstance(value, SecretStr) else value
            if not isinstance(raw_value, str) or not raw_value:
                if name == "smtp_password" and not self.smtp_username:
                    continue
                raise ValueError(f"{name.upper()} must be configured outside development/test")
            default = type(self).model_fields[name].default
            default_value = default.get_secret_value() if isinstance(default, SecretStr) else default
            if default_value not in (None, "") and raw_value == default_value:
                raise ValueError(f"{name.upper()} must not use the default outside development/test")
            if len(raw_value) < 32:
                raise ValueError(f"{name.upper()} must be at least 32 characters")
            values[name] = raw_value
        duplicates = {value for value in values.values() if list(values.values()).count(value) > 1}
        if duplicates:
            raise ValueError("Sensitive signing/encryption keys must be distinct")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.validate_production()
    return settings
