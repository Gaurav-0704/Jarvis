"""Make the rig's throwaway keys and configs (#538). Run once per rig run.

Writes into the shared volume:

- ``ca.pem``: a rig CA for the relay's own tunnel name and Pebble's API (its
  key is thrown away). It does NOT sign the laptop's public name: that
  certificate comes from Pebble, through the relay, by TLS-ALPN-01.
- ``tunnel.crt``/``tunnel.key``: the relay's tunnel certificate.
- ``pebble.crt``/``pebble.key``/``pebble-config.json``: Pebble's API TLS.
- ``connector.key`` and the relay's and connector's TOML configs.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from jarvis_worker.connector import write_new_key

NAME = "jarvis.example.test"
RELAY_NAME = "relay.example.test"


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def main(out: Path) -> None:
    """Write everything into ``out``."""
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "relay rig CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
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
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    (out / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))

    for stem, host in (("tunnel", RELAY_NAME), ("pebble", "pebble")):
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        (out / f"{stem}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path = out / f"{stem}.key"
        key_path.write_bytes(_key_pem(key))
        # Pebble runs as its image's own user; this is a throwaway test key.
        key_path.chmod(0o644 if stem == "pebble" else 0o600)

    (out / "pebble-config.json").write_text(
        json.dumps(
            {
                "pebble": {
                    "listenAddress": "0.0.0.0:14000",
                    "managementListenAddress": "0.0.0.0:15000",
                    "certificate": "/shared/pebble.crt",
                    "privateKey": "/shared/pebble.key",
                    "httpPort": 5002,
                    "tlsPort": 443,  # TLS-ALPN-01 to the relay's public port
                    "ocspResponderURL": "",
                    "externalAccountBindingRequired": False,
                }
            }
        )
    )

    public_key = write_new_key(out / "connector.key")
    (out / "relay.toml").write_text(
        "[relay]\n"
        'public_listen = "0.0.0.0:443"\n'
        'tunnel_listen = "0.0.0.0:8443"\n'
        'tunnel_cert = "tunnel.crt"\n'
        'tunnel_key = "tunnel.key"\n'
        "\n[[laptop]]\n"
        f'name = "{NAME}"\n'
        f'public_key = "{public_key}"\n'
    )
    (out / "connector.toml").write_text(
        "[connector]\n"
        f'relay = "{RELAY_NAME}:8443"\n'
        'relay_ca = "ca.pem"\n'
        f'name = "{NAME}"\n'
        'key_file = "connector.key"\n'
        'target = "127.0.0.1:8443"\n'
    )
    print("rig keys and configs written")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
