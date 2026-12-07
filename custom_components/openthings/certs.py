"""Compact P-256 ECDSA TLS 1.3 certificate management for OpenThings."""

from __future__ import annotations

import ipaddress
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _san_for_host(lan_host: str) -> x509.GeneralName:
    clean = lan_host.strip()
    try:
        return x509.IPAddress(ipaddress.ip_address(clean))
    except ValueError:
        return x509.DNSName(clean)


def _cert_matches_host(cert_path: Path, lan_host: str) -> bool:
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        if not cn_attrs or str(cn_attrs[0].value) != lan_host:
            return False
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        target = _san_for_host(lan_host)
        if isinstance(target, x509.IPAddress):
            return target.value in san.get_values_for_type(x509.IPAddress)
        return target.value in san.get_values_for_type(x509.DNSName)
    except Exception:  # noqa: BLE001
        return False


def ensure_tls_certificates(certs_dir: Path, lan_host: str) -> tuple[Path, Path]:
    """Return (cert_path, key_path) for a compact P-256 ECDSA cert matching lan_host."""
    host = lan_host.strip() or "127.0.0.1"
    certs_dir.mkdir(parents=True, exist_ok=True)
    cert_path = certs_dir / "server.pem"
    key_path = certs_dir / "server-key.pem"

    if cert_path.exists() and key_path.exists() and _cert_matches_host(cert_path, host):
        return cert_path, key_path

    # Keep extensions minimal so DER stays well below WSM02's 4 KiB TLS record limit.
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(
            x509.SubjectAlternativeName([_san_for_host(host)]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)

    key_path.write_bytes(key_pem)
    os.chmod(key_path, 0o600)
    cert_path.write_bytes(cert_pem)
    os.chmod(cert_path, 0o644)
    return cert_path, key_path
