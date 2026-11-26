import hashlib
import hmac
import secrets
import time

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.user import LoginSession, User


COOKIE_NAME = "fashion_session"
SESSION_DURATION = 24 * 60 * 60


def digest(value: str) -> str:
  return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_login_session(db: Session, user: User, request: Request, response: Response):
  now = int(time.time())
  db.query(LoginSession).filter(LoginSession.expires_at <= now).delete()
  revoke_login_session(db, request)
  token = secrets.token_urlsafe(32)
  db.add(LoginSession(
    token_hash=digest(token),
    user_id=user.id,
    password_fingerprint=digest(user.hashed_password),
    expires_at=now + SESSION_DURATION,
  ))
  response.headers["Cache-Control"] = "no-store"
  response.set_cookie(
    COOKIE_NAME,
    token,
    max_age=SESSION_DURATION,
    httponly=True,
    secure=settings.AUTH_COOKIE_SECURE or request.url.scheme == "https",
    samesite="strict",
  )


def revoke_login_session(db: Session, request: Request):
  token = request.cookies.get(COOKIE_NAME)
  if token:
    db.query(LoginSession).filter(LoginSession.token_hash == digest(token)).delete()


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
  token = request.cookies.get(COOKIE_NAME)
  session = None
  if token:
    session = (
      db.query(User, LoginSession.password_fingerprint)
      .join(LoginSession, LoginSession.user_id == User.id)
      .filter(LoginSession.token_hash == digest(token), LoginSession.expires_at > int(time.time()))
      .first()
    )

  if session is None or not hmac.compare_digest(digest(session[0].hashed_password), session[1]):
    raise HTTPException(status_code=401, detail="请登录后再操作")

  user = session[0]
  requested_user_id = request.query_params.get("user_id")
  if requested_user_id is not None and requested_user_id != str(user.id):
    raise HTTPException(status_code=403, detail="无权访问此账户")
  return user
