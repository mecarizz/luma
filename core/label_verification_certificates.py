"""Create a locally trusted HTTPS certificate for phone-camera access."""
from __future__ import annotations

import ipaddress
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def get_local_ipv4_addresses() -> list[str]:
    addresses: set[str] = set()
    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = result[4][0]
            if not ipaddress.ip_address(address).is_loopback:
                addresses.add(address)
    except OSError:
        pass

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_socket:
            route_socket.connect(("192.0.2.1", 80))
            address = route_socket.getsockname()[0]
            if not ipaddress.ip_address(address).is_loopback:
                addresses.add(address)
    except OSError:
        pass

    if not addresses:
        raise RuntimeError("No local network IPv4 address is available for phone access.")
    return sorted(addresses)


def get_preferred_local_ipv4(addresses: list[str] | None = None) -> str:
    candidates = addresses or get_local_ipv4_addresses()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_socket:
            route_socket.connect(("192.0.2.1", 80))
            preferred = route_socket.getsockname()[0]
            if preferred in candidates:
                return preferred
    except OSError:
        pass
    return candidates[0]


def ensure_local_server_certificate(
    cert_dir: str | Path,
) -> tuple[Path, Path, Path]:
    directory = Path(cert_dir)
    directory.mkdir(parents=True, exist_ok=True)
    ca_cert_path = directory / "luma-label-verification-ca.crt"
    ca_key_path = directory / "luma-label-verification-ca.key"
    server_cert_path = directory / "luma-label-verification-server.crt"
    server_key_path = directory / "luma-label-verification-server.key"

    if ca_cert_path.exists() != ca_key_path.exists():
        raise RuntimeError(
            "The local verification certificate is incomplete. Remove its certificate files "
            "from Luma's label_verification\\certs data folder and restart verification."
        )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if ca_cert_path.exists():
        ca_key = serialization.load_pem_private_key(
            ca_key_path.read_bytes(), password=None
        )
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_name = x509.Name(
            [
                x509.NameAttribute(NameOID.COMMON_NAME, "Luma Label Verification CA"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Luma"),
            ]
        )
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_name)
            .issuer_name(ca_name)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_path.write_bytes(
            ca_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))

    local_ips = get_local_ipv4_addresses()
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    san_entries = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        *(x509.IPAddress(ipaddress.IPv4Address(address)) for address in local_ips),
    ]
    hostname = socket.gethostname()
    if hostname:
        try:
            hostname = hostname.rstrip(".").encode("idna").decode("ascii")
        except UnicodeError:
            hostname = ""
        if hostname:
            san_entries.extend(
                [x509.DNSName(hostname), x509.DNSName(f"{hostname}.local")]
            )
    server_name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Luma Label Verification"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Luma"),
        ]
    )
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(server_name)
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=820))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    server_key_path.write_bytes(
        server_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    server_cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    return ca_cert_path, server_cert_path, server_key_path
