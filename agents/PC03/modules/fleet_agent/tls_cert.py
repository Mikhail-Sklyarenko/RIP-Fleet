"""Issue a local CA and a coordinator certificate. Keys stay in the chosen folder.

The private keys are unencrypted PKCS#8. Windows ACL is what keeps them local:
only the current account and SYSTEM can read them. A second run will not
replace an existing pair. A failed write does not leave a partial pair behind.
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlparse

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_NAMES = ("ca.pem", "ca.key", "server.pem", "server.key")
_PRIVATE = ("ca.key", "server.key")


def certificate_ip_sans(path: str | Path) -> set[str]:
    cert = x509.load_pem_x509_certificate(Path(path).read_bytes())
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return set()
    return {str(item) for item in san.get_values_for_type(x509.IPAddress)}


def coordinator_host(url: str) -> str:
    """The address agents dial. It must be the IPv4 name in the certificate."""
    host = urlparse(url or "").hostname or ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("SECURE_LAN URL must use the coordinator IPv4 address") from exc
    if not isinstance(address, ipaddress.IPv4Address) or address.is_unspecified or address.is_multicast:
        raise ValueError("SECURE_LAN URL must use the coordinator IPv4 address")
    return str(address)


def validate_server_material(cert_path: str | Path, key_path: str | Path, ca_path: str | Path,
                             expected_ip: str) -> None:
    """Reject a certificate that does not match this coordinator address and CA."""
    expected = coordinator_host(f"https://{expected_ip}") if "://" not in expected_ip else coordinator_host(expected_ip)
    cert = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
    ca_cert = x509.load_pem_x509_certificate(Path(ca_path).read_bytes())
    private = serialization.load_pem_private_key(Path(key_path).read_bytes(), password=None)
    if _public_bytes(cert.public_key()) != _public_bytes(private.public_key()):
        raise ValueError("certificate does not match the private key")
    now = datetime.datetime.now(datetime.timezone.utc)
    if now < cert.not_valid_before_utc or now > cert.not_valid_after_utc:
        raise ValueError("certificate is outside its validity period")
    if now < ca_cert.not_valid_before_utc or now > ca_cert.not_valid_after_utc:
        raise ValueError("CA certificate is outside its validity period")
    if expected not in certificate_ip_sans(cert_path):
        raise ValueError("certificate SAN does not include the coordinator address")
    try:
        usage = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound as exc:
        raise ValueError("certificate is not marked for TLS server use") from exc
    if ExtendedKeyUsageOID.SERVER_AUTH not in usage:
        raise ValueError("certificate is not marked for TLS server use")
    try:
        basic = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound as exc:
        raise ValueError("CA certificate cannot sign the coordinator certificate") from exc
    if not basic.ca:
        raise ValueError("CA certificate cannot sign the coordinator certificate")
    try:
        ca_cert.public_key().verify(
            cert.signature, cert.tbs_certificate_bytes, padding.PKCS1v15(), cert.signature_hash_algorithm,
        )
    except InvalidSignature as exc:
        raise ValueError("certificate was not signed by the configured CA") from exc


def issue_lan_certificate(directory: str | Path, ip: str, *, days: int = 90) -> dict[str, Path]:
    """Write ca.pem, ca.key, server.pem, and server.key. The server SAN is ``ip``."""
    address = ipaddress.ip_address(ip)
    if not isinstance(address, ipaddress.IPv4Address) or address.is_unspecified or address.is_multicast:
        raise ValueError("coordinator certificate needs one IPv4 address")
    if address.is_loopback and str(address) != "127.0.0.1":
        raise ValueError("coordinator certificate needs one IPv4 address")
    out = Path(directory)
    _refuse_repo_output(out)
    existing = [out / name for name in _NAMES if (out / name).exists()]
    if existing:
        raise FileExistsError("certificate files already exist; move the folder aside before reissue")
    out.mkdir(parents=True, exist_ok=True)
    for leftover in out.glob(".staging-*"):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
    staging = out / f".staging-{uuid.uuid4().hex}"
    published: list[Path] = []
    try:
        staging.mkdir()
        files = _write_material(staging, address, days)
        protect_certificate_dir(staging)
        mapping = {"ca": "ca.pem", "ca_key": "ca.key", "cert": "server.pem", "key": "server.key"}
        result: dict[str, Path] = {}
        for label, name in mapping.items():
            target = out / name
            os.replace(files[label], target)
            published.append(target)
            result[label] = target
        protect_certificate_dir(out)
        return result
    except Exception:
        for path in published:
            path.unlink(missing_ok=True)
        raise
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def protect_certificate_dir(directory: str | Path) -> None:
    """Leave the keys readable by this account and SYSTEM only."""
    if sys.platform != "win32":
        return
    user = os.environ.get("USERNAME") or ""
    if not user:
        raise RuntimeError("cannot identify the account that should read the keys")
    folder = str(Path(directory).resolve())
    _icacls(folder, "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F")
    for name in _PRIVATE:
        path = Path(directory) / name
        if path.is_file():
            _icacls(str(path.resolve()), "/inheritance:r", "/grant:r", f"{user}:R", "*S-1-5-18:R")


def _icacls(path: str, *args: str) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(
        ["icacls", path, *args], capture_output=True, text=True, creationflags=flags,
    )
    if result.returncode != 0:
        raise RuntimeError("certificate folder permissions were not applied")


def _write_material(folder: Path, address: ipaddress.IPv4Address, days: int) -> dict[str, Path]:
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rip-fleet-ca")])
    ca_cert = (
        x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
        .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(address))])
    server_cert = (
        x509.CertificateBuilder().subject_name(server_name).issuer_name(ca_name)
        .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(address)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    files = {
        "ca": folder / "ca.pem",
        "ca_key": folder / "ca.key",
        "cert": folder / "server.pem",
        "key": folder / "server.key",
    }
    files["ca"].write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    files["cert"].write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    _write_key(files["ca_key"], ca_key)
    _write_key(files["key"], server_key)
    validate_server_material(files["cert"], files["key"], files["ca"], str(address))
    return files


def _write_key(path: Path, key) -> None:
    path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))


def _public_bytes(key) -> bytes:
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _refuse_repo_output(path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    resolved = path.resolve()
    try:
        resolved.relative_to(repo.resolve())
    except ValueError:
        return
    data = (repo / "data").resolve()
    try:
        resolved.relative_to(data)
    except ValueError:
        raise ValueError("certificate output must be outside the repository or under data/") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a coordinator certificate for one LAN address.")
    parser.add_argument("--ip", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    files = issue_lan_certificate(args.out, args.ip)
    print(f"ca={files['ca']}")
    print(f"cert={files['cert']}")
    print("private keys stayed in the output folder")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
