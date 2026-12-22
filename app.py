import os
import time
import re
import secrets
import hashlib
import uuid
import unicodedata
from collections import Counter
from io import BytesIO
from urllib.parse import quote
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from db import (ADMIN_ROLES, ENTRY_ROLES, GOLF_EDIT_ROLES, MEALS, ROLES, AuthLog, GolfBooking, GolfLog, GolfVehicle, LayoutItem, PriceLog, Setting, SlotLimit,
                TableAssignment, UnitPrice, Reservation, ReservationHistory, SessionLocal, TimeSlot,
                User, init_db, now_jst)
from security import DUMMY_HASH, client_ip, hash_password, is_smartphone, verify_password

BASE = Path(__file__).parent
IS_PROD = bool(os.environ.get("DATABASE_URL"))
ON_RENDER = bool(os.environ.get("RENDER"))  # Render が自動で設定する
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
INT_MAX = 2_147_483_647  # 人数に上限は設けない(DBの整数型の範囲のみ)


def bootstrap_admin() -> None:
    """ユーザーが1人もいなければ最初の管理者を作る"""
    with SessionLocal() as s:
        if s.scalar(select(func.count()).select_from(User)):
            return
        username = os.environ.get("ADMIN_USERNAME")
        password = os.environ.get("ADMIN_PASSWORD")
        if not (username and password):
            if IS_PROD:
                print("[warn] ユーザー未登録: ADMIN_USERNAME / ADMIN_PASSWORD を設定して再起動してください")
                return
            username, password = "admin", "admin"  # ローカル開発用
            print("[info] ローカル開発用の管理者 admin / admin を作成しました")
        s.add(User(username=username, display_name="管理者", password_hash=hash_password(password),
                   role="admin", is_admin=True))
        s.commit()


def bootstrap_developer() -> None:
    """DEVELOPER_USERNAME / DEVELOPER_PASSWORD が設定され、そのIDが未登録なら最上位ロールのアカウントを作る"""
    username = os.environ.get("DEVELOPER_USERNAME", "").strip()
    password = os.environ.get("DEVELOPER_PASSWORD", "")
    if not (username and password):
        return
    with SessionLocal() as s:
        if s.scalar(select(User).where(User.username == username)):
            return
        s.add(User(username=username, display_name=ROLES["developer"], password_hash=hash_password(password),
                   role="developer", is_admin=True))
        s.commit()
        print(f"[info] 最上位ロールのアカウント {username} を作成しました")


@asynccontextmanager
async def lifespan(_app):
    if ON_RENDER and not IS_PROD:
        # 消えるディスク上の SQLite や開発用 admin/admin で本番起動しないよう止める
        raise RuntimeError("DATABASE_URL が未設定です。Render で PostgreSQL を接続してください")
    init_db()
    bootstrap_admin()
    bootstrap_developer()
    yield


# API の仕様書ページ(/docs など)は外部から構成を調べる手がかりになるので公開しない
app = FastAPI(title="阿蘇 管理台帳", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SESSION_SECRET") or secrets.token_hex(32),
    session_cookie="amt_session",
    max_age=60 * 60 * 12,
    same_site="lax",
    https_only=IS_PROD or ON_RENDER,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.middleware("http")
async def no_stale_assets(request: Request, call_next):
    """デプロイ後に古い画面(JS/CSS/HTML)が残らないよう、毎回サーバーに更新を確認させる(未変更なら304)"""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.middleware("http")
async def api_etag(request: Request, call_next):
    """自動更新(ポーリング)の通信量削減: GET の API 応答に ETag を付け、前回と同じ内容なら 304 で本文を送らない"""
    response = await call_next(request)
    if (request.method != "GET" or not request.url.path.startswith("/api/") or response.status_code != 200
            or not response.headers.get("content-type", "").startswith("application/json")):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    etag = f'W/"{hashlib.md5(body).hexdigest()}"'
    not_modified = request.headers.get("if-none-match") == etag
    new = Response(b"" if not_modified else body, status_code=304 if not_modified else 200)
    # Set-Cookie など同名ヘッダーが複数あっても落とさないよう、元のヘッダーをそのまま引き継ぐ
    skip = {b"content-length", b"etag", b"cache-control"}
    new.raw_headers += [(k, v) for k, v in response.raw_headers if k.lower() not in skip]
    new.headers["ETag"] = etag
    new.headers["Cache-Control"] = "private, no-cache"  # ブラウザは毎回確認し、未変更なら手元の結果を使う
    return new


# ---------- 不正アクセス対策 ----------
LOCK_WINDOW = timedelta(minutes=15)
USER_MAX_FAILS = 5   # 同じログインIDで15分間に5回失敗したら、そのIDを最後の失敗から15分ロック
IP_MAX_FAILS = 20    # 同じ接続元から15分間に20回失敗したら、その接続元を15分ロック
SECURITY_ACTIONS = ("login_failed", "login_locked", "mobile_blocked", "origin_blocked")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
       "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; font-src 'self' https://cdnjs.cloudflare.com; "
       "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
       "frame-ancestors 'none'")
MOBILE_MESSAGE = "スマートフォンからはご利用いただけません。パソコンまたはタブレットからログインしてください"
MOBILE_PAGE = f"""<!DOCTYPE html><html lang="ja"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>ご利用いただけません｜管理台帳</title>
<style>body{{font-family:system-ui,sans-serif;background:#f4f6f8;margin:0;min-height:100vh;display:flex;align-items:center;
justify-content:center;padding:16px;box-sizing:border-box;color:#263238}}div{{background:#fff;border:1px solid #dde3ea;
border-radius:12px;padding:28px 22px;max-width:340px;text-align:center;line-height:1.7}}h1{{font-size:17px;margin:0 0 8px}}
p{{font-size:14px;margin:0;color:#555}}</style></head><body><div><h1>スマートフォンからはご利用いただけません</h1>
<p>管理台帳は、パソコンまたはタブレットからご利用ください。</p></div></body></html>"""


def request_ip(request: Request) -> str:
    return client_ip(request.headers, request.client.host if request.client else None)


def security_log(request: Request, action: str, username: str = "", user_id: int | None = None) -> None:
    """不正アクセスの疑いを記録する。同じ接続元から大量に来た場合は記録を間引き、DBを埋められないようにする"""
    ip = request_ip(request)
    with SessionLocal() as s:
        if action != "login_failed" and s.scalar(select(func.count()).select_from(AuthLog).where(
                AuthLog.ip == ip, AuthLog.action == action, AuthLog.at >= now_jst() - timedelta(minutes=10))) >= 30:
            return
        s.add(AuthLog(user_id=user_id, username=username[:64], action=action, ip=ip,
                      user_agent=request.headers.get("user-agent", "")[:255]))
        s.commit()


def login_locked(db: Session, username: str, ip: str) -> bool:
    since = now_jst() - LOCK_WINDOW
    fails = select(func.count()).select_from(AuthLog).where(AuthLog.action == "login_failed", AuthLog.at >= since)
    return (db.scalar(fails.where(func.lower(AuthLog.username) == username.lower()[:64])) >= USER_MAX_FAILS
            or (bool(ip) and db.scalar(fails.where(AuthLog.ip == ip)) >= IP_MAX_FAILS))


def same_origin(request: Request) -> bool:
    """データを変える要求が、このサイトの画面から送られたか(他のサイトに仕込まれた送信を断る)"""
    src = request.headers.get("origin") or request.headers.get("referer")
    if not src or src == "null":
        return src is None  # ブラウザ以外(ヘッダーなし)は通す。"null" は不審な送信元なので断る
    netloc = src.split("://", 1)[-1].split("/", 1)[0]
    hosts = {request.headers.get("host", ""), request.headers.get("x-forwarded-host", "").split(",")[0].strip()}
    return netloc in hosts - {""}


@app.middleware("http")
async def guard(request: Request, call_next):
    """スマートフォンからの利用と、他のサイトからの送信を断り、全応答に防御用のヘッダーを付ける"""
    path = request.url.path
    if path != "/healthz" and not path.startswith("/static/") and is_smartphone(request.headers.get("user-agent")):
        if path == "/api/login" and request.method == "POST":
            security_log(request, "mobile_blocked")
        response = (JSONResponse({"detail": MOBILE_MESSAGE}, 403) if path.startswith("/api/")
                    else HTMLResponse(MOBILE_PAGE, 403))
    elif request.method in UNSAFE_METHODS and not same_origin(request):
        security_log(request, "origin_blocked")
        response = JSONResponse({"detail": "不正な送信元からの操作は受け付けられません"}, 403)
    else:
        response = await call_next(request)
    h = response.headers
    h.setdefault("Content-Security-Policy", CSP)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    if IS_PROD or ON_RENDER:
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


# 応答を gzip 圧縮して送る(JSON・JS・CSS・HTML)
app.add_middleware(GZipMiddleware, minimum_size=500)


# ---------- 共通依存 ----------
def get_db():
    with SessionLocal() as s:
        yield s


IDLE_LIMIT = 60 * 60 * 2  # 操作がないまま2時間たつと自動でログアウト(画面の自動更新は操作に数えない)


def session_user(request: Request, db: Session) -> User | None:
    uid = request.session.get("uid")
    if uid is None:
        return None
    now = time.time()
    last = request.session.get("last", now)
    if now - last > IDLE_LIMIT:
        request.session.clear()
        return None
    # 自動更新(API への GET)では延ばさない。画面を開く・保存するなどの操作で延ばす
    if request.method != "GET" or not request.url.path.startswith("/api/"):
        request.session["last"] = now
    user = db.get(User, uid)
    return user if user and user.active else None


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = session_user(request, db)
    if not user:
        raise HTTPException(401, "ログインしてください")
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "管理者のみ操作できます")
    return user


# ---------- 認証 ----------
class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    username = body.username.strip()
    ip, ua = request_ip(request), request.headers.get("user-agent", "")[:255]
    user = db.scalar(select(User).where(User.username == username))
    if login_locked(db, username, ip):
        # ロック中は正しいパスワードでも通さない(ロック中かどうかで ID の有無が分からないよう、ID が無くても同じ扱い)
        db.add(AuthLog(user_id=user.id if user else None, username=username[:64], action="login_locked", ip=ip, user_agent=ua))
        db.commit()
        raise HTTPException(429, "ログインに続けて失敗したため、しばらくログインできません。15分ほど待ってからやり直してください")
    ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if not user or not user.active or not ok:
        db.add(AuthLog(user_id=user.id if user else None, username=username[:64], action="login_failed", ip=ip, user_agent=ua))
        db.commit()
        raise HTTPException(401, "IDまたはパスワードが違います")
    db.add(AuthLog(user_id=user.id, username=user.username, action="login", ip=ip, user_agent=ua))
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    request.session["last"] = time.time()
    return {"ok": True}


@app.get("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    user = session_user(request, db)
    if user:
        db.add(AuthLog(user_id=user.id, username=user.username, action="logout", ip=request_ip(request),
                       user_agent=request.headers.get("user-agent", "")[:255]))
        db.commit()
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return {"id": user.id, "name": user.display_name, "username": user.username,
            "role": user.role, "role_label": ROLES.get(user.role, ""), "is_admin": user.role in ADMIN_ROLES}


class PasswordIn(BaseModel):
    current: str
    new: str = Field(min_length=4, max_length=128)


@app.post("/api/me/password")
def change_my_password(body: PasswordIn, request: Request, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    if not verify_password(body.current, user.password_hash):
        raise HTTPException(400, "現在のパスワードが違います")
    user.password_hash = hash_password(body.new)
    db.add(AuthLog(user_id=user.id, username=user.username, action="password_change", ip=request_ip(request),
                   user_agent=request.headers.get("user-agent", "")[:255]))
    db.commit()
    return {"ok": True}


# ---------- 時間枠 ----------
def slot_labels(db: Session, meal: str) -> list[str]:
    return list(db.scalars(select(TimeSlot.label).where(TimeSlot.meal == meal).order_by(TimeSlot.sort)))


def check_meal(meal: str) -> str:
    if meal not in MEALS:
        raise HTTPException(404, "不明な区分です")
    return meal


@app.get("/api/slots/{meal}")
def get_slots(meal: str, _: User = Depends(current_user), db: Session = Depends(get_db)):
    return slot_labels(db, check_meal(meal))


class SlotsIn(BaseModel):
    slots: list[str] = Field(max_length=48)

    @field_validator("slots")
    @classmethod
    def valid(cls, v):
        v = [s.strip() for s in v if s.strip()]
        for s in v:
            if not TIME_RE.match(s):
                raise ValueError(f"時刻は HH:MM 形式で入力してください: {s}")
        return sorted(set(v))


@app.put("/api/slots/{meal}")
def put_slots(meal: str, body: SlotsIn, _: User = Depends(admin_user), db: Session = Depends(get_db)):
    check_meal(meal)
    for ts in db.scalars(select(TimeSlot).where(TimeSlot.meal == meal)):
        db.delete(ts)
    db.add_all(TimeSlot(meal=meal, label=l, sort=i) for i, l in enumerate(body.slots))
    db.commit()
    return body.slots


# ---------- 台帳 ----------
def norm_time(v: str | None) -> str | None:
    if v in (None, ""):
        return None
    if not TIME_RE.match(v):
        raise ValueError("時刻は HH:MM 形式で入力してください")
    return v


class ReservationIn(BaseModel):
    """編集用(日付・泊数は変更しない)"""
    model_config = ConfigDict(str_strip_whitespace=True)

    room: str = Field(min_length=1, max_length=32)
    guest_name: str = Field(default="", max_length=128)
    adults: int = Field(default=0, ge=0, le=INT_MAX)
    children: int = Field(default=0, ge=0, le=INT_MAX)
    infants: int = Field(default=0, ge=0, le=INT_MAX)
    adult_coupon: int = Field(default=0, ge=0, le=INT_MAX)
    free_adult: int = Field(default=0, ge=0, le=INT_MAX)
    free_child: int = Field(default=0, ge=0, le=INT_MAX)
    child_coupon: int = Field(default=0, ge=0, le=INT_MAX)
    outside: int = Field(default=0, ge=0, le=INT_MAX)
    outside_child: int = Field(default=0, ge=0, le=INT_MAX)
    vip: bool = False
    time_slot: str | None = None
    allergy: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=2000)
    grouped: bool = False           # グループ登録する
    group_with: int | None = None   # 紐づける相手の予約ID

    _time = field_validator("time_slot")(norm_time)


class ReservationCreateIn(ReservationIn):
    """登録用: date は管理表で表示中の日付。泊数分の日付に1件ずつ登録する"""
    date: date
    nights: int = Field(default=1, ge=1, le=30)


class TimeSlotIn(BaseModel):
    time_slot: str | None = None

    _time = field_validator("time_slot")(norm_time)


TRACKED = ("date", "nights", "night_no", "time_slot", "room", "guest_name", "adults", "children", "infants",
           "adult_coupon", "child_coupon", "free_adult", "free_child", "outside", "outside_child", "vip", "allergy", "note", "group_id", "entered_at")
GROUP_FIELDS = {"grouped", "group_with"}


def iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


def snapshot(r: Reservation) -> dict:
    return {f: (v.isoformat() if isinstance(v, (date, datetime)) else v)
            for f in TRACKED for v in [getattr(r, f)]}


def table_names(db: Session, rids) -> dict[int, list[str]]:
    """予約ID → アサインされたテーブル番号(番号順)"""
    rids = list(rids)
    out: dict[int, list[str]] = {}
    if not rids:
        return out
    for rid, name in db.execute(select(TableAssignment.reservation_id, LayoutItem.name)
                                .join(LayoutItem, LayoutItem.id == TableAssignment.table_id)
                                .where(TableAssignment.reservation_id.in_(rids))):
        out.setdefault(rid, []).append(name)
    for v in out.values():
        v.sort(key=natural_key)
    return out


def natural_key(s: str):
    """T2 < T10 のように数字部分を数として並べる"""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def res_out(db: Session, r: Reservation) -> dict:
    return to_dict(r, user_names(db), table_names(db, [r.id]).get(r.id, []))


def to_dict(r: Reservation, names: dict[int, str], tables: list[str] | None = None) -> dict:
    return {
        "id": r.id, "meal": r.meal, **snapshot(r), "tables": tables or [],
        "created_at": iso(r.created_at), "created_by": names.get(r.created_by, ""),
        "updated_at": iso(r.updated_at), "updated_by": names.get(r.updated_by, ""),
        "deleted": r.deleted_at is not None,
        "entered_by": names.get(r.entered_by, ""),
        "deleted_at": iso(r.deleted_at), "deleted_by": names.get(r.deleted_by, ""),
    }


def user_names(db: Session) -> dict[int, str]:
    return dict(db.execute(select(User.id, User.display_name)).all())


def get_reservation(db: Session, meal: str, rid: int, *, editable: bool = True) -> Reservation:
    r = db.get(Reservation, rid)
    if not r or r.meal != meal:
        raise HTTPException(404, "見つかりません")
    if editable and r.deleted_at is not None:
        raise HTTPException(400, "削除済みの予約は変更できません")
    return r


def record(db: Session, r: Reservation, user: User, action: str, changes: dict) -> None:
    """更新日時・更新者を記録し、履歴を1件追記する"""
    now = now_jst()
    r.updated_at, r.updated_by = now, user.id
    db.flush()
    db.add(ReservationHistory(reservation_id=r.id, action=action, changes=changes, changed_at=now,
                              changed_by=user.id))


def change(db: Session, r: Reservation, values: dict, user: User) -> None:
    """値を更新し、差分があれば履歴に残す(commit は呼び出し側)"""
    before = snapshot(r)
    for k, v in values.items():
        setattr(r, k, v)
    after = snapshot(r)
    diff = {f: [before[f], after[f]] for f in TRACKED if before[f] != after[f]}
    if diff:
        record(db, r, user, "update", diff)


# ---------- グループ ----------
def group_target(db: Session, meal: str, d: date, target_id: int | None, self_id: int | None) -> Reservation:
    t = db.get(Reservation, target_id) if target_id else None
    if not t or t.meal != meal or t.date != d or t.deleted_at is not None or t.id == self_id:
        raise HTTPException(400, "紐づける予約を選んでください")
    return t


def ensure_group(db: Session, t: Reservation, user: User) -> str:
    """相手がまだグループでなければ新しいグループにする"""
    if not t.group_id:
        change(db, t, {"group_id": uuid.uuid4().hex}, user)
    return t.group_id


def shrink_group(db: Session, group_id: str | None, user: User) -> None:
    """抜けた結果1件だけ残ったグループは解消する"""
    if not group_id:
        return
    db.flush()
    rest = list(db.scalars(select(Reservation).where(Reservation.group_id == group_id,
                                                     Reservation.deleted_at.is_(None))))
    if len(rest) == 1:
        change(db, rest[0], {"group_id": None}, user)


@app.get("/api/{meal}/reservations")
def list_reservations(meal: str, d: date, include_deleted: bool = False, _: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    check_meal(meal)
    q = select(Reservation).where(Reservation.meal == meal, Reservation.date == d)
    if not include_deleted:
        q = q.where(Reservation.deleted_at.is_(None))
    names = user_names(db)
    rows = list(db.scalars(q.order_by(Reservation.room, Reservation.id)))
    tables = table_names(db, (r.id for r in rows))
    return [to_dict(r, names, tables.get(r.id)) for r in rows]


@app.post("/api/{meal}/reservations")
def create_reservation(meal: str, body: ReservationCreateIn, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    check_meal(meal)
    now = now_jst()
    values = body.model_dump(exclude={"date", "nights"} | GROUP_FIELDS)
    stay_id = uuid.uuid4().hex if body.nights > 1 else None
    target = group_target(db, meal, body.date, body.group_with, None) if body.grouped else None
    created = []
    for i in range(body.nights):
        d = body.date + timedelta(days=i)
        # 連泊時は、相手の同じ日の予約(相手も連泊なら)と紐づける
        mate = target if i == 0 or not target else (
            db.scalar(select(Reservation).where(Reservation.stay_id == target.stay_id, Reservation.date == d,
                                                Reservation.deleted_at.is_(None))) if target.stay_id else None)
        group_id = ensure_group(db, mate, user) if mate else None
        r = Reservation(meal=meal, date=d, nights=body.nights, night_no=i + 1,
                        stay_id=stay_id, group_id=group_id, **values,
                        created_at=now, created_by=user.id, updated_at=now, updated_by=user.id)
        db.add(r)
        db.flush()
        record(db, r, user, "create", {f: [None, v] for f, v in snapshot(r).items()})
        created.append(r)
    db.commit()
    names = user_names(db)
    return [to_dict(r, names) for r in created]


@app.put("/api/{meal}/reservations/{rid}")
def update_reservation(meal: str, rid: int, body: ReservationIn, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    r = get_reservation(db, check_meal(meal), rid)
    values = body.model_dump(exclude=GROUP_FIELDS)
    old_group = r.group_id
    if not body.grouped:
        values["group_id"] = None
    else:
        t = group_target(db, meal, r.date, body.group_with, r.id)
        if not (r.group_id and t.group_id == r.group_id):
            values["group_id"] = ensure_group(db, t, user)
    change(db, r, values, user)
    if old_group and old_group != r.group_id:
        shrink_group(db, old_group, user)
    db.commit()
    return res_out(db, r)


@app.patch("/api/{meal}/reservations/{rid}/time")
def set_time(meal: str, rid: int, body: TimeSlotIn, user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    r = get_reservation(db, check_meal(meal), rid)
    change(db, r, {"time_slot": body.time_slot}, user)
    db.commit()
    return res_out(db, r)


class EnteredIn(BaseModel):
    entered: bool


@app.patch("/api/{meal}/reservations/{rid}/entered")
def set_entered(meal: str, rid: int, body: EnteredIn, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """ステータス(入場済)の切り替え。レストランと最上位ロールのみ"""
    if user.role not in ENTRY_ROLES:
        raise HTTPException(403, "入場済の操作はレストランのみ可能です")
    r = get_reservation(db, check_meal(meal), rid)
    if body.entered != (r.entered_at is not None):
        change(db, r, {"entered_at": now_jst() if body.entered else None,
                       "entered_by": user.id if body.entered else None}, user)
        db.commit()
    return res_out(db, r)


@app.delete("/api/{meal}/reservations/{rid}")
def delete_reservation(meal: str, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """論理削除: データは残し、削除日時・削除者を記録する"""
    r = get_reservation(db, check_meal(meal), rid)
    r.deleted_at, r.deleted_by = now_jst(), user.id
    record(db, r, user, "delete", {})
    db.commit()
    return res_out(db, r)


@app.post("/api/{meal}/reservations/{rid}/restore")
def restore_reservation(meal: str, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = get_reservation(db, check_meal(meal), rid, editable=False)
    if r.deleted_at is None:
        raise HTTPException(400, "削除されていない予約です")
    r.deleted_at, r.deleted_by = None, None
    record(db, r, user, "restore", {})
    db.commit()
    return res_out(db, r)


@app.get("/api/{meal}/reservations/{rid}/history")
def reservation_history(meal: str, rid: int, _: User = Depends(current_user), db: Session = Depends(get_db)):
    get_reservation(db, check_meal(meal), rid, editable=False)
    names = user_names(db)
    rows = db.scalars(select(ReservationHistory).where(ReservationHistory.reservation_id == rid)
                      .order_by(ReservationHistory.id.desc()))
    return [{"action": h.action, "changes": h.changes, "changed_at": iso(h.changed_at),
             "changed_by": names.get(h.changed_by, "")} for h in rows]


# ---------- ユーザー管理 ----------
def user_dict(u: User) -> dict:
    return {"id": u.id, "username": u.username, "display_name": u.display_name,
            "role": u.role, "active": u.active}


Role = Literal["developer", "admin", "front", "restaurant"]


def set_role(u: User, role: str) -> None:
    u.role, u.is_admin = role, role in ADMIN_ROLES


def check_role_change(me_: User, target_role: str | None, target: User | None = None) -> None:
    """最上位ロールのアカウントを作る・編集する・最上位ロールにするのは最上位ロールのみ"""
    if me_.role == "developer":
        return
    if target_role == "developer" or (target and target.role == "developer"):
        raise HTTPException(403, f"{ROLES['developer']} のアカウントは {ROLES['developer']} のみ操作できます")


class UserCreateIn(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{2,64}$")
    display_name: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=4, max_length=128)
    role: Role = "front"


class UserUpdateIn(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    password: str | None = Field(default=None, min_length=4, max_length=128)
    role: Role | None = None
    active: bool | None = None


@app.get("/api/users")
def list_users(_: User = Depends(admin_user), db: Session = Depends(get_db)):
    return [user_dict(u) for u in db.scalars(select(User).order_by(User.id))]


@app.post("/api/users")
def create_user(body: UserCreateIn, me_: User = Depends(admin_user), db: Session = Depends(get_db)):
    check_role_change(me_, body.role)
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(400, "そのログインIDは既に使われています")
    u = User(username=body.username, display_name=body.display_name.strip(),
             password_hash=hash_password(body.password))
    set_role(u, body.role)
    db.add(u)
    db.commit()
    return user_dict(u)


@app.put("/api/users/{uid}")
def update_user(uid: int, body: UserUpdateIn, me_: User = Depends(admin_user), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404, "見つかりません")
    check_role_change(me_, body.role, u)
    if u.id == me_.id and ((body.role and body.role != me_.role) or body.active is False):
        raise HTTPException(400, "自分自身のロール変更・無効化はできません")
    if body.display_name is not None:
        u.display_name = body.display_name.strip()
    if body.password is not None:
        u.password_hash = hash_password(body.password)
    if body.role is not None:
        set_role(u, body.role)
    if body.active is not None:
        u.active = body.active
    db.commit()
    return user_dict(u)


# ---------- 集計 ----------
MEAL_LABELS = {"dinner": "夕食", "breakfast": "朝食"}
WEEKDAYS = "月火水木金土日"
# (キー, 見出し) — 画面と Excel の列順
SUMMARY_COLS = [
    ("groups", "組数"), ("adults", "大人"), ("children", "子供"), ("infants", "幼児"), ("total", "計"),
    ("adult_coupon", "大人クーポン(食事付)"), ("child_coupon", "子供クーポン(食事付)"),
    ("free_adult", "フリー大人(生打ち)"), ("free_child", "フリー子供(生打ち)"),
    ("outside", "外来大人"), ("outside_child", "外来子供"),
    ("entered", "入場済(組)"), ("vip", "VIP(組)"),
]
VIP_GUESTS_LABEL = "VIPのお客様"  # 数値列の後ろに置く文字列の列
SUMMED = ("adults", "children", "infants", "adult_coupon", "child_coupon", "free_adult", "free_child", "outside",
          "outside_child")


def summarize(db: Session, meal: str, start: date, end: date) -> dict:
    if end < start:
        raise HTTPException(400, "終了日は開始日以降にしてください")
    if (end - start).days > 366:
        raise HTTPException(400, "期間は1年以内にしてください")
    days = {start + timedelta(days=i): dict.fromkeys((k for k, _ in SUMMARY_COLS), 0)
            for i in range((end - start).days + 1)}
    rows = db.scalars(select(Reservation).where(
        Reservation.meal == meal, Reservation.date >= start, Reservation.date <= end,
        Reservation.deleted_at.is_(None)))  # 削除済みは集計しない
    vips = {d: [] for d in days}
    for r in rows:
        a = days[r.date]
        if r.vip:
            a["vip"] += 1
            vips[r.date].append(r)
        a["groups"] += 1
        for k in SUMMED:
            a[k] += getattr(r, k)
        a["total"] += r.adults + r.children + r.infants
        a["entered"] += r.entered_at is not None
    # VIPのお客様: 時間順(未定は最後)、同じ時間なら部屋番号の数値順
    room_key = lambda room: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", room)]
    vip_names = {d: "、".join(f"★{r.room} {r.guest_name}".strip() for r in
                             sorted(v, key=lambda r: (r.time_slot or "99:99", room_key(r.room))))
                 for d, v in vips.items()}
    total = {k: sum(a[k] for a in days.values()) for k, _ in SUMMARY_COLS}
    return {
        "meal": meal, "start": start.isoformat(), "end": end.isoformat(),
        "columns": [{"key": k, "label": l} for k, l in SUMMARY_COLS],
        "vip_label": VIP_GUESTS_LABEL,
        "days": [{"date": d.isoformat(), "weekday": WEEKDAYS[d.weekday()], **a, "vip_guests": vip_names[d]}
                 for d, a in days.items()],
        "total": total,
    }


@app.get("/api/{meal}/summary")
def meal_summary(meal: str, start: date, end: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    return summarize(db, check_meal(meal), start, end)


@app.get("/api/{meal}/summary.xlsx")
def meal_summary_xlsx(meal: str, start: date, end: date, _: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    data = summarize(db, check_meal(meal), start, end)
    title = f"{MEAL_LABELS[meal]}集計"
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append([f"{title}　{start:%Y/%m/%d}〜{end:%Y/%m/%d}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"出力日時 {now_jst():%Y/%m/%d %H:%M}(削除済みの予約は除く)"])
    ws["A2"].font = Font(size=9, color="777777")
    ws.append([])
    head = ["日付", "曜日"] + [l for _, l in SUMMARY_COLS] + [VIP_GUESTS_LABEL]
    ws.append(head)
    thin = Side(style="thin", color="BBBBBB")
    border = Border(top=thin, bottom=thin, left=thin, right=thin)
    for c in ws[4]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="E6F1FB")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = border
    # 合計行は見出しの直後(5行目)
    ws.append(["合計", ""] + [data["total"][k] for k, _ in SUMMARY_COLS] + [""])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="F2F2F2")
        c.border = Border(top=thin, left=thin, right=thin, bottom=Side(style="medium", color="8FA9C4"))
    for d in data["days"]:
        ws.append([date.fromisoformat(d["date"]), d["weekday"]] + [d[k] for k, _ in SUMMARY_COLS] + [d["vip_guests"]])
        row = ws[ws.max_row]
        row[0].number_format = "yyyy/mm/dd"
        color = {"土": "185FA5", "日": "C0392B"}.get(d["weekday"])
        for c in row:
            c.border = border
            if color and c.column <= 2:
                c.font = Font(color=color)
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 5
    for i in range(3, len(head) + 1):
        ws.column_dimensions[ws.cell(row=4, column=i).column_letter].width = 11
    vip_col = ws.cell(row=4, column=len(head)).column_letter
    ws.column_dimensions[vip_col].width = 40
    for c in ws[vip_col][4:]:
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[4].height = 32
    ws.freeze_panes = "C6"  # 見出しと合計行を固定
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "4:5"  # 印刷時は各ページに見出しと合計行

    buf = BytesIO()
    wb.save(buf)
    fname = f"{title}_{start:%Y%m%d}-{end:%Y%m%d}.xlsx"
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


# ---------- 設定値(店舗マスタ) ----------
SETTING_DEFAULTS = {"dinner_stay_minutes": "120"}  # 夕食の滞在時間(分): テーブルの重なりの判定に使う


def get_setting(db: Session, key: str) -> str:
    row = db.get(Setting, key)
    return row.value if row else SETTING_DEFAULTS.get(key, "")


def stay_minutes(db: Session, meal: str) -> int:
    try:
        return max(15, int(get_setting(db, f"{meal}_stay_minutes") or 120))
    except ValueError:
        return 120


@app.get("/api/settings")
def get_settings(_: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"dinner_stay_minutes": stay_minutes(db, "dinner")}


class SettingsIn(BaseModel):
    dinner_stay_minutes: int = Field(ge=15, le=600)


@app.put("/api/settings")
def put_settings(body: SettingsIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    old = stay_minutes(db, "dinner")
    row = db.get(Setting, "dinner_stay_minutes") or Setting(key="dinner_stay_minutes")
    row.value = str(body.dinner_stay_minutes)
    db.merge(row)
    if old != body.dinner_stay_minutes:  # 操作ログ(店舗マスタ)に残す
        db.add(PriceLog(user_id=user.id, meal="dinner", item="stay_minutes", old_price=old,
                        new_price=body.dinner_stay_minutes, effective_from=now_jst().date()))
    db.commit()
    return get_settings(user, db)


# ---------- レイアウト(見取り図) ----------
LAYOUT_W, LAYOUT_H = 3000, 2000  # 見取り図の大きさ(画面の単位)


def layout_dict(it: LayoutItem) -> dict:
    return {"id": it.id, "kind": it.kind, "shape": it.shape, "name": it.name, "seats": it.seats,
            "x": it.x, "y": it.y, "w": it.w, "h": it.h}


@app.get("/api/layout/{meal}")
def get_layout(meal: str, _: User = Depends(current_user), db: Session = Depends(get_db)):
    check_meal(meal)
    items = db.scalars(select(LayoutItem).where(LayoutItem.meal == meal, LayoutItem.deleted_at.is_(None))
                       .order_by(LayoutItem.id))
    return {"width": LAYOUT_W, "height": LAYOUT_H, "items": [layout_dict(i) for i in items],
            "default_sizes": default_sizes(db, meal)}


# テーブルを追加するときの大きさ(形ごと)。店舗の設定として保存する
DEFAULT_SIZES = {"round": [80, 80], "square": [80, 80], "rect": [160, 80]}


def default_sizes(db: Session, meal: str) -> dict:
    import json
    sizes = {k: list(v) for k, v in DEFAULT_SIZES.items()}
    try:
        saved = json.loads(get_setting(db, f"{meal}_table_sizes") or "{}")
        for k, v in saved.items():
            if k in sizes and isinstance(v, list) and len(v) == 2:
                sizes[k] = [int(v[0]), int(v[1])]
    except (ValueError, TypeError):
        pass
    return sizes


class SizeIn(BaseModel):
    w: int = Field(ge=20, le=1000, multiple_of=20)
    h: int = Field(ge=20, le=1000, multiple_of=20)


class SizesIn(BaseModel):
    round: SizeIn
    square: SizeIn
    rect: SizeIn


@app.put("/api/layout/{meal}/default-sizes")
def put_default_sizes(meal: str, body: SizesIn, _: User = Depends(admin_user), db: Session = Depends(get_db)):
    import json
    check_meal(meal)
    body.round.h = body.round.w  # 丸は幅=高さ(直径)
    key = f"{meal}_table_sizes"
    row = db.get(Setting, key) or Setting(key=key)
    row.value = json.dumps({k: [getattr(body, k).w, getattr(body, k).h] for k in DEFAULT_SIZES})
    db.merge(row)
    db.commit()
    return default_sizes(db, meal)


class LayoutItemIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: int | None = None
    kind: Literal["table", "marker"]
    shape: Literal["round", "square", "rect", "label"] = "square"
    name: str = Field(default="", max_length=32)
    seats: int = Field(default=0, ge=0, le=999)
    x: int = Field(ge=0, le=LAYOUT_W)
    y: int = Field(ge=0, le=LAYOUT_H)
    w: int = Field(ge=10, le=LAYOUT_W)
    h: int = Field(ge=10, le=LAYOUT_H)


class LayoutIn(BaseModel):
    items: list[LayoutItemIn] = Field(max_length=2000)


@app.get("/api/layout/{meal}/usage")
def layout_usage(meal: str, _: User = Depends(admin_user), db: Session = Depends(get_db)):
    """テーブルごとの今日以降のアサイン件数(レイアウト編集で削除するときの確認用)"""
    check_meal(meal)
    today = now_jst().date()
    rows = db.execute(select(TableAssignment.table_id, func.count())
                      .join(Reservation, Reservation.id == TableAssignment.reservation_id)
                      .where(Reservation.date >= today, Reservation.deleted_at.is_(None))
                      .group_by(TableAssignment.table_id))
    return {str(tid): n for tid, n in rows}


@app.put("/api/layout/{meal}")
def put_layout(meal: str, body: LayoutIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """見取り図をまるごと保存。無くなったテーブルは論理削除し、今日以降のアサインを解除する"""
    check_meal(meal)
    names = [i.name for i in body.items if i.kind == "table"]
    if any(not n for n in names):
        raise HTTPException(400, "テーブル番号が空のテーブルがあります")
    dup = sorted({n for n in names if names.count(n) > 1}, key=natural_key)
    if dup:
        raise HTTPException(400, f"テーブル番号が重複しています: {'、'.join(dup)}")
    current = {i.id: i for i in db.scalars(select(LayoutItem).where(LayoutItem.meal == meal,
                                                                   LayoutItem.deleted_at.is_(None)))}
    keep = set()
    for it in body.items:
        values = it.model_dump(exclude={"id"})
        if it.kind == "marker":
            values.update(shape="label", seats=0)
        row = current.get(it.id) if it.id else None
        if row:
            for k, v in values.items():
                setattr(row, k, v)
            keep.add(row.id)
        else:
            db.add(LayoutItem(meal=meal, **values))
    today = now_jst().date()
    removed = 0
    for rid_, row in current.items():
        if rid_ in keep:
            continue
        row.deleted_at = now_jst()
        # 今日以降のアサインは解除(過去のものは記録として残す)
        for a, r in db.execute(select(TableAssignment, Reservation)
                               .join(Reservation, Reservation.id == TableAssignment.reservation_id)
                               .where(TableAssignment.table_id == row.id, Reservation.date >= today)).all():
            before = ", ".join(table_names(db, [r.id]).get(r.id, []))
            db.delete(a)
            db.flush()
            after = ", ".join(table_names(db, [r.id]).get(r.id, []))
            record(db, r, user, "update", {"tables": [before, after]})
            removed += 1
    db.commit()
    return {**get_layout(meal, user, db), "unassigned": removed}


# ---------- テーブルアサイン ----------
def slot_minutes(t: str | None) -> int | None:
    if not t:
        return None
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def slot_usage(db: Session, meal: str, d: date) -> dict:
    """その日の時間帯ごとの上限卓数と使用卓数。
    使用卓数はその時間帯に入る予約の合計で、アサイン済みは実際の卓数、未アサインは1組1卓と数える(時間未定は含めない)"""
    limits = dict(db.execute(select(SlotLimit.time_slot, SlotLimit.max_tables)
                             .where(SlotLimit.meal == meal, SlotLimit.date == d)).all())
    # 削除済みのテーブルへの過去のアサインは数えない
    tables = (select(TableAssignment.reservation_id, func.count().label("n"))
              .join(LayoutItem, LayoutItem.id == TableAssignment.table_id)
              .where(LayoutItem.deleted_at.is_(None))
              .group_by(TableAssignment.reservation_id).subquery())
    used: dict[str, int] = {}
    for slot, n in db.execute(select(Reservation.time_slot, tables.c.n)
                              .outerjoin(tables, tables.c.reservation_id == Reservation.id)
                              .where(Reservation.meal == meal, Reservation.date == d,
                                     Reservation.deleted_at.is_(None), Reservation.time_slot.is_not(None))):
        used[slot] = used.get(slot, 0) + (n or 1)
    return {"limits": limits, "used": used}


@app.get("/api/{meal}/slot-limits")
def get_slot_limits(meal: str, d: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    return slot_usage(db, check_meal(meal), d)


class SlotLimitsIn(BaseModel):
    """変更する時間帯だけを送る。None = 上限なしに戻す"""
    date: date
    limits: dict[str, Annotated[int, Field(ge=0, le=999)] | None]

    @field_validator("limits")
    @classmethod
    def valid(cls, v):
        for s in v:
            if not TIME_RE.match(s):
                raise ValueError(f"時刻は HH:MM 形式で入力してください: {s}")
        return v


@app.put("/api/{meal}/slot-limits")
def put_slot_limits(meal: str, body: SlotLimitsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_meal(meal)
    for slot, n in body.limits.items():
        row = db.get(SlotLimit, (meal, body.date, slot))
        if n is None:
            if row:
                db.delete(row)
        elif row:
            row.max_tables, row.updated_at, row.updated_by = n, now_jst(), user.id
        else:
            db.add(SlotLimit(meal=meal, date=body.date, time_slot=slot, max_tables=n, updated_by=user.id))
    db.commit()
    return slot_usage(db, meal, body.date)


@app.get("/api/{meal}/assign")
def assign_state(meal: str, d: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    """その日のアサインの状態: 予約(削除済みを除く)・アサイン・滞在時間"""
    check_meal(meal)
    rows = list(db.scalars(select(Reservation).where(Reservation.meal == meal, Reservation.date == d,
                                                     Reservation.deleted_at.is_(None))))
    ids = [r.id for r in rows]
    assigns = list(db.scalars(select(TableAssignment).where(TableAssignment.reservation_id.in_(ids)))) if ids else []
    names = user_names(db)
    tables = table_names(db, ids)
    return {
        "date": d.isoformat(), "stay_minutes": stay_minutes(db, meal), "slots": slot_labels(db, meal),
        "reservations": [to_dict(r, names, tables.get(r.id)) for r in rows],
        "assignments": [{"reservation_id": a.reservation_id, "table_id": a.table_id} for a in assigns],
        **slot_usage(db, meal, d),
    }


class AssignIn(BaseModel):
    table_id: int


def table_conflict(db: Session, r: Reservation, table_id: int) -> Reservation | None:
    """同じ日に、そのテーブルを滞在時間が重なる別の予約が使っていれば返す"""
    stay = stay_minutes(db, r.meal)
    start = slot_minutes(r.time_slot)
    for other in db.scalars(select(Reservation).join(TableAssignment, TableAssignment.reservation_id == Reservation.id)
                            .where(TableAssignment.table_id == table_id, Reservation.date == r.date,
                                   Reservation.meal == r.meal, Reservation.id != r.id,
                                   Reservation.deleted_at.is_(None))):
        o = slot_minutes(other.time_slot)
        if o is not None and start < o + stay and o < start + stay:
            return other
    return None


@app.post("/api/{meal}/reservations/{rid}/tables")
def assign_table(meal: str, rid: int, body: AssignIn, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    r = get_reservation(db, check_meal(meal), rid)
    if not r.time_slot:
        raise HTTPException(400, "時間が未定の予約はアサインできません。先に時間を決めてください")
    t = db.get(LayoutItem, body.table_id)
    if not t or t.meal != meal or t.kind != "table" or t.deleted_at is not None:
        raise HTTPException(404, "テーブルが見つかりません")
    if db.scalar(select(TableAssignment).where(TableAssignment.reservation_id == rid,
                                               TableAssignment.table_id == t.id)):
        return res_out(db, r)
    other = table_conflict(db, r, t.id)
    if other:
        raise HTTPException(409, f"{t.name} は {other.time_slot} の {other.room} {other.guest_name} 様が使用中です"
                                 f"(滞在時間 {stay_minutes(db, meal)}分)")
    before = ", ".join(table_names(db, [r.id]).get(r.id, []))
    db.add(TableAssignment(reservation_id=r.id, table_id=t.id, created_by=user.id))
    db.flush()
    after = ", ".join(table_names(db, [r.id]).get(r.id, []))
    record(db, r, user, "update", {"tables": [before, after]})
    db.commit()
    return res_out(db, r)


@app.delete("/api/{meal}/reservations/{rid}/tables/{table_id}")
def unassign_table(meal: str, rid: int, table_id: int, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    r = get_reservation(db, check_meal(meal), rid)
    a = db.scalar(select(TableAssignment).where(TableAssignment.reservation_id == rid,
                                                TableAssignment.table_id == table_id))
    if a:
        before = ", ".join(table_names(db, [r.id]).get(r.id, []))
        db.delete(a)
        db.flush()
        after = ", ".join(table_names(db, [r.id]).get(r.id, []))
        record(db, r, user, "update", {"tables": [before, after]})
        db.commit()
    return res_out(db, r)


# ---------- 店舗マスタ(単価) ----------
# 単価を設定する項目(画面・帳票の並び順)
PRICE_ITEMS = [
    ("adults", "大人"), ("children", "子供"), ("infants", "幼児"),
    ("adult_coupon", "大人クーポン(食事付)"), ("child_coupon", "子供クーポン(食事付)"),
    ("free_adult", "フリー大人(生打ち)"), ("free_child", "フリー子供(生打ち)"),
    ("outside", "外来大人"), ("outside_child", "外来子供"),
]
PRICE_KEYS = [k for k, _ in PRICE_ITEMS]


def prices_on(db: Session, meal: str, d: date) -> dict[str, int]:
    """その日に有効な単価(未設定は0円)"""
    rows = db.scalars(select(UnitPrice).where(UnitPrice.meal == meal, UnitPrice.effective_from <= d)
                      .order_by(UnitPrice.effective_from, UnitPrice.id))
    prices = dict.fromkeys(PRICE_KEYS, 0)
    for p in rows:  # 適用開始日の古い順に上書き → 最新が残る
        if p.item in prices:
            prices[p.item] = p.price
    return prices


@app.get("/api/prices")
def get_prices(_: User = Depends(admin_user), db: Session = Depends(get_db)):
    today = now_jst().date()
    names = user_names(db)
    labels = dict(PRICE_ITEMS)
    out = {"items": [{"key": k, "label": l} for k, l in PRICE_ITEMS], "today": today.isoformat(), "meals": {}}
    for meal in MEALS:
        hist = db.scalars(select(UnitPrice).where(UnitPrice.meal == meal)
                          .order_by(UnitPrice.effective_from.desc(), UnitPrice.id.desc()))
        upcoming = {}
        for p in db.scalars(select(UnitPrice).where(UnitPrice.meal == meal, UnitPrice.effective_from > today)
                            .order_by(UnitPrice.effective_from)):
            upcoming.setdefault(p.item, {"price": p.price, "from": p.effective_from.isoformat()})
        out["meals"][meal] = {
            "current": prices_on(db, meal, today),
            "upcoming": upcoming,  # 今日より後に適用される予定の単価(項目ごとに直近のもの)
            "history": [{"id": p.id, "item": p.item, "label": labels.get(p.item, p.item), "price": p.price,
                         "from": p.effective_from.isoformat(), "at": iso(p.created_at),
                         "by": names.get(p.created_by, "")} for p in hist],
        }
    return out


class PricesIn(BaseModel):
    meal: str
    effective_from: date
    prices: dict[str, int]

    @field_validator("prices")
    @classmethod
    def valid(cls, v):
        for k, p in v.items():
            if k not in PRICE_KEYS:
                raise ValueError(f"不明な項目です: {k}")
            if not 0 <= p <= INT_MAX:
                raise ValueError("単価は0円以上で入力してください")
        return v


@app.put("/api/prices")
def put_prices(body: PricesIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """適用開始日つきで単価を登録。その日に有効な単価から変わる項目だけ記録する(同じ適用開始日なら上書き)"""
    check_meal(body.meal)
    before = prices_on(db, body.meal, body.effective_from)
    changed = 0
    for item, price in body.prices.items():
        same_day = db.scalar(select(UnitPrice).where(UnitPrice.meal == body.meal, UnitPrice.item == item,
                                                     UnitPrice.effective_from == body.effective_from))
        old = same_day.price if same_day else before[item]
        if old == price:
            continue
        if same_day:
            same_day.price, same_day.created_by, same_day.created_at = price, user.id, now_jst()
        else:
            db.add(UnitPrice(meal=body.meal, item=item, price=price, effective_from=body.effective_from,
                             created_by=user.id))
        db.add(PriceLog(user_id=user.id, meal=body.meal, item=item, old_price=old, new_price=price,
                        effective_from=body.effective_from))
        changed += 1
    db.commit()
    return {"changed": changed}


# ---------- 帳票(1日分の詳細) ----------
def report_data(db: Session, meal: str, d: date) -> dict:
    prices = prices_on(db, meal, d)
    rows = list(db.scalars(select(Reservation).where(
        Reservation.meal == meal, Reservation.date == d, Reservation.deleted_at.is_(None))))  # 削除済みは除く
    room_key = lambda room: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", room)]
    rows.sort(key=lambda r: (r.time_slot or "99:99", room_key(r.room)))
    counts = {k: sum(getattr(r, k) for r in rows) for k in PRICE_KEYS}
    items = [{"key": k, "label": l, "count": counts[k], "price": prices[k], "amount": counts[k] * prices[k]}
             for k, l in PRICE_ITEMS]
    tables = table_names(db, (r.id for r in rows))
    details = [{
        "id": r.id, "time_slot": r.time_slot, "room": r.room, "guest_name": r.guest_name, "vip": r.vip,
        "tables": tables.get(r.id, []),
        "nights": r.nights, "night_no": r.night_no, "entered": r.entered_at is not None,
        **{k: getattr(r, k) for k in PRICE_KEYS},
        "amount": sum(getattr(r, k) * prices[k] for k in PRICE_KEYS),
        "allergy": r.allergy, "note": r.note,
    } for r in rows]
    return {
        "meal": meal, "date": d.isoformat(), "weekday": WEEKDAYS[d.weekday()],
        "items": items, "rows": details,
        "total": {"amount": sum(i["amount"] for i in items), "groups": len(rows),
                  **counts},
    }


@app.get("/api/{meal}/report")
def meal_report(meal: str, d: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    return report_data(db, check_meal(meal), d)


@app.get("/api/{meal}/report.xlsx")
def meal_report_xlsx(meal: str, d: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    data = report_data(db, check_meal(meal), d)
    title = f"{MEAL_LABELS[meal]}帳票"
    wb = Workbook()
    ws = wb.active
    ws.title = title
    thin = Side(style="thin", color="BBBBBB")
    border = Border(top=thin, bottom=thin, left=thin, right=thin)
    head_fill = PatternFill("solid", fgColor="E6F1FB")
    total_fill = PatternFill("solid", fgColor="F2F2F2")
    yen = '#,##0'

    def add_row(values, fill=None, bold=False):
        """1行追加し、値を入れた列だけに罫線・塗り・太字を付ける"""
        ws.append(values)
        for c in ws[ws.max_row][:len(values)]:
            c.border = border
            if fill:
                c.fill = fill
            if bold:
                c.font = Font(bold=True)

    ws.append([f"{title}　{d:%Y/%m/%d}({data['weekday']})"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"出力日時 {now_jst():%Y/%m/%d %H:%M}(削除済みの予約は除く。単価はこの日に有効なもの)"])
    ws["A2"].font = Font(size=9, color="777777")
    ws.append([])
    ws.append(["■ 項目別集計"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
    add_row(["項目", "人数", "単価", "金額"], head_fill, True)
    for it in data["items"]:
        add_row([it["label"], it["count"], it["price"], it["amount"]])
        ws.cell(row=ws.max_row, column=3).number_format = yen
        ws.cell(row=ws.max_row, column=4).number_format = yen
    add_row(["合計", "", "", data["total"]["amount"]], total_fill, True)  # 人数は大人と内訳で重なるため合計しない
    ws.cell(row=ws.max_row, column=4).number_format = yen

    ws.append([])
    ws.append(["■ 予約明細"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
    labels = [l for _, l in PRICE_ITEMS]
    has_tables = meal == "dinner"  # テーブルアサインは夕食だけ
    add_row(["時間", "部屋", "代表者名", "VIP", *labels, "金額", "アレルギー", "備考"] + (["テーブル"] if has_tables else []),
            head_fill, True)
    head_row = ws.max_row
    for c in ws[head_row]:
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for r in data["rows"]:
        add_row([r["time_slot"] or "未定", r["room"], r["guest_name"], "★" if r["vip"] else "",
                 *[r[k] for k in PRICE_KEYS], r["amount"], r["allergy"], r["note"]]
                + ([", ".join(r["tables"])] if has_tables else []))
        ws.cell(row=ws.max_row, column=4 + len(PRICE_KEYS) + 1).number_format = yen
    add_row(["合計", "", f"{data['total']['groups']}組", "", *[data["total"][k] for k in PRICE_KEYS],
             data["total"]["amount"], "", ""], total_fill, True)
    ws.cell(row=ws.max_row, column=4 + len(PRICE_KEYS) + 1).number_format = yen

    widths = {"A": 22, "B": 9, "C": 18, "D": 5}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    for i in range(5, 5 + len(PRICE_KEYS)):
        ws.column_dimensions[ws.cell(row=head_row, column=i).column_letter].width = 10
    amount_col = ws.cell(row=head_row, column=5 + len(PRICE_KEYS)).column_letter
    ws.column_dimensions[amount_col].width = 12
    ws.row_dimensions[head_row].height = 32
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    buf = BytesIO()
    wb.save(buf)
    fname = f"{title}_{d:%Y%m%d}.xlsx"
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


# ---------- 操作ログ ----------
FIELD_LABELS = {
    "date": "日付", "nights": "泊数", "night_no": "何泊目", "time_slot": "時間", "room": "部屋",
    "guest_name": "代表者名", "adults": "大人", "children": "子供", "infants": "幼児",
    "adult_coupon": "大人クーポン(食事付)", "free_adult": "フリー大人(生打ち)",
    "child_coupon": "子供クーポン(食事付)", "free_child": "フリー子供(生打ち)", "outside": "外来大人", "outside_child": "外来子供", "vip": "VIP",
    "allergy": "アレルギー", "note": "備考", "group_id": "グループ", "entered_at": "ステータス",
    "tables": "テーブル",
}
GOLF_ACTIONS = {"create": "登録", "update": "変更", "delete": "削除", "vehicle": "車両", "import": "取り込み"}
RES_ACTIONS = {"create": "登録", "update": "変更", "delete": "削除", "restore": "復元"}
AUTH_ACTIONS = {"login": "ログイン", "login_failed": "ログイン失敗", "logout": "ログアウト",
                "password_change": "パスワード変更", "login_locked": "ロック中のログイン",
                "mobile_blocked": "スマホからのログイン", "origin_blocked": "他サイトからの送信"}
SECURITY_DETAIL = {"login_locked": "続けて失敗したため拒否", "mobile_blocked": "スマートフォンのため拒否",
                   "origin_blocked": "他のサイトから送られた操作のため拒否"}
LOG_MAX_DAYS = 93


def fmt_value(field: str, v) -> str:
    if field == "time_slot":
        return v or "未定"
    if field in ("group_id", "vip"):
        return "あり" if v else "なし"
    if field == "entered_at":
        return "入場済" if v else "空白"
    if field == "tables":
        return v or "なし"
    return "(空欄)" if v in (None, "") else str(v)


def change_detail(action: str, changes: dict) -> str:
    if action == "create":  # 登録時は入力された項目だけ
        return "、".join(f"{FIELD_LABELS.get(f, f)} {fmt_value(f, b)}" for f, (_, b) in changes.items()
                        if b not in (None, "", 0) and f not in ("date", "nights", "night_no", "room", "guest_name"))
    return "、".join(f"{FIELD_LABELS.get(f, f)}: {fmt_value(f, a)} → {fmt_value(f, b)}" for f, (a, b) in changes.items())


@app.get("/api/logs")
def operation_logs(start: date, end: date, me_: User = Depends(current_user), db: Session = Depends(get_db)):
    """予約・ログインの操作を新しい順にまとめて返す"""
    if end < start:
        raise HTTPException(400, "終了日は開始日以降にしてください")
    if (end - start).days >= LOG_MAX_DAYS:
        raise HTTPException(400, f"期間は{LOG_MAX_DAYS}日以内にしてください")
    t0 = datetime.combine(start, datetime.min.time())
    t1 = datetime.combine(end + timedelta(days=1), datetime.min.time())
    users = {u.id: u for u in db.scalars(select(User))}

    def who(uid, fallback=""):
        u = users.get(uid)
        return {"user": u.display_name if u else fallback, "role": u.role if u else "",
                "role_label": ROLES.get(u.role, "") if u else ""}

    logs = []
    # 予約
    for h, r in db.execute(select(ReservationHistory, Reservation)
                           .join(Reservation, Reservation.id == ReservationHistory.reservation_id)
                           .where(ReservationHistory.changed_at >= t0, ReservationHistory.changed_at < t1)):
        logs.append({
            "_id": h.id, "at": iso(h.changed_at), "kind": "reservation", "kind_label": "予約",
            "action": "入場済" if set(h.changes) == {"entered_at"} else RES_ACTIONS.get(h.action, h.action),
            "target": f"{MEAL_LABELS.get(r.meal, '')} {r.date:%m/%d} {r.room} {r.guest_name}".strip(),
            "link": f"/{r.meal}?d={r.date.isoformat()}&hl={r.id}",
            "detail": change_detail(h.action, h.changes or {}), **who(h.changed_by)})
    # ログイン・セキュリティ(不正アクセスの疑い)。セキュリティと接続元IPは管理者だけに見せる
    is_admin = me_.role in ADMIN_ROLES
    for a in db.scalars(select(AuthLog).where(AuthLog.at >= t0, AuthLog.at < t1)):
        sec = a.action in SECURITY_ACTIONS
        if sec and not is_admin:
            continue
        detail = "、".join(filter(None, [
            f"ログインID: {a.username}" if sec and a.username else "", SECURITY_DETAIL.get(a.action, ""),
            f"接続元: {a.ip}" if is_admin and a.ip else "",
            f"端末: {a.user_agent}" if is_admin and sec and a.user_agent else ""]))
        logs.append({"_id": a.id, "at": iso(a.at), "kind": "security" if sec else "auth",
                     "kind_label": "セキュリティ" if sec else "ログイン",
                     "action": AUTH_ACTIONS.get(a.action, a.action), "target": "", "link": "",
                     "detail": detail, "failed": sec, **who(a.user_id, a.username if a.action in ("login_failed", "login_locked") else "")})
    # 店舗マスタ(単価変更)
    price_labels = dict(PRICE_ITEMS)
    yen = lambda n: "―" if n is None else f"{n:,}円"
    for p in db.scalars(select(PriceLog).where(PriceLog.at >= t0, PriceLog.at < t1)):
        if p.item == "stay_minutes":
            logs.append({"_id": p.id, "at": iso(p.at), "kind": "master", "kind_label": "店舗マスタ", "action": "設定変更",
                         "target": f"{MEAL_LABELS.get(p.meal, '')} 滞在時間", "link": "/store-master",
                         "detail": f"{p.old_price}分 → {p.new_price}分", **who(p.user_id)})
            continue
        logs.append({"_id": p.id, "at": iso(p.at), "kind": "master", "kind_label": "店舗マスタ", "action": "単価変更",
                     "target": f"{MEAL_LABELS.get(p.meal, '')} {price_labels.get(p.item, p.item)}", "link": "/store-master",
                     "detail": f"{yen(p.old_price)} → {yen(p.new_price)}({p.effective_from:%Y/%m/%d}〜)",
                     **who(p.user_id)})
    # 韓国ゴルフツアー
    for g in db.scalars(select(GolfLog).where(GolfLog.at >= t0, GolfLog.at < t1)):
        logs.append({"_id": g.id, "at": iso(g.at), "kind": "golf", "kind_label": "ゴルフ",
                     "action": GOLF_ACTIONS.get(g.action, g.action), "target": g.target,
                     "link": f"/golf?d={g.date.isoformat()}" if g.date else "/golf", "detail": g.detail, **who(g.user_id)})
    # 同じ秒の操作は記録順(各テーブルのID順)で並べる
    logs.sort(key=lambda x: (x["at"], x.pop("_id")), reverse=True)
    return logs


@app.get("/api/security/alerts")
def security_alerts(_: User = Depends(admin_user), db: Session = Depends(get_db)):
    """管理者向けの警告: 過去24時間の不正アクセスの疑い。ロック・他サイトからの送信があるか、失敗が多いときに警告する"""
    since = now_jst() - timedelta(hours=24)
    counts = dict(db.execute(select(AuthLog.action, func.count()).where(
        AuthLog.at >= since, AuthLog.action.in_(SECURITY_ACTIONS)).group_by(AuthLog.action)).all())
    latest = db.scalar(select(func.max(AuthLog.id)).where(AuthLog.at >= since, AuthLog.action.in_(SECURITY_ACTIONS)))
    alert = bool(counts.get("login_locked") or counts.get("origin_blocked") or counts.get("login_failed", 0) >= USER_MAX_FAILS)
    return {"alert": alert, "latest_id": latest or 0, "failed": counts.get("login_failed", 0),
            "locked": counts.get("login_locked", 0), "origin": counts.get("origin_blocked", 0),
            "mobile": counts.get("mobile_blocked", 0)}


# ---------- 韓国ゴルフツアー ----------
GOLF_AGENTS = ["JP", "COOL", "NIC", "DRT", "SON TOUR", "大韓"]  # 選択肢の初期値。直接入力したAG名は次から選択肢に加わる
GOLF_AIRPORTS = ["熊本", "福岡", "大分"]
GOLF_VEHICLES = ["叶", "バス", "トラ", "白浜"]
GOLF_DIRECTIONS = {"in": "迎え", "out": "送り"}
GOLF_FIELDS = [("check_in", "チェックイン"), ("nights", "泊数"), ("pax", "人数"), ("name", "予約名"), ("agent", "AG名"),
               ("golf_total", "ゴルフ延べ人数"), ("pickup_date", "迎え"), ("pickup_airport", "迎えの空港"),
               ("dropoff_date", "送り"), ("dropoff_airport", "送りの空港")]
GOLF_IMPORT_MAX = 5 * 1024 * 1024
GolfText = Annotated[str, Field(max_length=200)]


def golf_editor(user: User = Depends(current_user)) -> User:
    if user.role not in GOLF_EDIT_ROLES:
        raise HTTPException(403, "レストランのアカウントでは編集できません")
    return user


def golf_text(v) -> str:
    """表記ゆれを防ぐため、全角英数字は半角に、英字は大文字に、空白は1つにそろえる"""
    return " ".join(unicodedata.normalize("NFKC", str(v or "")).split()).upper()


class GolfBookingIn(BaseModel):
    check_in: date
    nights: int = Field(ge=1, le=60)
    pax: int = Field(ge=1, le=999)
    name: GolfText
    agent: GolfText
    golf_total: int = Field(ge=0, le=99999)
    pickup_date: date | None = None
    pickup_airport: GolfText = ""
    dropoff_date: date | None = None
    dropoff_airport: GolfText = ""

    @field_validator("check_in", "pickup_date", "dropoff_date")
    @classmethod
    def _year(cls, v):
        if v and not 2000 <= v.year <= 2100:
            raise ValueError("日付の年を確認してください")
        return v

    @field_validator("name", "agent")
    @classmethod
    def _required(cls, v, info):
        v, label, size = golf_text(v), *(("予約名", 128) if info.field_name == "name" else ("AG名", 64))
        if not v:
            raise ValueError(f"{label}を入力してください")
        if len(v) > size:
            raise ValueError(f"{label}は{size}文字以内にしてください")
        return v

    @field_validator("pickup_airport", "dropoff_airport")
    @classmethod
    def _airport(cls, v):
        v = golf_text(v).removesuffix("空港").strip()
        if len(v) > 32:
            raise ValueError("空港名は32文字以内にしてください")
        return v

    def values(self) -> dict:
        v = self.model_dump()
        for k in ("pickup", "dropoff"):
            if v[f"{k}_date"] is None:
                v[f"{k}_airport"] = ""
        return {**v, "check_out": self.check_in + timedelta(days=self.nights)}


def golf_dict(b: GolfBooking) -> dict:
    d = lambda v: v.isoformat() if v else None
    return {"id": b.id, "check_in": d(b.check_in), "check_out": d(b.check_out), "nights": b.nights, "pax": b.pax,
            "name": b.name, "agent": b.agent, "golf_total": b.golf_total,
            "pickup_date": d(b.pickup_date), "pickup_airport": b.pickup_airport,
            "dropoff_date": d(b.dropoff_date), "dropoff_airport": b.dropoff_airport}


def golf_log(db: Session, user: User, action: str, *, b: GolfBooking | None = None, day: date | None = None,
             target: str = "", detail: str = "") -> None:
    db.add(GolfLog(user_id=user.id, action=action, booking_id=b.id if b else None, date=b.check_in if b else day,
                   target=f"{b.check_in:%m/%d} {b.name}" if b else target, detail=detail))


def golf_booking(db: Session, bid: int) -> GolfBooking:
    b = db.get(GolfBooking, bid)
    if not b or b.deleted_at is not None:
        raise HTTPException(404, "この予約は見つかりません。ほかの人が削除した可能性があります")
    return b


@app.get("/api/golf/month")
def golf_month(m: str, to: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """その月(to があれば翌月まで)の表示に必要な予約(到着・宿泊・出発・送迎のどれかが期間内にあるもの)と、選択肢・車両"""
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", m):
        raise HTTPException(400, "月の指定が正しくありません")
    first = date.fromisoformat(m + "-01")
    after = (first + timedelta(days=32)).replace(day=1)
    if to and to != m:
        if to != f"{after:%Y-%m}":
            raise HTTPException(400, "月の指定が正しくありません")
        after = (after + timedelta(days=32)).replace(day=1)
    last = after - timedelta(days=1)
    alive = GolfBooking.deleted_at.is_(None)
    rows = db.scalars(select(GolfBooking).where(alive, or_(
        and_(GolfBooking.check_in <= last, GolfBooking.check_out >= first),
        GolfBooking.pickup_date.between(first, last), GolfBooking.dropoff_date.between(first, last),
    )).order_by(GolfBooking.check_in, GolfBooking.id))

    def used(col) -> list[str]:  # 使い始めた順(行の色が後から変わらないように)
        return list(db.scalars(select(col).where(alive, col != "").group_by(col).order_by(func.min(GolfBooking.id))))

    vehicles: dict[str, list[str]] = {}
    for v in db.scalars(select(GolfVehicle).where(GolfVehicle.date.between(first, last))):
        vehicles.setdefault(f"{v.date.isoformat()}{v.direction}", []).append(v.name)
    return {"month": m, "can_edit": user.role in GOLF_EDIT_ROLES, "bookings": [golf_dict(b) for b in rows],
            "agents": list(dict.fromkeys(GOLF_AGENTS + used(GolfBooking.agent))),
            "airports": list(dict.fromkeys(GOLF_AIRPORTS + used(GolfBooking.pickup_airport)
                                           + used(GolfBooking.dropoff_airport))),
            "vehicle_names": GOLF_VEHICLES, "vehicles": {k: sorted(v) for k, v in sorted(vehicles.items())}}


@app.post("/api/golf/bookings")
def create_golf_booking(body: GolfBookingIn, user: User = Depends(golf_editor), db: Session = Depends(get_db)):
    b = GolfBooking(**body.values(), created_by=user.id, updated_by=user.id)
    db.add(b)
    db.flush()
    golf_log(db, user, "create", b=b, detail=f"{b.nights}泊、{b.pax}名、AG名 {b.agent}")
    db.commit()
    return golf_dict(b)


@app.put("/api/golf/bookings/{bid}")
def update_golf_booking(bid: int, body: GolfBookingIn, user: User = Depends(golf_editor),
                        db: Session = Depends(get_db)):
    b = golf_booking(db, bid)
    values = body.values()
    show = lambda k, v: ("なし" if k.endswith("_date") else "未定") if v in (None, "") else str(v)
    diff = [f"{label}: {show(k, getattr(b, k))} → {show(k, values[k])}"
            for k, label in GOLF_FIELDS if getattr(b, k) != values[k]]
    if diff:
        for k, v in values.items():
            setattr(b, k, v)
        b.updated_at, b.updated_by = now_jst(), user.id
        golf_log(db, user, "update", b=b, detail="、".join(diff))
        db.commit()
    return golf_dict(b)


@app.delete("/api/golf/bookings/{bid}")
def delete_golf_booking(bid: int, user: User = Depends(golf_editor), db: Session = Depends(get_db)):
    b = golf_booking(db, bid)
    b.deleted_at = b.updated_at = now_jst()
    b.updated_by = user.id
    golf_log(db, user, "delete", b=b, detail=f"{b.nights}泊、{b.pax}名、AG名 {b.agent}")
    db.commit()
    return {"ok": True}


class GolfVehicleIn(BaseModel):
    date: date
    direction: Literal["in", "out"]
    name: str
    on: bool


@app.put("/api/golf/vehicles")
def put_golf_vehicle(body: GolfVehicleIn, user: User = Depends(golf_editor), db: Session = Depends(get_db)):
    if body.name not in GOLF_VEHICLES:
        raise HTTPException(400, "車両の指定が正しくありません")
    row = db.get(GolfVehicle, (body.date, body.direction, body.name))
    if bool(row) != body.on:
        if row:
            db.delete(row)
        else:
            db.add(GolfVehicle(date=body.date, direction=body.direction, name=body.name))
        golf_log(db, user, "vehicle", day=body.date, target=f"{body.date:%m/%d} {GOLF_DIRECTIONS[body.direction]}",
                 detail=f"{body.name}を{'追加' if body.on else '取り消し'}")
        try:
            db.commit()
        except IntegrityError:  # 同時に同じ車両が追加された。結果は同じなのでそのままでよい
            db.rollback()
    return {"ok": True}


async def golf_upload(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > GOLF_IMPORT_MAX:
            raise HTTPException(413, "ファイルが大きすぎます(5MBまで)")
    return bytes(data)


def parse_golf_xlsx(data: bytes) -> tuple[list[dict], set, list[str]]:
    """従来の管理表(Excel)を読む。戻り値: 予約、車両(日・方向・名前)、確認が必要な点"""
    from openpyxl import load_workbook
    try:
        ws = load_workbook(BytesIO(data), data_only=True).active
        cells = list(ws.iter_rows(max_row=5000, max_col=30))
    except Exception:
        raise HTTPException(400, "Excelファイル(.xlsx)として読み込めませんでした")
    heads = {"チェックイン": "check_in", "泊数": "nights", "人数": "pax", "予約名": "name", "宿泊延べ人数": "stay",
             "ゴルフ延べ人数": "golf_total", "AG名": "agent"}
    top = next((i for i, row in enumerate(cells) if sum(golf_text(c.value) in heads for c in row) == len(heads)), None)
    if top is None:
        raise HTTPException(400, "見出し(チェックイン・泊数・人数・予約名・宿泊延べ人数・ゴルフ延べ人数・AG名)が見つかりません")
    col = {heads[golf_text(c.value)]: i for i, c in enumerate(cells[top]) if golf_text(c.value) in heads}
    rows, vehicles, notes, day = [], set(), [], None
    for row in cells[top + 1:]:
        n = row[0].row
        v = row[col["check_in"]].value
        if isinstance(v, datetime):
            day = v.date()
        elif isinstance(v, (int, float)):  # 日付が数値のまま入っている(Excel の通し番号)
            day = date(1899, 12, 30) + timedelta(days=int(v)) if 36526 <= v <= 73415 else None
        elif v is not None:  # 「累計」などの行に来たら終わり
            break
        for i, c in enumerate(row):  # 予約の左側=迎え、右側=送り の車両とメモ
            way = "in" if i < col["check_in"] else "out" if i > col["agent"] else None
            if not way or not isinstance(c.value, str) or not c.value.strip():
                continue
            parts = ["白浜" if p == "白" else p for p in re.split(r"[・、,/\s]+", golf_text(c.value)) if p]
            if day and all(p in GOLF_VEHICLES for p in parts):
                vehicles |= {(day, way, p) for p in parts}
            else:
                notes.append(f"{n}行目: メモ「{golf_text(c.value)}」は取り込みません。必要なら予約の送迎の日付を直してください")
        name = golf_text(row[col["name"]].value)
        if not name:
            continue
        try:
            num = lambda k: int(re.sub(r"\D", "", golf_text(row[col[k]].value)))
            nights, pax = num("nights"), num("pax")
            golf = row[col["golf_total"]].value
            fill = row[col["name"]].fill
            color = fill.fgColor
            white = (color.type == "theme" and color.theme == 0) or (color.type == "rgb" and color.rgb[-6:] == "FFFFFF")
            ride = fill.fill_type == "solid" and not white  # 色の付いた行が送迎あり
            b = GolfBookingIn(check_in=day, nights=nights, pax=pax, name=name, agent=row[col["agent"]].value or "",
                              golf_total=pax * nights if golf is None else golf,
                              pickup_date=day if ride else None,
                              dropoff_date=day + timedelta(days=nights) if ride else None)
        except (ValueError, TypeError, OverflowError):
            notes.append(f"{n}行目: {name} は日付・泊数・人数などを読み取れないため取り込みません")
            continue
        if row[col["stay"]].value not in (None, pax * nights):
            notes.append(f"{n}行目: {name} の宿泊延べ人数が「人数×泊数」と違います。{pax * nights} として取り込みます")
        rows.append(b.values())
    return rows, vehicles, notes


@app.post("/api/golf/import")
def import_golf(commit: bool = False, data: bytes = Depends(golf_upload), user: User = Depends(admin_user),
                db: Session = Depends(get_db)):
    """従来の管理表を取り込む。commit=false なら内容の確認だけ。登録済みの同じ予約は飛ばす"""
    rows, vehicles, notes = parse_golf_xlsx(data)
    key = lambda get: tuple(get(k) for k in ("check_in", "nights", "pax", "name", "agent"))
    have = Counter()
    if rows:
        have.update(key(lambda k: getattr(b, k)) for b in db.scalars(select(GolfBooking).where(
            GolfBooking.deleted_at.is_(None),
            GolfBooking.check_in.between(min(r["check_in"] for r in rows), max(r["check_in"] for r in rows)))))
    new = []
    for r in rows:
        k = key(r.get)
        if have[k]:
            have[k] -= 1
        else:
            new.append(r)
    out = {"found": len(rows), "new": len(new), "skipped": len(rows) - len(new), "notes": notes,
           "pax": sum(r["pax"] for r in new), "stay": sum(r["pax"] * r["nights"] for r in new),
           "golf": sum(r["golf_total"] for r in new), "rides": sum(r["pickup_date"] is not None for r in new),
           "first": min((r["check_in"] for r in new), default=None), "last": max((r["check_in"] for r in new), default=None)}
    if commit and new:
        db.add_all(GolfBooking(**r, created_by=user.id, updated_by=user.id) for r in new)
        for d, way, name in sorted(vehicles):
            if not db.get(GolfVehicle, (d, way, name)):
                db.add(GolfVehicle(date=d, direction=way, name=name))
        golf_log(db, user, "import", day=out["first"], target="Excel取り込み",
                 detail=f"{len(new)}件を登録" + (f"、登録済みの{out['skipped']}件は対象外" if out["skipped"] else ""))
        db.commit()
    return out


# ---------- ゴルフ帳票(期間の集計・送迎・明細) ----------
def golf_report_data(db: Session, start: date, end: date) -> dict:
    """予約とAG名別の集計はチェックインが期間内のもの、送迎は送迎日が期間内のもの(削除済みは除く)"""
    if end < start:
        raise HTTPException(400, "終了日は開始日以降にしてください")
    if (end - start).days > 366:
        raise HTTPException(400, "期間は1年以内にしてください")
    alive = GolfBooking.deleted_at.is_(None)
    rows = [golf_dict(b) | {"stay_total": b.pax * b.nights} for b in db.scalars(select(GolfBooking).where(
        alive, GolfBooking.check_in.between(start, end)).order_by(GolfBooking.check_in, GolfBooking.id))]

    def total(rs: list[dict]) -> dict:
        return {"groups": len(rs), **{k: sum(r[k] for r in rs) for k in ("pax", "stay_total", "golf_total")}}

    names = list(dict.fromkeys(GOLF_AGENTS + [r["agent"] for r in rows]))
    by_agent = {a: [r for r in rows if r["agent"] == a] for a in names}

    rides: dict[date, dict] = {}

    def side(d: date, way: str) -> dict:
        day = rides.setdefault(d, {w: {"pax": 0, "airports": {}, "vehicles": []} for w in GOLF_DIRECTIONS})
        return day[way]

    for way, day_col, port_col in (("in", GolfBooking.pickup_date, GolfBooking.pickup_airport),
                                   ("out", GolfBooking.dropoff_date, GolfBooking.dropoff_airport)):
        for d, port, pax in db.execute(select(day_col, port_col, func.sum(GolfBooking.pax)).where(
                alive, day_col.between(start, end)).group_by(day_col, port_col)):
            s = side(d, way)
            s["pax"] += pax
            s["airports"][port or "未定"] = pax
    for v in db.scalars(select(GolfVehicle).where(GolfVehicle.date.between(start, end)).order_by(GolfVehicle.name)):
        side(v.date, v.direction)["vehicles"].append(v.name)

    def ride_dict(s: dict) -> dict:
        ports = sorted(s["airports"].items(), key=lambda x: (x[0] == "未定", -x[1], x[0]))
        return {"pax": s["pax"], "airports": "、".join(f"{a} {n}名" for a, n in ports),
                "vehicles": "・".join(s["vehicles"]) or ("未定" if s["pax"] else "")}

    return {
        "start": start.isoformat(), "end": end.isoformat(), "rows": rows, "total": total(rows),
        "agents": [{"agent": a, **total(rs)} for a, rs in by_agent.items() if rs],
        "rides": [{"date": d.isoformat(), **{w: ride_dict(s) for w, s in day.items()}} for d, day in sorted(rides.items())],
        "ride_total": {w: sum(day[w]["pax"] for day in rides.values()) for w in GOLF_DIRECTIONS},
    }


# /api/{meal}/report と重ならないよう、パスは golf-report にする
@app.get("/api/golf-report")
def golf_report(start: date, end: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    return golf_report_data(db, start, end)


@app.get("/api/golf-report.xlsx")
def golf_report_xlsx(start: date, end: date, _: User = Depends(current_user), db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    data = golf_report_data(db, start, end)
    title = "ゴルフ帳票"
    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="BBBBBB")
    border = Border(top=thin, bottom=thin, left=thin, right=thin)
    day = lambda s: date.fromisoformat(s) if s else ""

    def sheet(name: str, note: str, head: list[str], widths: list[int], rows: list[list], total: list):
        ws = wb.create_sheet(name)
        ws.append([f"{title}　{name}　{start:%Y/%m/%d}〜{end:%Y/%m/%d}"])
        ws["A1"].font = Font(bold=True, size=14)
        ws.append([f"出力日時 {now_jst():%Y/%m/%d %H:%M}({note}。削除済みの予約は除く)"])
        ws["A2"].font = Font(size=9, color="777777")
        ws.append([])
        for values in (head, *rows, total):
            ws.append(values)
            for c in ws[ws.max_row]:
                c.border = border
                if isinstance(c.value, date):
                    c.number_format = "yyyy/mm/dd"
                elif isinstance(c.value, int):
                    c.number_format = "#,##0"
                elif isinstance(c.value, str):
                    c.data_type = "s"  # 「=」で始まる予約名などを数式にしない
                if values is head or values is total:
                    c.font = Font(bold=True)
                    c.fill = PatternFill("solid", fgColor="E6F1FB" if values is head else "F2F2F2")
                if values is head:
                    c.alignment = Alignment(horizontal="center", vertical="center")
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[ws.cell(row=4, column=i).column_letter].width = w
        ws.freeze_panes = "A5"
        ws.print_title_rows = "4:4"
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True

    t, port = data["total"], lambda r, way: (r[f"{way}_airport"] or "未定") if r[f"{way}_date"] else ""
    sheet("予約明細", "チェックインが期間内の予約",
          ["チェックイン", "チェックアウト", "泊数", "人数", "予約名", "宿泊延べ人数", "ゴルフ延べ人数", "AG名",
           "迎え", "迎えの空港", "送り", "送りの空港"], [13, 13, 7, 7, 26, 14, 15, 14, 13, 12, 13, 12],
          [[day(r["check_in"]), day(r["check_out"]), r["nights"], r["pax"], r["name"], r["stay_total"], r["golf_total"],
            r["agent"], day(r["pickup_date"]), port(r, "pickup"), day(r["dropoff_date"]), port(r, "dropoff")]
           for r in data["rows"]],
          ["合計", "", "", t["pax"], f"{t['groups']}組", t["stay_total"], t["golf_total"], "", "", "", "", ""])
    keys = ("groups", "pax", "stay_total", "golf_total")
    sheet("AG名別集計", "チェックインが期間内の予約", ["AG名", "組数", "人数", "宿泊延べ人数", "ゴルフ延べ人数"], [20, 10, 10, 15, 16],
          [[a["agent"], *[a[k] for k in keys]] for a in data["agents"]], ["合計", *[t[k] for k in keys]])
    sheet("日別送迎", "送迎日が期間内の予約",
          ["日付", "曜日", "迎え(名)", "迎えの空港", "迎えの車両", "送り(名)", "送りの空港", "送りの車両"],
          [13, 6, 10, 30, 18, 10, 30, 18],
          [[day(r["date"]), WEEKDAYS[day(r["date"]).weekday()],
            *[r[w][k] for w in GOLF_DIRECTIONS for k in ("pax", "airports", "vehicles")]] for r in data["rides"]],
          ["合計", "", data["ride_total"]["in"], "", "", data["ride_total"]["out"], "", ""])

    buf = BytesIO()
    wb.save(buf)
    fname = f"{title}_{start:%Y%m%d}-{end:%Y%m%d}.xlsx"
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


# ---------- ページ ----------
PAGES = {"dinner", "breakfast", "dinner-summary", "breakfast-summary", "dinner-report", "breakfast-report", "golf-report",
         "table-assign", "layout-edit", "golf", "logs", "admin", "store-master"}
ADMIN_PAGES = {"admin", "store-master", "layout-edit"}  # 管理者・developer だけが開けるページ


def file_response(request: Request, path: Path, **kwargs) -> Response:
    """ファイルを返す。ブラウザが持っているものと同じなら中身を送らず 304 だけ返す(通信量対策)"""
    st = path.stat()
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache", **kwargs.pop("headers", {})}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, headers=headers, **kwargs)


@app.get("/favicon.ico", include_in_schema=False)
def favicon(request: Request):
    return file_response(request, BASE / "static" / "favicon.ico", media_type="image/x-icon")


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/")
def root():
    return RedirectResponse("/dinner")


@app.get("/login")
def login_page(request: Request, db: Session = Depends(get_db)):
    if session_user(request, db):
        return RedirectResponse("/dinner")
    return file_response(request, BASE / "pages" / "login.html")


@app.get("/{page}")
def page(page: str, request: Request, db: Session = Depends(get_db)):
    if page not in PAGES:
        return RedirectResponse("/dinner")
    user = session_user(request, db)
    if not user:
        return RedirectResponse("/login")
    if page in ADMIN_PAGES and user.role not in ADMIN_ROLES:
        return RedirectResponse("/dinner")
    return file_response(request, BASE / "pages" / f"{page.replace('-', '_')}.html")
