import os, hashlib, hmac, secrets
from fastapi import Request
from starlette.middleware.sessions import SessionMiddleware

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
    return f"pbkdf2_sha256${salt}${digest}"

def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, expected = stored.split("$", 2)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False

def add_session_middleware(app):
    app.add_middleware(
        SessionMiddleware,
        secret_key=os.getenv("SECRET_KEY", "dev-only-change-this-secret"),
        https_only=os.getenv("SESSION_HTTPS_ONLY", "false").lower() == "true",
        same_site="lax"
    )

def current_user(request: Request):
    return request.session.get("user")
