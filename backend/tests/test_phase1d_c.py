"""1-d-c regression coverage for bootstrap, platform lifecycle, and SMTP trust."""

from __future__ import annotations

import base64
import json
import logging
import secrets
import socketserver
import ssl
import subprocess
import threading
import uuid
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cli, main
from app.email import OutgoingEmail, SmtpEmailSender
from app.main import PlatformAdmin, PlatformAdminRecoveryCode, engine

pytestmark = pytest.mark.postgres
client = TestClient(main.app)
PASSWORD = "Madar!Platform2026"  # noqa: S105 — deterministic test credential


def _create_admin(recovery_code: str = "RECOVERY-ONE") -> tuple[str, bytes]:
    email = f"phase1dc-{uuid.uuid4().hex[:10]}@example.com"
    secret = secrets.token_bytes(20)
    encoded = base64.b32encode(secret).decode().rstrip("=")
    with Session(engine) as db:
        admin = PlatformAdmin(
            id=str(uuid.uuid4()),
            email=email,
            password_hash=main._argon2_hash(PASSWORD),
            totp_secret_ciphertext=main._encrypt_platform_totp(encoded),
        )
        db.add(admin)
        db.flush()
        db.add(
            PlatformAdminRecoveryCode(
                id=str(uuid.uuid4()), platform_admin_id=admin.id, code_hash=main._recovery_code_hash(recovery_code)
            )
        )
        db.commit()
    return email, secret


def _login(email: str, secret: bytes, *, next_step: bool = False) -> tuple[str, str]:
    counter = int(datetime.now(UTC).timestamp()) // 30 + (1 if next_step else 0)
    code = main._totp_code(secret, counter)
    response = client.post("/platform/auth/login", json={"email": email, "password": PASSWORD, "totp_code": code})
    assert response.status_code == 200, response.text
    body = response.json()
    return body["access_token"], code


def test_bootstrap_is_one_time_and_stores_no_plaintext_secret(monkeypatch, capsys, caplog):
    # Models an operator typing secrets into getpass; source: the manager's 1-d-c bootstrap contract.
    answers = iter([f"bootstrap-{uuid.uuid4().hex[:8]}@example.com"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    passwords = iter([PASSWORD, PASSWORD])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: next(passwords))
    caplog.set_level(logging.INFO)
    cli._bootstrap(Namespace())
    output = json.loads(capsys.readouterr().out)
    assert output["totp_seed"] not in caplog.text
    assert output["recovery_codes"][0] not in caplog.text
    with Session(engine) as db:
        admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.email == output["email"]))
        assert admin is not None
        assert output["totp_seed"] not in (admin.totp_secret_ciphertext or "")
        assert (
            db.scalar(
                select(PlatformAdminRecoveryCode).where(
                    PlatformAdminRecoveryCode.code_hash == output["recovery_codes"][0]
                )
            )
            is None
        )
    monkeypatch.setattr("builtins.input", lambda _prompt: output["email"])
    with pytest.raises(SystemExit, match="already exists"):
        cli._bootstrap(Namespace())


def test_totp_rotate_replaces_recovery_codes_and_logout_bumps_token(monkeypatch):
    # Models step-up and one-time secret disclosure; source: platform 1-d-c acceptance contract.
    email, secret = _create_admin()
    token, code = _login(email, secret)
    rotated = client.post(
        "/platform/admin/totp/rotate",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": PASSWORD, "current_totp_code": code},
    )
    assert rotated.status_code == 200, rotated.text
    data = rotated.json()["data"]
    assert data["totp_seed"] and data["recovery_codes"]
    assert "totp_seed" not in rotated.text.split("data")[0]
    with Session(engine) as db:
        assert (
            db.scalar(
                select(PlatformAdminRecoveryCode).where(
                    PlatformAdminRecoveryCode.code_hash == main._recovery_code_hash("RECOVERY-ONE"),
                    PlatformAdminRecoveryCode.used_at.is_(None),
                )
            )
            is None
        )
    rotated_secret = base64.b32decode(data["totp_seed"] + "=" * (-len(data["totp_seed"]) % 8))
    new_token, _ = _login(email, rotated_secret, next_step=True)
    logged_out = client.post("/platform/admin/logout", headers={"Authorization": f"Bearer {new_token}"})
    assert logged_out.status_code == 200
    assert client.post("/platform/admin/logout", headers={"Authorization": f"Bearer {new_token}"}).status_code == 401


def test_revoke_blocks_login_and_recovery_replacement_is_one_time():
    # Models TOTP revocation and recovery-code replacement; source: manager's lifecycle requirements.
    email, secret = _create_admin()
    token, code = _login(email, secret)
    replaced = client.post(
        "/platform/admin/recovery-codes/replace",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": PASSWORD, "current_totp_code": code},
    )
    assert replaced.status_code == 200
    old_login = client.post(
        "/platform/auth/login",
        json={"email": email, "password": PASSWORD, "totp_code": "RECOVERY-ONE"},
    )
    assert old_login.status_code == 401
    current_code = main._totp_code(secret, int(datetime.now(UTC).timestamp()) // 30)
    revoked = client.post(
        "/platform/admin/totp/revoke",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": PASSWORD, "current_totp_code": current_code},
    )
    assert revoked.status_code == 200, revoked.text
    assert (
        client.post(
            "/platform/auth/login", json={"email": email, "password": PASSWORD, "totp_code": current_code}
        ).status_code
        == 401
    )


def test_concurrent_admin_disable_cannot_remove_last_active_admin():
    # Models PostgreSQL row-lock serialization for last-admin protection; source: the manager's race requirement.
    first_email, first_secret = _create_admin("RECOVERY-FIRST")
    second_email, second_secret = _create_admin("RECOVERY-SECOND")
    first_token, first_code = _login(first_email, first_secret)
    second_token, second_code = _login(second_email, second_secret)

    def disable(token: str, code: str, target: str) -> int:
        local_client = TestClient(main.app)
        return local_client.post(
            f"/platform/admins/{target}/status",
            headers={"Authorization": f"Bearer {token}"},
            json={"current_password": PASSWORD, "current_totp_code": code, "is_active": False},
        ).status_code

    with Session(engine) as db:
        ids = db.scalars(select(PlatformAdmin.id).order_by(PlatformAdmin.email)).all()
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(
                lambda args: disable(*args),
                [
                    (first_token, first_code, ids[1]),
                    (second_token, second_code, ids[0]),
                ],
            )
        )
    assert statuses.count(200) <= 1
    with Session(engine) as db:
        assert sum(db.scalars(select(PlatformAdmin.is_active)).all()) == 1


def test_smtp_self_signed_certificate_requires_explicit_ca(tmp_path: Path):
    # Models an SMTP server with a self-signed certificate; source: Python ssl verification contract.
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(  # noqa: S603 — fixed local openssl arguments generate only a disposable test certificate.
        [  # noqa: S607 — fixed system executable, not user-controlled.
            "openssl",  # noqa: S607 — fixed system executable, not user-controlled.
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )

    class SMTPHandler(socketserver.StreamRequestHandler):
        def handle(self):
            def reply(value: bytes) -> None:
                self.wfile.write(value)
                self.wfile.flush()

            try:
                reply(b"220 localhost\r\n")
                tls = False
                while True:
                    line = self.rfile.readline().strip().upper()
                    if line.startswith(b"EHLO"):
                        reply(b"250-localhost\r\n250-STARTTLS\r\n250 OK\r\n")
                    elif line == b"STARTTLS" and not tls:
                        reply(b"220 ready\r\n")
                        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                        context.load_cert_chain(certfile=cert, keyfile=key)
                        self.request = context.wrap_socket(self.request, server_side=True)
                        self.rfile = self.request.makefile("rb")
                        self.wfile = self.request.makefile("wb")
                        tls = True
                    elif line.startswith(b"MAIL FROM") or line.startswith(b"RCPT TO"):
                        reply(b"250 OK\r\n")
                    elif line == b"DATA":
                        reply(b"354 go\r\n")
                        while self.rfile.readline().strip() != b".":
                            pass
                        reply(b"250 queued\r\n")
                    elif line == b"QUIT":
                        reply(b"221 bye\r\n")
                        return
                    else:
                        reply(b"250 OK\r\n")
            except ssl.SSLError:
                # The no-CA branch intentionally aborts the handshake; do not emit
                # a server traceback for this expected client-side verification failure.
                return

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), SMTPHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = main.settings.model_copy(
        update={
            "smtp_host": "127.0.0.1",
            "smtp_port": server.server_address[1],
            "smtp_starttls": True,
            "smtp_tls_verify": True,
            "smtp_ca_file": "",
            "email_from": "no-reply@example.com",
        }
    )
    try:
        with pytest.raises((ssl.SSLCertVerificationError, ssl.SSLError)):
            SmtpEmailSender(base).send(OutgoingEmail("to@example.com", "subject", "body"))
        trusted = base.model_copy(update={"smtp_ca_file": str(cert)})
        SmtpEmailSender(trusted).send(OutgoingEmail("to@example.com", "subject", "body"))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
