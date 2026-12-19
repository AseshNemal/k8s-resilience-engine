"""The certificates Linkerd needs, made fresh for one cluster each time tracing is turned on.

Identity: a root (trust anchor) and an issuer CA it signs, as Linkerd's documentation lays out; the identity
controller signs each proxy's certificate with the issuer. Webhooks: one self-signed serving certificate per
admission webhook, whose own certificate is the CA bundle the API server checks it against. All keys are
ECDSA P-256 with SHA-256: Linkerd's identity accepts only P-256 for its trust anchor and issuer. Nothing is reused between turns: turning tracing off removes every proxy, so no proxy still
holds an identity from the previous root.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

VALID_FOR = timedelta(days=365)
CLOCK_SKEW = timedelta(minutes=5)
WEBHOOKS = ("linkerd-proxy-injector", "linkerd-sp-validator", "linkerd-policy-validator")


@dataclass(frozen=True)
class Pair:
    cert_pem: str
    key_pem: str


@dataclass(frozen=True)
class LinkerdCertificates:
    trust_anchor: str
    issuer: Pair
    webhooks: dict[str, Pair]
    """Webhook service name → its serving certificate (also its CA bundle) and key."""


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _pem(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def _cert(subject: str, key, issuer_name: str, signer, *, ca: bool, path_length: int | None = None,
          dns: str | None = None, now: datetime) -> x509.Certificate:
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - CLOCK_SKEW)
        .not_valid_after(now + VALID_FOR)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=path_length), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )
    if ca:
        builder = builder.add_extension(x509.KeyUsage(
            digital_signature=False, content_commitment=False, key_encipherment=False, data_encipherment=False,
            key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    else:
        builder = builder.add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=True, data_encipherment=False,
            key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        builder = builder.add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    if dns:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
    return builder.sign(signer, hashes.SHA256())


def _text(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def generate(namespace: str = "linkerd", trust_domain: str = "cluster.local") -> LinkerdCertificates:
    now = datetime.now(timezone.utc)
    root_key, issuer_key = _key(), _key()
    root_name, issuer_name = f"root.linkerd.{trust_domain}", f"identity.linkerd.{trust_domain}"
    root = _cert(root_name, root_key, root_name, root_key, ca=True, path_length=1, now=now)
    issuer = _cert(issuer_name, issuer_key, root_name, root_key, ca=True, path_length=0, now=now)
    webhooks = {}
    for service in WEBHOOKS:
        key, dns = _key(), f"{service}.{namespace}.svc"
        webhooks[service] = Pair(_text(_cert(dns, key, dns, key, ca=False, dns=dns, now=now)), _pem(key))
    return LinkerdCertificates(_text(root), Pair(_text(issuer), _pem(issuer_key)), webhooks)
