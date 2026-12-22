from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
import os
from pathlib import Path
import secrets
import tempfile

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

RENEW = timedelta(days=30)

def name(value):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, value)])

def key_bytes(key):
    return key.private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()
    )

def sign(subject, key, now, *, authority=None, addresses=None):
    root = authority is None
    issuer, signer = (subject, key) if root else authority
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650 if root else 180))
        .add_extension(
            x509.BasicConstraints(ca=root, path_length=0 if root else None), True
        )
        .add_extension(
            x509.KeyUsage(
                not root, False, False, False, False, root, root, False, False
            ),
            True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
            False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
    )
    if not root:
        cert = cert.add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(IPv4Address(ip)) for ip in addresses]
            ),
            False,
        )
    return cert.sign(signer, hashes.SHA256())

def stage(tmp, filename, data, uid=None):
    path = tmp / filename
    path.write_bytes(data)
    path.chmod(0o644 if uid is None else 0o400)
    if uid is not None:
        os.chown(path, uid, -1)
    return path

def issue(folder, uid, addresses, *, force=False, enrolled=False, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    public, private = folder / "ca.crt", folder / "ca.key"
    cert, key = folder / "server.crt", folder / "server.key"
    with tempfile.TemporaryDirectory(dir=folder) as directory:
        tmp = Path(directory)
        if enrolled or public.exists() or private.exists():
            ca = x509.load_pem_x509_certificate(public.read_bytes())
            signer = ser.load_pem_private_key(private.read_bytes(), None)
            if signer.public_key() != ca.public_key():
                raise ValueError("RD Web CA key mismatch")
        else:
            signer = ec.generate_private_key(ec.SECP256R1())
            ca = sign(name("RD Web CA " + secrets.token_hex(6)), signer, now)
            stage(tmp, private.name, key_bytes(signer), os.getuid()).replace(private)
            stage(tmp, public.name, ca.public_bytes(ser.Encoding.PEM)).replace(public)
        if not ca.not_valid_before <= now < ca.not_valid_after - timedelta(days=180):
            raise ValueError("Check system clock or replace expiring RD Web CA")
        if not force and cert.exists() and key.exists():
            try:
                current = x509.load_pem_x509_certificate(cert.read_bytes())
                current.verify_directly_issued_by(ca)
                ips = current.extensions.get_extension_for_class(
                    x509.SubjectAlternativeName
                )
                if (
                    current.not_valid_before <= now < current.not_valid_after - RENEW
                    and ips.value.get_values_for_type(x509.IPAddress)
                    == list(map(IPv4Address, addresses))
                    and key.stat().st_uid == uid
                    and current.public_key()
                    == ser.load_pem_private_key(key.read_bytes(), None).public_key()
                ):
                    return False
            except (ValueError, TypeError, InvalidSignature, x509.ExtensionNotFound):
                pass
        leaf_key = ec.generate_private_key(ec.SECP256R1())
        leaf = sign(
            name(addresses[0]),
            leaf_key,
            now,
            authority=(ca.subject, signer),
            addresses=addresses,
        )
        leaf.verify_directly_issued_by(ca)
        new_key = stage(tmp, key.name, key_bytes(leaf_key), uid)
        new_cert = stage(tmp, cert.name, leaf.public_bytes(ser.Encoding.PEM))
        new_key.replace(key)
        new_cert.replace(cert)
        return True
