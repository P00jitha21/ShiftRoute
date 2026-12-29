"""Password hashing, signed login tokens and server-side sessions (gap 3).

Each token carries a session id backed by a sessions row: current_user rejects
expired, idle or revoked sessions, /auth/logout ends the session server-side,
and password changes or deactivation revoke everything at once.
"""
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from backend.api.store import UserAccount, UserSession
from backend.db.session import SessionLocal
from backend.settings import ROOT, settings

bearer = HTTPBearer()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt_hex, _digest = stored.split("$")
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt_hex)), stored)


def _cipher() -> Fernet:
    load_dotenv(ROOT / ".env")
    return Fernet(os.environ["API_SECRET"].encode())


def _auth_settings() -> dict:
    return settings().get("auth", {})


def session_lifetime() -> timedelta:
    return timedelta(hours=float(_auth_settings().get("session_hours", 8)))


def idle_limit() -> timedelta:
    return timedelta(minutes=float(_auth_settings().get("idle_minutes", 120)))


def issue_token(username: str, client: str = "", session=None) -> str:
    """Create a server-side session and return the token that carries it."""
    now = datetime.now()
    expires = now + session_lifetime()
    own_session = session is None
    if own_session:
        session = SessionLocal()
    try:
        row = UserSession(id=uuid.uuid4().hex, username=username,
                          created_at=now, last_seen_at=now,
                          expires_at=expires, client=client[:64])
        session.add(row)
        session.flush()
        _enforce_session_limit(session, username)
        token = _cipher().encrypt(json.dumps(
            {"sub": username, "sid": row.id, "iat": now.isoformat()}).encode()).decode()
        if own_session:
            session.commit()
        return token
    finally:
        if own_session:
            session.close()


def _enforce_session_limit(session, username: str) -> None:
    limit = int(_auth_settings().get("max_sessions_per_user", 5))
    rows = session.scalars(select(UserSession).where(
        UserSession.username == username,
        UserSession.revoked_at.is_(None)).order_by(UserSession.last_seen_at)).all()
    for old in rows[:-limit] if len(rows) > limit else []:
        old.revoked_at = datetime.now()
        session.add(old)


def read_token(token: str) -> dict:
    data = _cipher().decrypt(token.encode(), ttl=int(session_lifetime().total_seconds()))
    return json.loads(data)


def _session_state(row: UserSession, now: datetime) -> str | None:
    """None when the session is live, otherwise why it was rejected."""
    if row.revoked_at is not None:
        return "revoked"
    if row.expires_at <= now:
        return "expired"
    if row.last_seen_at + idle_limit() <= now:
        return "idle"
    return None


def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    try:
        payload = read_token(credentials.credentials)
    except InvalidToken:
        raise HTTPException(401, "Session expired or invalid. Sign in again.")
    username, session_id = payload.get("sub"), payload.get("sid")
    now = datetime.now()
    with SessionLocal() as session:
        user = session.get(UserAccount, username)
        row = session.get(UserSession, session_id) if session_id else None
        if user is None or row is None or row.username != username:
            raise HTTPException(401, "Unknown user or session. Sign in again.")
        if getattr(user, "active", True) is False:
            raise HTTPException(401, "This account is deactivated.")
        state = _session_state(row, now)
        if state:
            raise HTTPException(
                401, "Session %s. Sign in again." % state if state != "idle"
                else "You were signed out after inactivity. Sign in again.")
        row.last_seen_at = now
        session.add(row)
        session.commit()
        user.session_id = session_id
    return user


def logout(token: str, also_threads: bool = True) -> dict:
    """End one session server-side; a copied token stops working at once."""
    try:
        payload = read_token(token)
    except InvalidToken:
        return {"ended": False, "note": "Session expired or invalid."}
    session_id = payload.get("sid")
    threads = []
    ended = False
    with SessionLocal() as session:
        row = session.get(UserSession, session_id)
        if row is not None and row.revoked_at is None:
            row.revoked_at = datetime.now()
            session.add(row)
            threads = _recorded_threads(row)
            if also_threads and threads and _delete_threads_on_logout():
                _delete_threads(threads)
            session.commit()
            ended = True
    return {"ended": ended, "threads_deleted": bool(threads)}


def logout_all(username: str) -> int:
    """Sign the user out everywhere."""
    return revoke_user_sessions(username)


def revoke_user_sessions(username: str) -> int:
    now = datetime.now()
    threads = []
    count = 0
    with SessionLocal() as session:
        rows = session.scalars(select(UserSession).where(
            UserSession.username == username,
            UserSession.revoked_at.is_(None))).all()
        for row in rows:
            row.revoked_at = now
            session.add(row)
            threads.extend(_recorded_threads(row))
            count += 1
        if threads and _delete_threads_on_logout():
            _delete_threads(threads)
        session.commit()
    return count


def revoke_session(session_id: str) -> bool:
    with SessionLocal() as session:
        row = session.get(UserSession, session_id)
        if row is None or row.revoked_at is not None:
            return False
        row.revoked_at = datetime.now()
        session.add(row)
        session.commit()
    return True


def list_sessions(username: str) -> list[dict]:
    with SessionLocal() as session:
        rows = session.scalars(select(UserSession).where(
            UserSession.username == username).order_by(
            UserSession.last_seen_at.desc())).all()
        return [{"id": r.id, "client": r.client,
                 "created_at": r.created_at, "last_seen_at": r.last_seen_at,
                 "expires_at": r.expires_at,
                 "revoked": r.revoked_at is not None} for r in rows]


def _delete_threads_on_logout() -> bool:
    return str(_auth_settings().get("chat_threads_on_logout", "delete")) == "delete"


def _recorded_threads(row: UserSession) -> list[str]:
    raw = (row.thread_ids or "").strip()
    return [part for part in raw.split(",") if part]


def record_chat_thread(session_id: str, thread_id: str) -> None:
    with SessionLocal() as session:
        row = session.get(UserSession, session_id)
        if row is None:
            return
        known = _recorded_threads(row)
        if thread_id not in known:
            known.append(thread_id)
            row.thread_ids = ",".join(known)
            session.add(row)
            session.commit()


def _delete_threads(threads: list[str]) -> None:
    import asyncio

    from agent.graph import delete_thread

    async def _purge():
        for thread in threads:
            try:
                await delete_thread(thread)
            except Exception:
                pass

    try:
        asyncio.run(_purge())
    except RuntimeError:
        # Called from inside a running loop: the session is already revoked,
        # so the threads simply expire with it on the next sweep.
        pass


def require(*roles):
    def check(user=Depends(current_user)):
        if user.role not in roles:
            raise HTTPException(403, "You do not have access to this action")
        return user
    return check
