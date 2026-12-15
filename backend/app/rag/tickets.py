"""Short, signed retrieval capabilities. Database consumption is handled atomically."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from app.core.crypto import _master_keys
from app.core.errors import AppError

MAX_INLINE_EVIDENCE = 5


def _key():
    keys = _master_keys()
    if not keys:
        raise AppError("LLM_KEY_MASTER_MISSING", "服务主密钥未配置", 503)
    return hmac.new(keys[max(keys)], b"m2b-retrieval-ticket-v1", hashlib.sha256).digest()


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def evidence_claims(evidence):
    """Retain v1 inline claims for short lists. Bind longer lists by ordered digest."""
    if len(evidence) <= MAX_INLINE_EVIDENCE:
        return [{k: item[k] for k in ("chunk_id", "version_id", "rank", "raw_distance")} for item in evidence]
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return [{"count": len(evidence), "sha256": hashlib.sha256(encoded).hexdigest()}]


def issue(uid, cid, request_id, query, evidence):
    now = int(time.time())
    payload = {"v": 1, "jti": secrets.token_hex(16), "uid": uid, "cid": cid, "req_id": request_id,
               "scope": "campus", "q_sha256": hashlib.sha256(query.encode()).hexdigest(),
               "ev": evidence_claims(evidence),
               "iat": now, "exp": now+300}
    body = _b64(json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode())
    ticket = body + "." + _b64(hmac.new(_key(), body.encode(), hashlib.sha256).digest())
    if len(ticket.encode()) >= 1024:
        raise AppError("TICKET_TOO_LARGE", "检索票据超出大小限制", 503)
    return ticket, payload


def verify(ticket, uid, cid):
    key = _key()
    try:
        if not isinstance(ticket, str) or len(ticket) >= 1024:
            raise ValueError()
        body, sig = ticket.split(".")
        expected = _b64(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            raise ValueError()
        data = json.loads(base64.b64decode(body+"="*(-len(body)%4), altchars=b"-_", validate=True))
        if (data["v"] != 1 or data["uid"] != uid or data["cid"] != cid or data["scope"] != "campus"
                or data["exp"]-data["iat"] != 300 or data["iat"] > time.time()+5
                or len(data["jti"]) != 32 or not 4 <= len(data["req_id"]) <= 64
                or not 1 <= len(data["ev"]) <= MAX_INLINE_EVIDENCE):
            raise ValueError()
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise AppError("TICKET_INVALID", "检索票据无效", 403) from None
    if data["exp"] <= time.time():
        raise AppError("TICKET_EXPIRED", "检索票据已过期", 403)
    return data
