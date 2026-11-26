import hashlib
import hmac
import re
import secrets


ITERATIONS = 600_000
HASH_PREFIX = f"pbkdf2_sha256${ITERATIONS}$"
HASH_PATTERN = re.compile(re.escape(HASH_PREFIX) + r"([0-9a-f]{32})\$([0-9a-f]{64})")


def derive_password_key(password: str, salt: bytes) -> bytes:
  return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)


def hash_password(password: str) -> str:
  salt = secrets.token_bytes(16)
  digest = derive_password_key(password, salt)
  return f"{HASH_PREFIX}{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
  match = HASH_PATTERN.fullmatch(stored_hash)
  if match is None:
    return False
  salt, digest = map(bytes.fromhex, match.groups())
  return hmac.compare_digest(derive_password_key(password, salt), digest)
