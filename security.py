"""security.py — パスワードハッシュ(scrypt, 標準ライブラリのみ)と、接続元の判定"""
import hashlib
import hmac
import re
import secrets

_N, _R, _P = 2**14, 8, 1


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(calc.hex(), h)
    except ValueError:
        return False


# 存在しないログインIDでも同じだけ時間をかけ、IDの有無を応答時間から推測されないようにする
DUMMY_HASH = hash_password(secrets.token_hex(8))

# スマートフォン(タブレットは対象外)。iPad の Safari は "Mobile/..." を含むので、"Mobi" だけでは判定しない
_MOBILE_RE = re.compile(r"iPhone|iPod|Windows Phone|IEMobile|BlackBerry|BB10|Opera Mini|Android.*Mobile", re.I)


def is_smartphone(user_agent: str | None) -> bool:
    return bool(user_agent and _MOBILE_RE.search(user_agent))


def client_ip(headers, fallback: str | None) -> str:
    """接続元IP。Render の前段(Cloudflare)が付ける True-Client-IP を優先する。
    X-Forwarded-For は利用者が任意の値を足せるので、他に手がかりが無いときだけ使う"""
    for h in ("true-client-ip", "cf-connecting-ip"):
        v = headers.get(h, "").strip()
        if v:
            return v[:64]
    xff = headers.get("x-forwarded-for", "").split(",")[0].strip()
    return (xff or fallback or "")[:64]
