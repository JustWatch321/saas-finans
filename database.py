import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "finans.db"

SUBSCRIPTION_PRICE = 250
SUBSCRIPTION_DAYS = 30


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                name TEXT NOT NULL,
                trial_used INTEGER NOT NULL DEFAULT 0,
                subscription_active INTEGER NOT NULL DEFAULT 0,
                subscription_expires_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def create_user(email: str, password: str, name: str) -> dict:
    email = email.strip().lower()
    password_hash = generate_password_hash(password)
    created_at = datetime.utcnow().isoformat()

    with get_connection() as conn:
        try:
            cursor = conn.execute(
                """
                INSERT INTO users (email, password_hash, name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (email, password_hash, name.strip(), created_at),
            )
            conn.commit()
            user_id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValueError("Bu e-posta adresi zaten kayıtlı.") from exc

    return get_user_by_id(user_id)


def get_user_by_id(user_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_by_email(email: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
    return dict(row) if row else None


def authenticate_user(email: str, password: str) -> dict | None:
    user = get_user_by_email(email)
    if not user or not check_password_hash(user["password_hash"], password):
        return None
    return user


def mark_trial_used(user_id: int):
    with get_connection() as conn:
        conn.execute("UPDATE users SET trial_used = 1 WHERE id = ?", (user_id,))
        conn.commit()


def activate_subscription(user_id: int, days: int = SUBSCRIPTION_DAYS) -> dict:
    expires_at = (datetime.utcnow() + timedelta(days=days)).isoformat()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE users
            SET subscription_active = 1, subscription_expires_at = ?
            WHERE id = ?
            """,
            (expires_at, user_id),
        )
        conn.commit()
    return get_user_by_id(user_id)


def is_subscription_active(user: dict) -> bool:
    if not user.get("subscription_active"):
        return False
    expires_at = user.get("subscription_expires_at")
    if not expires_at:
        return False
    return datetime.fromisoformat(expires_at) > datetime.utcnow()


def get_user_access(user: dict | None) -> dict:
    if not user:
        return {
            "giris_yapildi": False,
            "erisim": "yok",
            "mesaj": "Analiz yapmak için giriş yapın veya kayıt olun.",
            "trial_kullanildi": False,
            "abonelik_aktif": False,
            "fiyat": SUBSCRIPTION_PRICE,
        }

    abonelik_aktif = is_subscription_active(user)
    trial_kullanildi = bool(user.get("trial_used"))

    if abonelik_aktif:
        return {
            "giris_yapildi": True,
            "erisim": "tam",
            "mesaj": "Aktif abonelik — sınırsız analiz.",
            "trial_kullanildi": trial_kullanildi,
            "abonelik_aktif": True,
            "abonelik_bitis": user.get("subscription_expires_at"),
            "fiyat": SUBSCRIPTION_PRICE,
            "kullanici": {"id": user["id"], "email": user["email"], "name": user["name"]},
        }

    if not trial_kullanildi:
        return {
            "giris_yapildi": True,
            "erisim": "deneme",
            "mesaj": "1 ücretsiz deneme hakkınız var. Tavsiyeler kilitli gösterilir.",
            "trial_kullanildi": False,
            "abonelik_aktif": False,
            "fiyat": SUBSCRIPTION_PRICE,
            "kullanici": {"id": user["id"], "email": user["email"], "name": user["name"]},
        }

    return {
        "giris_yapildi": True,
        "erisim": "yok",
        "mesaj": "Deneme hakkınız bitti. Devam etmek için abone olun.",
        "trial_kullanildi": True,
        "abonelik_aktif": False,
        "fiyat": SUBSCRIPTION_PRICE,
        "kullanici": {"id": user["id"], "email": user["email"], "name": user["name"]},
    }
