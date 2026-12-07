"""Module bảo mật mật khẩu chuẩn NIST/OWASP cho CineSight AI Service.

Sử dụng thuật toán PBKDF2-HMAC-SHA256 (100,000 vòng lặp) kèm Salt ngẫu nhiên 16 bytes
và so sánh chống tấn công thời gian (Timing-Attack Resistant) bằng `hmac.compare_digest`.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
import time

import jwt
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ALGORITHM = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 100_000
SALT_BYTES = 16


def is_password_hashed(value: str) -> bool:
    """Kiểm tra xem chuỗi mật khẩu đã ở định dạng băm PBKDF2-HMAC-SHA256 chưa."""
    if not value or not isinstance(value, str):
        return False
    parts = value.split("$")
    return len(parts) == 4 and parts[0] == ALGORITHM and parts[1].isdigit()


def hash_password(plain_password: str, iterations: int = DEFAULT_ITERATIONS) -> str:
    """Băm mật khẩu chữ thường thành chuỗi chuẩn `pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>`.
    Nếu đầu vào đã được băm sẵn thì trả về nguyên vẹn (idempotent).
    """
    if plain_password is None:
        raise ValueError("Mật khẩu không được để trống")
    clean_pw = str(plain_password).strip()
    if is_password_hashed(clean_pw):
        return clean_pw

    salt_hex = secrets.token_hex(SALT_BYTES)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        clean_pw.encode("utf-8"),
        bytes.fromhex(salt_hex),
        int(iterations),
    )
    return f"{ALGORITHM}${int(iterations)}${salt_hex}${dk.hex()}"


def verify_password(plain_password: str, stored_password: str) -> bool:
    """Xác thực mật khẩu người dùng nhập vào với giá trị lưu trong CSDL.
    Sử dụng `hmac.compare_digest` để chống tấn công đo thời gian (Timing Attack).
    """
    if plain_password is None or not stored_password:
        return False
    clean_input = str(plain_password).strip()
    stored_str = str(stored_password).strip()

    if is_password_hashed(stored_str):
        try:
            _, iter_str, salt_hex, expected_hash_hex = stored_str.split("$")
            dk = hashlib.pbkdf2_hmac(
                "sha256",
                clean_input.encode("utf-8"),
                bytes.fromhex(salt_hex),
                int(iter_str),
            )
            return hmac.compare_digest(dk.hex(), expected_hash_hex)
        except Exception:
            return False

    # Tương thích ngược nếu còn mật khẩu chữ thường chưa di trú
    return hmac.compare_digest(clean_input.encode("utf-8"), stored_str.encode("utf-8"))



# ---------------------------------------------------------------------------
# Token JWT cho phiên đăng nhập.
# ---------------------------------------------------------------------------
TOKEN_TTL_HOURS_DEFAULT = 48
_SECRET_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".auth_secret")
_secret_cache = None


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def get_secret() -> bytes:
    """Khóa ký token. Ưu tiên biến môi trường CINESIGHT_SECRET; nếu không có thì
    dùng tệp ai_service/.auth_secret (tự sinh lần đầu, đã nằm trong .gitignore)."""
    global _secret_cache
    if _secret_cache:
        return _secret_cache
    env_value = os.environ.get("CINESIGHT_SECRET", "").strip()
    if env_value:
        _secret_cache = env_value.encode("utf-8")
        return _secret_cache
    if not os.path.exists(_SECRET_FILE):
        with open(_SECRET_FILE, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
    with open(_SECRET_FILE, "r", encoding="utf-8") as f:
        _secret_cache = f.read().strip().encode("utf-8")
    return _secret_cache


def _token_ttl_seconds() -> int:
    try:
        hours = float(os.environ.get("CINESIGHT_TOKEN_TTL_HOURS", TOKEN_TTL_HOURS_DEFAULT))
    except ValueError:
        hours = TOKEN_TTL_HOURS_DEFAULT
    return int(hours * 3600)


JWT_ISSUER = "CineSight"
JWT_AUDIENCE = "cinesight-api"


def create_token(user_id: int, now: float = None) -> str:
    """Ký JWT định danh nhân viên. Quyền luôn được tra lại từ CSDL."""
    issued = int(now if now is not None else time.time())
    return jwt.encode(
        {"sub": str(user_id), "iat": issued, "exp": issued + _token_ttl_seconds(),
         "iss": JWT_ISSUER, "aud": JWT_AUDIENCE},
        get_secret(),
        algorithm="HS256",
    )


def verify_token(token: str, now: float = None) -> int | None:
    """Trả mã nhân viên nếu chữ ký và thời hạn JWT hợp lệ."""
    if not isinstance(token, str) or not token:
        return None
    options = {"require": ["sub", "iat", "exp", "iss", "aud"]}
    if now is not None:
        options.update(verify_exp=False, verify_iat=False)
    try:
        payload = jwt.decode(
            token, get_secret(), algorithms=["HS256"],
            issuer=JWT_ISSUER, audience=JWT_AUDIENCE, options=options,
        )
        if type(payload["iat"]) is not int or type(payload["exp"]) is not int:
            return None
        if not payload["iat"] < payload["exp"]:
            return None
        if now is not None and not payload["iat"] <= now < payload["exp"]:
            return None
        user_id = int(payload["sub"])
        return user_id if user_id > 0 else None
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None


QR_SIGNATURE_PREFIX = "ed25519."


def _ticket_signing_key() -> Ed25519PrivateKey:
    # Khóa riêng cho vé được dẫn xuất từ bí mật máy chủ với nhãn riêng.
    seed = hmac.digest(get_secret(), b"CineSight/tickets/Ed25519/v1", "sha256")
    return Ed25519PrivateKey.from_private_bytes(seed)


def get_ticket_qr_public_key() -> str:
    return _b64e(_ticket_signing_key().public_key().public_bytes_raw())


def _ticket_qr_message(room: str, show: str, ticket: str, seat: str) -> bytes:
    clean_room = str(room or "").strip().lower().replace("seats_config_", "")
    if clean_room.isdigit():
        clean_room = f"room{clean_room}"
    clean_seat = str(seat or "").strip().upper()
    match = re.fullmatch(r"([A-Z]+)\s*(\d+)", clean_seat)
    if match:
        clean_seat = f"{match[1]}{int(match[2]):02d}"
    return f"{clean_room}|{str(show or '').strip()}|{str(ticket or '').strip()}|{clean_seat}".encode("utf-8")


def sign_ticket_qr(room: str, show: str, ticket: str, seat: str) -> str:
    signature = _ticket_signing_key().sign(_ticket_qr_message(room, show, ticket, seat))
    return QR_SIGNATURE_PREFIX + _b64e(signature)


def verify_ticket_qr_signature(room: str, show: str, ticket: str, seat: str, signature: str) -> bool:
    if not isinstance(signature, str) or not signature.startswith(QR_SIGNATURE_PREFIX):
        return False
    encoded = signature[len(QR_SIGNATURE_PREFIX):]
    if len(encoded) != 86:
        return False
    try:
        signed = _b64d(encoded)
        if _b64e(signed) != encoded:
            return False
        _ticket_signing_key().public_key().verify(signed, _ticket_qr_message(room, show, ticket, seat))
        return True
    except (InvalidSignature, ValueError):
        return False
