"""db.py — DB接続とテーブル定義"""
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
                        create_engine, func, inspect, select, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

BASE = Path(__file__).parent


def _db_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        return f"sqlite:///{BASE / 'local.db'}"
    # Render は postgres:// / postgresql:// を渡すので psycopg(v3) ドライバを明示
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


engine = create_engine(_db_url(), pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)

MEALS = ("dinner", "breakfast")
# developer: 最上位ロール(管理者の全権限 + 入場済の操作)
ROLES = {"developer": "developer", "admin": "管理者", "front": "フロント", "restaurant": "レストラン"}
ADMIN_ROLES = ("developer", "admin")  # 管理者ページ・管理者APIを使えるロール
ENTRY_ROLES = ("developer", "restaurant")  # 入場済を操作できるロール
GOLF_EDIT_ROLES = ("developer", "admin", "front")  # 韓国ゴルフツアーを編集できるロール(レストランは閲覧のみ)
DEFAULT_SLOTS = {
    "dinner": ["17:30", "18:00", "18:30", "19:00", "19:30", "20:00"],
    "breakfast": ["07:00", "07:30", "08:00", "08:30", "09:00"],
}


JST = timezone(timedelta(hours=9))


def now_jst() -> datetime:
    """記録用の現在時刻(日本時間, tz情報なし)"""
    return datetime.now(JST).replace(tzinfo=None, microsecond=0)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="front")  # ROLES のキー
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)  # role が ADMIN_ROLES か(旧列、同期のみ)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AuthLog(Base):
    """ログイン・ログアウト・パスワード変更の記録(追記のみ)"""
    __tablename__ = "auth_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now_jst, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    username: Mapped[str] = mapped_column(String(64), default="")  # 入力されたログインID(失敗時の記録用)
    # login / login_failed / logout / password_change
    # セキュリティ: login_locked(ロック中の試行) / mobile_blocked(スマホからのログイン) / origin_blocked(他サイトからの送信)
    action: Mapped[str] = mapped_column(String(32))
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(255), default="")


class LayoutItem(Base):
    """レストランの見取り図の部品(テーブル・目印)。削除は論理削除(過去のアサインの表示に名前を残すため)"""
    __tablename__ = "layout_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    meal: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # table / marker
    shape: Mapped[str] = mapped_column(String(16), default="square")  # table: round / square / rect、marker: label
    name: Mapped[str] = mapped_column(String(32), default="")  # テーブル番号(T1 など)・目印の文字
    seats: Mapped[int] = mapped_column(Integer, default=0)
    x: Mapped[int] = mapped_column(Integer, default=0)
    y: Mapped[int] = mapped_column(Integer, default=0)
    w: Mapped[int] = mapped_column(Integer, default=60)
    h: Mapped[int] = mapped_column(Integer, default=60)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TableAssignment(Base):
    """予約とテーブルの割り当て(1予約に複数卓可)。時間は予約の時間帯、日付は予約の日付"""
    __tablename__ = "table_assignments"
    id: Mapped[int] = mapped_column(primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), index=True)
    table_id: Mapped[int] = mapped_column(ForeignKey("layout_items.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class SlotLimit(Base):
    """時間帯ごとの上限卓数(その日限り。行が無い日・時間帯は上限なし)"""
    __tablename__ = "slot_limits"
    meal: Mapped[str] = mapped_column(String(16), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    time_slot: Mapped[str] = mapped_column(String(16), primary_key=True)  # "18:00"
    max_tables: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class Setting(Base):
    """店舗の設定値(キーと値)"""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), default="")


class PriceLog(Base):
    """単価変更の記録(操作ログ用・追記のみ)"""
    __tablename__ = "price_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now_jst, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    meal: Mapped[str] = mapped_column(String(16))
    item: Mapped[str] = mapped_column(String(32))
    old_price: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = 記録なし(取り込み分)
    new_price: Mapped[int] = mapped_column(Integer)
    effective_from: Mapped[date] = mapped_column(Date)


class UnitPrice(Base):
    """店舗マスタの単価(区分・項目ごと、適用開始日つき。その日に有効なのは適用開始日が最も新しいもの)"""
    __tablename__ = "unit_prices"
    id: Mapped[int] = mapped_column(primary_key=True)
    meal: Mapped[str] = mapped_column(String(16), index=True)
    item: Mapped[str] = mapped_column(String(32))  # PRICE_ITEMS のキー
    price: Mapped[int] = mapped_column(Integer, default=0)  # 1人あたり(円)
    effective_from: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class TimeSlot(Base):
    __tablename__ = "time_slots"
    id: Mapped[int] = mapped_column(primary_key=True)
    meal: Mapped[str] = mapped_column(String(16), index=True)
    label: Mapped[str] = mapped_column(String(16))  # "18:00"
    sort: Mapped[int] = mapped_column(Integer, default=0)


class Reservation(Base):
    __tablename__ = "reservations"
    id: Mapped[int] = mapped_column(primary_key=True)
    meal: Mapped[str] = mapped_column(String(16), index=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    room: Mapped[str] = mapped_column(String(32))
    guest_name: Mapped[str] = mapped_column(String(128))
    vip: Mapped[bool] = mapped_column(Boolean, default=False)  # VIPゲスト(一覧で★表示)
    adults: Mapped[int] = mapped_column(Integer, default=0)
    children: Mapped[int] = mapped_column(Integer, default=0)
    infants: Mapped[int] = mapped_column(Integer, default=0)
    # 内訳の人数: 大人クーポン(食事付) / 子供クーポン(食事付) / フリー大人(生打ち) / フリー子供(生打ち) / 外来大人 / 外来子供
    adult_coupon: Mapped[int] = mapped_column(Integer, default=0)
    free_adult: Mapped[int] = mapped_column(Integer, default=0)
    free_child: Mapped[int] = mapped_column(Integer, default=0)
    child_coupon: Mapped[int] = mapped_column(Integer, default=0)
    outside: Mapped[int] = mapped_column(Integer, default=0)        # 外来大人(旧「外来」)
    outside_child: Mapped[int] = mapped_column(Integer, default=0)  # 外来子供
    time_slot: Mapped[str | None] = mapped_column(String(16), nullable=True)  # None = 未定
    nights: Mapped[int] = mapped_column(Integer, default=1)    # 泊数
    night_no: Mapped[int] = mapped_column(Integer, default=1)  # 何泊目か
    stay_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # 連泊分をまとめるID
    group_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # グループ登録で紐づいた予約の共通ID
    allergy: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # None = 有効
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    entered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # ステータス: None=空白, あり=入場済
    entered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class ReservationHistory(Base):
    """予約の変更履歴(追記のみ)"""
    __tablename__ = "reservation_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), index=True)
    action: Mapped[str] = mapped_column(String(16))  # create / update / delete / restore
    changes: Mapped[dict] = mapped_column(JSON, default=dict)  # {項目: [変更前, 変更後]}
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    changed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class GolfBooking(Base):
    """韓国ゴルフツアーの予約。迎え=空港→ホテル、送り=ホテル→空港"""
    __tablename__ = "golf_bookings"
    id: Mapped[int] = mapped_column(primary_key=True)
    check_in: Mapped[date] = mapped_column(Date, index=True)
    nights: Mapped[int] = mapped_column(Integer)
    check_out: Mapped[date] = mapped_column(Date, index=True)  # check_in + nights(期間の検索用)
    pax: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(128))
    agent: Mapped[str] = mapped_column(String(64))
    golf_total: Mapped[int] = mapped_column(Integer)  # ゴルフ延べ人数(宿泊延べは pax × nights で計算)
    pickup_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # None = 迎えなし
    pickup_airport: Mapped[str] = mapped_column(String(32), default="")  # 空 = 未定
    dropoff_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # None = 送りなし
    dropoff_airport: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_jst)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # None = 有効


class GolfVehicle(Base):
    """日・方向ごとに手配した送迎の車両(行があれば手配済み)"""
    __tablename__ = "golf_vehicles"
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    direction: Mapped[str] = mapped_column(String(8), primary_key=True)  # in(迎え) / out(送り)
    name: Mapped[str] = mapped_column(String(32), primary_key=True)


class GolfLog(Base):
    """ゴルフの操作の記録(操作ログ用・追記のみ)"""
    __tablename__ = "golf_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now_jst, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    booking_id: Mapped[int | None] = mapped_column(ForeignKey("golf_bookings.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(16))  # create / update / delete / vehicle / import
    date: Mapped[date | None] = mapped_column(Date, nullable=True)  # 操作ログから開く日
    target: Mapped[str] = mapped_column(String(255), default="")
    detail: Mapped[str] = mapped_column(Text, default="")


# 既存テーブルに後から追加した列: (テーブル, 列, 型とデフォルト, 追加直後に流すSQL)
ADDED_COLUMNS = [
    ("reservations", "nights", "INTEGER NOT NULL DEFAULT 1", None),
    ("reservations", "night_no", "INTEGER NOT NULL DEFAULT 1", None),
    ("reservations", "stay_id", "VARCHAR(32)", None),
    ("reservations", "group_id", "VARCHAR(32)", None),
    ("users", "role", "VARCHAR(16) NOT NULL DEFAULT 'front'", "UPDATE users SET role = 'admin' WHERE is_admin"),
    ("reservations", "entered_at", "TIMESTAMP", None),
    ("reservations", "entered_by", "INTEGER", None),
    ("reservations", "adult_coupon", "INTEGER NOT NULL DEFAULT 0", None),
    ("reservations", "free_adult", "INTEGER NOT NULL DEFAULT 0", None),
    ("reservations", "free_child", "INTEGER NOT NULL DEFAULT 0", None),
    ("reservations", "child_coupon", "INTEGER NOT NULL DEFAULT 0", None),
    ("reservations", "outside", "INTEGER NOT NULL DEFAULT 0", None),
    ("reservations", "outside_child", "INTEGER NOT NULL DEFAULT 0", None),
    ("reservations", "vip", "BOOLEAN NOT NULL DEFAULT FALSE", None),
    ("auth_logs", "ip", "VARCHAR(64) NOT NULL DEFAULT ''", None),
    ("auth_logs", "user_agent", "VARCHAR(255) NOT NULL DEFAULT ''", None),
]


def _migrate() -> None:
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, col, ddl, backfill in ADDED_COLUMNS:
            if col not in {c["name"] for c in insp.get_columns(table)}:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
                if backfill:
                    conn.execute(text(backfill))


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate()
    with Session(engine) as s:
        for meal in MEALS:
            if s.scalar(select(func.count()).select_from(TimeSlot).where(TimeSlot.meal == meal)) == 0:
                s.add_all(TimeSlot(meal=meal, label=l, sort=i) for i, l in enumerate(DEFAULT_SLOTS[meal]))
        # 操作ログの記録を始める前に登録済みの単価を、一度だけ取り込む(変更前の金額は記録がないので空)
        if not s.scalar(select(func.count()).select_from(PriceLog)):
            s.add_all(PriceLog(at=p.created_at, user_id=p.created_by, meal=p.meal, item=p.item, old_price=None,
                               new_price=p.price, effective_from=p.effective_from)
                      for p in s.scalars(select(UnitPrice)))
        s.commit()
