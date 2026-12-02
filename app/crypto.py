"""RSA key management and detached signatures using cryptography."""

import base64
import binascii
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa, utils


def _public_bytes(key: rsa.RSAPublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _write_new_key(path: Path, content: bytes) -> None:
    # Exclusive creation prevents accidentally overwriting an existing key.
    # 0600 restricts access on POSIX; Windows uses the folder's inherited ACL.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)


def load_or_create_keys(
    directory: Path, *, allow_create: bool
) -> tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]:
    private_path = directory / "private_key.pem"
    public_path = directory / "public_key.pem"

    if not private_path.exists() and not public_path.exists():
        if not allow_create:
            # Never replace missing keys when signatures already exist.
            raise RuntimeError(
                "Signing keys are missing but the registry contains documents. "
                "Restore the original data/keys folder from your backup."
            )
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        # This local MVP uses an unencrypted private key for unattended startup.
        # Protect data/ using your OS account permissions and never commit it.
        _write_new_key(
            private_path,
            private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
        )
        _write_new_key(public_path, _public_bytes(private_key.public_key()))

    if not private_path.is_file() or not public_path.is_file():
        raise RuntimeError(
            "The RSA key pair is incomplete. Restore both original PEM files; "
            "DuxDocx will not silently generate replacements."
        )

    try:
        private_key = serialization.load_pem_private_key(
            private_path.read_bytes(), password=None
        )
        public_key = serialization.load_pem_public_key(public_path.read_bytes())
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise RuntimeError("Cannot read the RSA keys. Restore a valid key backup.") from exc

    if not isinstance(private_key, rsa.RSAPrivateKey) or not isinstance(
        public_key, rsa.RSAPublicKey
    ):
        raise RuntimeError("Both key files must contain RSA keys.")
    if private_key.key_size < 2048:
        raise RuntimeError("The RSA private key must be at least 2048 bits.")
    if private_key.public_key().public_numbers() != public_key.public_numbers():
        raise RuntimeError("The RSA private and public keys do not match.")
    return private_key, public_key


def _pss() -> padding.PSS:
    return padding.PSS(
        mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH
    )


def sign_digest(private_key: rsa.RSAPrivateKey, digest: bytes) -> str:
    # Prehashed signs the SHA-256 digest of the exact file bytes. It avoids
    # accidentally hashing the digest a second time. PSS handles RSA padding.
    signature = private_key.sign(digest, _pss(), utils.Prehashed(hashes.SHA256()))
    return base64.b64encode(signature).decode("ascii")


def verify_digest(
    public_key: rsa.RSAPublicKey, digest: bytes, signature: str
) -> bool:
    try:
        signature_bytes = base64.b64decode(signature, validate=True)
        public_key.verify(
            signature_bytes, digest, _pss(), utils.Prehashed(hashes.SHA256())
        )
    except (InvalidSignature, ValueError, TypeError, binascii.Error):
        return False
    return True
