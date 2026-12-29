import hashlib, hmac, os, secrets
from datetime import datetime, timedelta, timezone
from fastapi import Depends, HTTPException, Header
from sqlalchemy.orm import Session
import jwt
from .database import get_db
from .models import User

SECRET_KEY = os.getenv("PAPERCODE_JWT_SECRET", "dev-secret-change-in-production")
ALGORITHM = "HS256"
TIER_RANK = {"free": 1, "plus": 2, "pro": 3}


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${dk}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, dk = stored.split("$", 1)
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
        return hmac.compare_digest(check, dk)
    except Exception:
        return False


def create_access_token(user_id: int, username: str, tier: str, role: str = "student", college_id: int | None = None) -> str:
    payload = {
        "sub": str(user_id),
        "username": username,
        "tier": tier,
        "role": role,
        "college_id": college_id,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user_optional(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user = db.query(User).filter(User.id == int(payload["sub"])).first()
        if user and not user.is_active:
            return None
        return user
    except Exception:
        return None


def require_user(user: User | None = Depends(get_current_user_optional)) -> User:
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account has been deactivated by an administrator")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Main Admin privileges required")
    return user


def require_college_admin(user: User = Depends(require_user)) -> User:
    if user.role not in ("college_admin", "admin"):
        raise HTTPException(status_code=403, detail="College Admin or Main Admin privileges required")
    return user


def check_tier_access(user_tier: str, required_tier: str) -> bool:
    return TIER_RANK.get(user_tier, 1) >= TIER_RANK.get(required_tier, 1)
