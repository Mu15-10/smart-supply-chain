"""Operational CLI for one-time platform-admin bootstrap and break-glass recovery."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from sqlalchemy import select

from .main import (
    PlatformAdmin,
    PlatformAdminRecoveryCode,
    Session,
    _argon2_hash,
    _encrypt_platform_totp,
    _new_platform_totp,
    _recovery_code_hash,
    engine,
    limiter_key,
    rds,
    settings,
    uuid,
    write_audit,
)


def _bootstrap(args: argparse.Namespace) -> int:
    email = input("Platform admin email: ").strip().lower()
    with Session(engine) as db:
        if db.scalar(select(PlatformAdmin.id).limit(1)) is not None:
            raise SystemExit("A platform admin already exists; bootstrap is one-time")
    password = getpass.getpass("Platform admin password: ")
    confirmation = getpass.getpass("Repeat password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match")
    with Session(engine) as db:
        if db.scalar(select(PlatformAdmin.id).limit(1)) is not None:
            raise SystemExit("A platform admin already exists; bootstrap is one-time")
        _secret, encoded = _new_platform_totp()
        admin = PlatformAdmin(
            id=str(uuid.uuid4()),
            email=email,
            password_hash=_argon2_hash(password),
            totp_secret_ciphertext=_encrypt_platform_totp(encoded),
        )
        db.add(admin)
        db.flush()
        recovery_codes = [
            __import__("secrets").token_urlsafe(12) for _ in range(settings.platform_admin_recovery_code_count)
        ]
        db.add_all(
            PlatformAdminRecoveryCode(
                id=str(uuid.uuid4()), platform_admin_id=admin.id, code_hash=_recovery_code_hash(code)
            )
            for code in recovery_codes
        )
        write_audit(
            db,
            "platform_admin_bootstrapped",
            actor_type="system",
            target_type="platform_admin",
            target_id=admin.id,
        )
        db.commit()
    uri = f"otpauth://totp/{settings.platform_admin_jwt_issuer}:{email}?secret={encoded}&issuer={settings.platform_admin_jwt_issuer}"
    # These values are intentionally printed exactly once after the transaction commits.
    print(json.dumps({"email": email, "totp_seed": encoded, "otpauth_uri": uri, "recovery_codes": recovery_codes}))
    return 0


def _approval(path_text: str) -> str:
    path = Path(path_text)
    if not path.is_file():
        raise SystemExit("A written external approval file is required")
    value = path.read_text(encoding="utf-8").strip()
    if not value.startswith("MADAR-BREAK-GLASS-APPROVED:"):
        raise SystemExit("Approval file has the wrong break-glass marker")
    return value


def _break_glass(args: argparse.Namespace) -> int:
    _approval(args.approval_file)
    email = input("Platform admin email: ").strip().lower()
    with Session(engine) as db:
        admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email).with_for_update())
        if admin is None:
            raise SystemExit("Platform admin not found")
        if args.operation == "unlock-limiter" and rds is not None:
            rds.delete(limiter_key("platform-second-factor", admin.id))
        if args.operation == "reset-totp":
            _secret, encoded = _new_platform_totp()
            admin.totp_secret_ciphertext = _encrypt_platform_totp(encoded)
            from .main import _replace_platform_recovery_codes

            recovery_codes = _replace_platform_recovery_codes(db, admin)
        admin.token_version += 1
        write_audit(
            db,
            "platform_break_glass",
            actor_type="system",
            target_type="platform_admin",
            target_id=admin.id,
            details={"reason": args.operation},
        )
        db.commit()
    if args.operation == "reset-totp":
        uri = f"otpauth://totp/{settings.platform_admin_jwt_issuer}:{email}?secret={encoded}&issuer={settings.platform_admin_jwt_issuer}"
        print(json.dumps({"email": email, "totp_seed": encoded, "otpauth_uri": uri, "recovery_codes": recovery_codes}))
    else:
        print(json.dumps({"unlocked": True, "email": email}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="resource", required=True)
    platform = sub.add_parser("platform-admin")
    actions = platform.add_subparsers(dest="command", required=True)
    bootstrap = actions.add_parser("bootstrap")
    bootstrap.set_defaults(handler=_bootstrap)
    break_glass = actions.add_parser("break-glass")
    break_glass.add_argument("operation", choices=("unlock-limiter", "reset-totp"))
    break_glass.add_argument("--approval-file", required=True)
    break_glass.set_defaults(handler=_break_glass)
    args = parser.parse_args()
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
