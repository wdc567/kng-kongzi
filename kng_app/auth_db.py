"""MySQL-backed users, sessions, preferences, annotations, and activity logs."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pymysql
from dotenv import load_dotenv
from pymysql.cursors import DictCursor

load_dotenv()

PBKDF2_ITERATIONS = 600_000
DEFAULT_USER_PREFERENCES = {
    "default_preview_layout": "vertical",
    "interface_density": "comfortable",
    "default_top_k": 10,
    "default_response_type": "Multiple Paragraphs",
}


class RegistrationInviteError(ValueError):
    """Raised when registration requires a valid administrator invite."""


class PasswordResetError(ValueError):
    """Raised when a password reset code cannot be used."""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
        return secrets.compare_digest(actual.hex(), digest_hex)
    except (TypeError, ValueError):
        return False


class AuthDatabase:
    def __init__(self) -> None:
        self.host = os.getenv("KNG_MYSQL_HOST", "localhost")
        self.port = int(os.getenv("KNG_MYSQL_PORT", "3306"))
        self.user = os.getenv("KNG_MYSQL_USER", "root")
        self.password = os.getenv("KNG_MYSQL_PASSWORD", "")
        self.database = os.getenv("KNG_MYSQL_DATABASE", "kng_chat")
        self.session_days = max(1, int(os.getenv("KNG_AUTH_SESSION_DAYS", "7")))
        self._init_database()

    def _server_connection(self):
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            charset="utf8mb4",
            cursorclass=DictCursor,
        )

    def _get_connection(self):
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.database,
            charset="utf8mb4",
            cursorclass=DictCursor,
        )

    def _init_database(self) -> None:
        conn = self._server_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{self.database}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            conn.commit()
        finally:
            conn.close()

        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id VARCHAR(36) PRIMARY KEY,
                        username VARCHAR(64) NOT NULL UNIQUE,
                        password_hash VARCHAR(255) NOT NULL,
                        display_name VARCHAR(100) NOT NULL,
                        role VARCHAR(20) NOT NULL DEFAULT 'user',
                        show_other_annotations BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                            ON UPDATE CURRENT_TIMESTAMP
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                      COLLATE=utf8mb4_unicode_ci
                    """
                )
                cursor.execute("SHOW COLUMNS FROM users LIKE 'role'")
                if cursor.fetchone() is None:
                    cursor.execute(
                        "ALTER TABLE users ADD COLUMN role VARCHAR(20) "
                        "NOT NULL DEFAULT 'user' AFTER display_name"
                    )
                cursor.execute("SHOW COLUMNS FROM users LIKE 'preferences'")
                if cursor.fetchone() is None:
                    cursor.execute(
                        "ALTER TABLE users ADD COLUMN preferences JSON NULL "
                        "AFTER show_other_annotations"
                    )
                cursor.execute(
                    "SELECT id FROM users WHERE role = 'admin' LIMIT 1"
                )
                if cursor.fetchone() is None:
                    cursor.execute(
                        "SELECT id FROM users ORDER BY created_at ASC, id ASC LIMIT 1"
                    )
                    first_user = cursor.fetchone()
                    if first_user:
                        cursor.execute(
                            "UPDATE users SET role = 'admin' WHERE id = %s",
                            (first_user["id"],),
                        )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        token_hash CHAR(64) PRIMARY KEY,
                        user_id VARCHAR(36) NOT NULL,
                        expires_at DATETIME NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (user_id) REFERENCES users(id)
                            ON DELETE CASCADE,
                        INDEX idx_auth_user (user_id),
                        INDEX idx_auth_expiry (expires_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                      COLLATE=utf8mb4_unicode_ci
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS registration_invites (
                        id VARCHAR(36) PRIMARY KEY,
                        code_hash CHAR(64) NOT NULL UNIQUE,
                        created_by VARCHAR(36) NOT NULL,
                        expires_at DATETIME NOT NULL,
                        revoked BOOLEAN NOT NULL DEFAULT FALSE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (created_by) REFERENCES users(id)
                            ON DELETE CASCADE,
                        INDEX idx_invite_expiry (expires_at),
                        INDEX idx_invite_active (revoked, expires_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                      COLLATE=utf8mb4_unicode_ci
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS password_reset_tokens (
                        id VARCHAR(36) PRIMARY KEY,
                        user_id VARCHAR(36) NOT NULL,
                        token_hash CHAR(64) NOT NULL UNIQUE,
                        created_by VARCHAR(36) NOT NULL,
                        expires_at DATETIME NOT NULL,
                        used_at DATETIME NULL,
                        failed_attempts INT NOT NULL DEFAULT 0,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (user_id) REFERENCES users(id)
                            ON DELETE CASCADE,
                        FOREIGN KEY (created_by) REFERENCES users(id)
                            ON DELETE CASCADE,
                        INDEX idx_reset_user_active
                            (user_id, used_at, expires_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                      COLLATE=utf8mb4_unicode_ci
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS annotations (
                        id VARCHAR(64) PRIMARY KEY,
                        logical_file_key VARCHAR(768) NOT NULL,
                        file_name VARCHAR(255) NOT NULL,
                        owner_user_id VARCHAR(36) NULL,
                        payload JSON NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                            ON UPDATE CURRENT_TIMESTAMP,
                        FOREIGN KEY (owner_user_id) REFERENCES users(id)
                            ON DELETE SET NULL,
                        INDEX idx_annotation_file (logical_file_key(255)),
                        INDEX idx_annotation_owner (owner_user_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                      COLLATE=utf8mb4_unicode_ci
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_activity_logs (
                        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
                        user_id VARCHAR(36) NULL,
                        username VARCHAR(64) NULL,
                        action VARCHAR(32) NOT NULL,
                        target_type VARCHAR(32) NULL,
                        target_id VARCHAR(768) NULL,
                        content JSON NULL,
                        created_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6),
                        FOREIGN KEY (user_id) REFERENCES users(id)
                            ON DELETE SET NULL,
                        INDEX idx_activity_user_time (user_id, created_at),
                        INDEX idx_activity_action_time (action, created_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                      COLLATE=utf8mb4_unicode_ci
                    """
                )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _public_user(row: dict[str, Any]) -> dict[str, Any]:
        preferences = dict(DEFAULT_USER_PREFERENCES)
        raw_preferences = row.get("preferences")
        if raw_preferences:
            try:
                decoded = (
                    json.loads(raw_preferences)
                    if isinstance(raw_preferences, str)
                    else dict(raw_preferences)
                )
                preferences.update(
                    {
                        key: value
                        for key, value in decoded.items()
                        if key in DEFAULT_USER_PREFERENCES
                    }
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row.get("role") or "user",
            "show_other_annotations": bool(row["show_other_annotations"]),
            **preferences,
            "created_at": (
                row["created_at"].isoformat()
                if isinstance(row.get("created_at"), datetime)
                else row.get("created_at")
            ),
        }

    def create_user(
        self, username: str, password: str, display_name: Optional[str] = None
    ) -> dict[str, Any]:
        """Create a user without invitation validation.

        Kept for internal compatibility. Public registration must use
        ``register_user`` so the empty-database and invitation rules are
        enforced atomically.
        """
        user_id = str(uuid.uuid4())
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS count FROM users")
                role = "admin" if cursor.fetchone()["count"] == 0 else "user"
                cursor.execute(
                    """
                    INSERT INTO users
                        (id, username, password_hash, display_name, role)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        username,
                        hash_password(password),
                        display_name or username,
                        role,
                    ),
                )
                # A single-user installation upgrading from the pre-auth
                # version keeps its existing unowned chat history. Once more
                # than one account exists, unowned history is never assigned
                # implicitly.
                cursor.execute("SELECT COUNT(*) AS count FROM users")
                if cursor.fetchone()["count"] == 1:
                    cursor.execute("SHOW TABLES LIKE 'chat_sessions'")
                    if cursor.fetchone():
                        cursor.execute(
                            "SHOW COLUMNS FROM chat_sessions LIKE 'user_id'"
                        )
                        if cursor.fetchone():
                            cursor.execute(
                                "UPDATE chat_sessions SET user_id = %s "
                                "WHERE user_id IS NULL",
                                (user_id,),
                            )
            conn.commit()
        finally:
            conn.close()
        return self.get_user(user_id)

    @staticmethod
    def _invite_hash(code: str) -> str:
        return hashlib.sha256(code.encode("utf-8")).hexdigest()

    def registration_requires_invite(self) -> bool:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1 FROM users LIMIT 1")
                return cursor.fetchone() is not None
        finally:
            conn.close()

    def register_user(
        self,
        username: str,
        password: str,
        display_name: Optional[str],
        invite_code: str,
    ) -> dict[str, Any]:
        """Register atomically, allowing only the first user without an invite."""
        user_id = str(uuid.uuid4())
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                # Lock existing user rows so two concurrent first registrations
                # cannot both bypass invitation validation.
                cursor.execute("SELECT id FROM users FOR UPDATE")
                existing_users = cursor.fetchall()
                role = "admin" if not existing_users else "user"
                if existing_users:
                    normalized_code = invite_code.strip()
                    if not normalized_code:
                        raise RegistrationInviteError("请输入管理员提供的邀请码")
                    cursor.execute(
                        """
                        SELECT id
                        FROM registration_invites
                        WHERE code_hash = %s
                          AND revoked = FALSE
                          AND expires_at > UTC_TIMESTAMP()
                        LIMIT 1
                        FOR UPDATE
                        """,
                        (self._invite_hash(normalized_code),),
                    )
                    if cursor.fetchone() is None:
                        raise RegistrationInviteError("邀请码无效或已过期")

                cursor.execute(
                    """
                    INSERT INTO users
                        (id, username, password_hash, display_name, role)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        username,
                        hash_password(password),
                        display_name or username,
                        role,
                    ),
                )
                if role == "admin":
                    cursor.execute("SHOW TABLES LIKE 'chat_sessions'")
                    if cursor.fetchone():
                        cursor.execute(
                            "SHOW COLUMNS FROM chat_sessions LIKE 'user_id'"
                        )
                        if cursor.fetchone():
                            cursor.execute(
                                "UPDATE chat_sessions SET user_id = %s "
                                "WHERE user_id IS NULL",
                                (user_id,),
                            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get_user(user_id)

    def create_registration_invite(
        self, created_by: str, valid_hours: int = 100
    ) -> dict[str, Any]:
        code = f"KNG-{secrets.token_hex(10).upper()}"
        invite_id = str(uuid.uuid4())
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
            hours=valid_hours
        )
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE registration_invites
                    SET revoked = TRUE
                    WHERE revoked = FALSE AND expires_at > UTC_TIMESTAMP()
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO registration_invites
                        (id, code_hash, created_by, expires_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (invite_id, self._invite_hash(code), created_by, expires_at),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "code": code,
            "expires_at": expires_at.isoformat(),
            "valid_hours": valid_hours,
        }

    def get_active_registration_invite(self) -> Optional[dict[str, Any]]:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, expires_at, created_at
                    FROM registration_invites
                    WHERE revoked = FALSE AND expires_at > UTC_TIMESTAMP()
                    ORDER BY created_at DESC
                    LIMIT 1
                    """
                )
                row = cursor.fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {
            "active": True,
            "expires_at": row["expires_at"].isoformat(),
            "created_at": row["created_at"].isoformat(),
        }

    def revoke_registration_invite(self) -> None:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE registration_invites
                    SET revoked = TRUE
                    WHERE revoked = FALSE AND expires_at > UTC_TIMESTAMP()
                    """
                )
            conn.commit()
        finally:
            conn.close()

    def get_user(self, user_id: str) -> Optional[dict[str, Any]]:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, username, display_name, role,
                           show_other_annotations, preferences, created_at
                    FROM users WHERE id = %s
                    """,
                    (user_id,),
                )
                row = cursor.fetchone()
            return self._public_user(row) if row else None
        finally:
            conn.close()

    def list_users(self) -> list[dict[str, Any]]:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, username, display_name, role,
                           show_other_annotations, preferences, created_at
                    FROM users
                    ORDER BY created_at ASC, username ASC
                    """
                )
                return [self._public_user(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def create_password_reset_code(
        self, user_id: str, created_by: str, valid_minutes: int = 30
    ) -> dict[str, Any]:
        code = f"KNG-RESET-{secrets.token_hex(8).upper()}"
        token_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
            minutes=valid_minutes
        )
        reset_id = str(uuid.uuid4())
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT id FROM users WHERE id = %s", (user_id,))
                if cursor.fetchone() is None:
                    raise PasswordResetError("用户不存在")
                cursor.execute(
                    """
                    UPDATE password_reset_tokens
                    SET used_at = UTC_TIMESTAMP()
                    WHERE user_id = %s AND used_at IS NULL
                    """,
                    (user_id,),
                )
                cursor.execute(
                    """
                    INSERT INTO password_reset_tokens
                        (id, user_id, token_hash, created_by, expires_at)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (reset_id, user_id, token_hash, created_by, expires_at),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "code": code,
            "expires_at": expires_at.isoformat(),
            "valid_minutes": valid_minutes,
        }

    def reset_password_with_code(
        self, username: str, code: str, new_password: str
    ) -> dict[str, Any]:
        normalized_code = code.strip().upper()
        provided_hash = hashlib.sha256(normalized_code.encode("utf-8")).hexdigest()
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM users WHERE username = %s FOR UPDATE",
                    (username,),
                )
                user_row = cursor.fetchone()
                if not user_row:
                    raise PasswordResetError("用户名或重置码无效")
                cursor.execute(
                    """
                    SELECT id, token_hash, failed_attempts
                    FROM password_reset_tokens
                    WHERE user_id = %s
                      AND used_at IS NULL
                      AND expires_at > UTC_TIMESTAMP()
                    ORDER BY created_at DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (user_row["id"],),
                )
                reset_row = cursor.fetchone()
                if not reset_row or int(reset_row["failed_attempts"]) >= 5:
                    raise PasswordResetError("用户名或重置码无效，或重置码已过期")
                if not secrets.compare_digest(provided_hash, reset_row["token_hash"]):
                    attempts = int(reset_row["failed_attempts"]) + 1
                    cursor.execute(
                        """
                        UPDATE password_reset_tokens
                        SET failed_attempts = %s,
                            used_at = IF(%s >= 5, UTC_TIMESTAMP(), used_at)
                        WHERE id = %s
                        """,
                        (attempts, attempts, reset_row["id"]),
                    )
                    conn.commit()
                    raise PasswordResetError("用户名或重置码无效，或重置码已过期")
                if verify_password(new_password, user_row["password_hash"]):
                    raise PasswordResetError("新密码不能与原密码相同")
                cursor.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (hash_password(new_password), user_row["id"]),
                )
                cursor.execute(
                    "UPDATE password_reset_tokens SET used_at = UTC_TIMESTAMP() WHERE id = %s",
                    (reset_row["id"],),
                )
                cursor.execute(
                    "DELETE FROM auth_sessions WHERE user_id = %s",
                    (user_row["id"],),
                )
            conn.commit()
            return self._public_user(user_row)
        except PasswordResetError:
            conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def authenticate(
        self, username: str, password: str
    ) -> Optional[dict[str, Any]]:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM users WHERE username = %s", (username,))
                row = cursor.fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                return None
            return self._public_user(row)
        finally:
            conn.close()

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
            days=self.session_days
        )
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM auth_sessions WHERE expires_at <= UTC_TIMESTAMP()"
                )
                cursor.execute(
                    """
                    INSERT INTO auth_sessions (token_hash, user_id, expires_at)
                    VALUES (%s, %s, %s)
                    """,
                    (token_hash, user_id, expires_at),
                )
            conn.commit()
        finally:
            conn.close()
        return token

    def user_for_session(self, token: Optional[str]) -> Optional[dict[str, Any]]:
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT u.id, u.username, u.display_name, u.role,
                           u.show_other_annotations, u.preferences, u.created_at
                    FROM auth_sessions s
                    JOIN users u ON u.id = s.user_id
                    WHERE s.token_hash = %s AND s.expires_at > UTC_TIMESTAMP()
                    """,
                    (token_hash,),
                )
                row = cursor.fetchone()
            return self._public_user(row) if row else None
        finally:
            conn.close()

    def delete_session(self, token: Optional[str]) -> None:
        if not token:
            return
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM auth_sessions WHERE token_hash = %s", (token_hash,)
                )
            conn.commit()
        finally:
            conn.close()

    def update_user(
        self,
        user_id: str,
        *,
        display_name: Optional[str] = None,
        show_other_annotations: Optional[bool] = None,
        preferences: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        fields: list[str] = []
        values: list[Any] = []
        if display_name is not None:
            fields.append("display_name = %s")
            values.append(display_name)
        if show_other_annotations is not None:
            fields.append("show_other_annotations = %s")
            values.append(bool(show_other_annotations))
        if preferences:
            fields.append(
                "preferences = JSON_MERGE_PATCH("
                "COALESCE(preferences, JSON_OBJECT()), %s)"
            )
            values.append(json.dumps(preferences, ensure_ascii=False))
        if fields:
            conn = self._get_connection()
            try:
                with conn.cursor() as cursor:
                    cursor.execute(
                        f"UPDATE users SET {', '.join(fields)} WHERE id = %s",
                        (*values, user_id),
                    )
                conn.commit()
            finally:
                conn.close()
        return self.get_user(user_id)

    def change_password(
        self, user_id: str, current_password: str, new_password: str
    ) -> bool:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT password_hash FROM users WHERE id = %s", (user_id,)
                )
                row = cursor.fetchone()
                if not row or not verify_password(
                    current_password, row["password_hash"]
                ):
                    return False
                cursor.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (hash_password(new_password), user_id),
                )
            conn.commit()
            return True
        finally:
            conn.close()

    def emergency_reset_admin_password(self, user_id: str, new_password: str) -> None:
        """Reset an administrator password from the trusted server-side CLI."""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT role FROM users WHERE id = %s FOR UPDATE", (user_id,)
                )
                row = cursor.fetchone()
                if not row or row.get("role") != "admin":
                    raise PasswordResetError("目标账号不是管理员")
                cursor.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (hash_password(new_password), user_id),
                )
                cursor.execute(
                    "DELETE FROM auth_sessions WHERE user_id = %s", (user_id,)
                )
                cursor.execute(
                    """
                    UPDATE password_reset_tokens
                    SET used_at = UTC_TIMESTAMP()
                    WHERE user_id = %s AND used_at IS NULL
                    """,
                    (user_id,),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _decode_payload(value: Any) -> dict[str, Any]:
        return json.loads(value) if isinstance(value, str) else dict(value)

    def list_annotations(
        self, logical_file_key: str, user_id: str, include_others: bool
    ) -> list[dict[str, Any]]:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                sql = """
                    SELECT a.id, a.owner_user_id, a.payload, a.created_at,
                           a.updated_at, u.display_name AS owner_display_name
                    FROM annotations a
                    LEFT JOIN users u ON u.id = a.owner_user_id
                    WHERE a.logical_file_key = %s
                """
                params: list[Any] = [logical_file_key]
                if not include_others:
                    sql += " AND (a.owner_user_id = %s OR a.owner_user_id IS NULL)"
                    params.append(user_id)
                sql += " ORDER BY a.created_at ASC"
                cursor.execute(sql, params)
                rows = cursor.fetchall()
        finally:
            conn.close()

        results = []
        for row in rows:
            payload = self._decode_payload(row["payload"])
            payload.update(
                {
                    "id": row["id"],
                    "owner_user_id": row["owner_user_id"],
                    "owner_display_name": row["owner_display_name"] or "历史标注",
                    "is_owner": row["owner_user_id"] == user_id,
                    "created_at": row["created_at"].isoformat(),
                    "updated_at": row["updated_at"].isoformat(),
                }
            )
            results.append(payload)
        return results

    def replace_user_annotations(
        self,
        logical_file_key: str,
        file_name: str,
        user_id: str,
        annotations: list[dict[str, Any]],
    ) -> dict[str, int]:
        owned: list[dict[str, Any]] = []
        for annotation in annotations:
            owner = annotation.get("owner_user_id")
            if owner not in (None, user_id):
                continue
            item = dict(annotation)
            item["id"] = str(item.get("id") or uuid.uuid4())
            for key in (
                "owner_user_id",
                "owner_display_name",
                "is_owner",
                "created_at",
                "updated_at",
            ):
                item.pop(key, None)
            owned.append(item)

        ids = [item["id"] for item in owned]
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, payload
                    FROM annotations
                    WHERE logical_file_key = %s AND owner_user_id = %s
                    FOR UPDATE
                    """,
                    (logical_file_key, user_id),
                )
                previous = {
                    str(row["id"]): self._decode_payload(row["payload"])
                    for row in cursor.fetchall()
                }
                current = {str(item["id"]): item for item in owned}
                previous_ids = set(previous)
                current_ids = set(current)
                changes = {
                    "added_count": len(current_ids - previous_ids),
                    "removed_count": len(previous_ids - current_ids),
                    "updated_count": sum(
                        previous[annotation_id] != current[annotation_id]
                        for annotation_id in previous_ids & current_ids
                    ),
                    "current_count": len(current_ids),
                }
                if ids:
                    placeholders = ",".join(["%s"] * len(ids))
                    cursor.execute(
                        f"""
                        DELETE FROM annotations
                        WHERE logical_file_key = %s AND owner_user_id = %s
                          AND id NOT IN ({placeholders})
                        """,
                        (logical_file_key, user_id, *ids),
                    )
                else:
                    cursor.execute(
                        """
                        DELETE FROM annotations
                        WHERE logical_file_key = %s AND owner_user_id = %s
                        """,
                        (logical_file_key, user_id),
                    )
                for item in owned:
                    cursor.execute(
                        """
                        INSERT INTO annotations
                            (id, logical_file_key, file_name,
                             owner_user_id, payload)
                        VALUES (%s, %s, %s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            payload = IF(owner_user_id = VALUES(owner_user_id),
                                         VALUES(payload), payload),
                            updated_at = IF(owner_user_id = VALUES(owner_user_id),
                                            CURRENT_TIMESTAMP, updated_at)
                        """,
                        (
                            item["id"],
                            logical_file_key,
                            file_name,
                            user_id,
                            json.dumps(item, ensure_ascii=False),
                        ),
                    )
            conn.commit()
            return changes
        finally:
            conn.close()

    def delete_annotation(
        self, logical_file_key: str, annotation_id: str, user_id: str
    ) -> tuple[bool, int]:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE FROM annotations
                    WHERE logical_file_key = %s AND id = %s
                      AND owner_user_id = %s
                    """,
                    (logical_file_key, annotation_id, user_id),
                )
                deleted = cursor.rowcount > 0
                cursor.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM annotations
                    WHERE logical_file_key = %s AND owner_user_id = %s
                    """,
                    (logical_file_key, user_id),
                )
                remaining_count = int(cursor.fetchone()["count"])
            conn.commit()
            return deleted, remaining_count
        finally:
            conn.close()

    def record_activity(
        self,
        user_id: Optional[str],
        username: Optional[str],
        action: str,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        content: Optional[dict[str, Any]] = None,
        deduplicate: bool = False,
        accumulate_counts: bool = False,
    ) -> int:
        """Append an activity entry, or refresh its matching deduplicated entry."""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                serialized_content = (
                    json.dumps(content, ensure_ascii=False) if content else None
                )
                if deduplicate:
                    cursor.execute(
                        """
                        SELECT id, content
                        FROM user_activity_logs
                        WHERE user_id <=> %s
                          AND action = %s
                          AND target_type <=> %s
                          AND target_id <=> %s
                        ORDER BY created_at DESC, id DESC
                        FOR UPDATE
                        """,
                        (user_id, action, target_type, target_id),
                    )
                    matches = list(cursor.fetchall())
                    if matches:
                        activity_id = int(matches[0]["id"])
                        if accumulate_counts and content:
                            previous_content = matches[0].get("content")
                            if isinstance(previous_content, str):
                                try:
                                    previous_content = json.loads(previous_content)
                                except json.JSONDecodeError:
                                    previous_content = {}
                            if not isinstance(previous_content, dict):
                                previous_content = {}
                            merged_content = dict(previous_content)
                            merged_content.pop("annotation_count", None)
                            merged_content.pop("annotation_id", None)
                            for key in (
                                "added_count",
                                "removed_count",
                                "updated_count",
                            ):
                                total = int(previous_content.get(key, 0)) + int(
                                    content.get(key, 0)
                                )
                                if total > 0:
                                    merged_content[key] = total
                                else:
                                    merged_content.pop(key, None)
                            if "current_count" in content:
                                merged_content["current_count"] = int(
                                    content["current_count"]
                                )
                            serialized_content = json.dumps(
                                merged_content, ensure_ascii=False
                            )
                        cursor.execute(
                            """
                            UPDATE user_activity_logs
                            SET username = %s,
                                content = %s,
                                created_at = CURRENT_TIMESTAMP(6)
                            WHERE id = %s
                            """,
                            (username, serialized_content, activity_id),
                        )
                        if len(matches) > 1:
                            duplicate_ids = [int(row["id"]) for row in matches[1:]]
                            placeholders = ", ".join(["%s"] * len(duplicate_ids))
                            cursor.execute(
                                f"DELETE FROM user_activity_logs WHERE id IN ({placeholders})",
                                duplicate_ids,
                            )
                        conn.commit()
                        return activity_id
                cursor.execute(
                    """
                    INSERT INTO user_activity_logs
                        (user_id, username, action, target_type, target_id, content)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        username,
                        action,
                        target_type,
                        target_id,
                        serialized_content,
                    ),
                )
                activity_id = int(cursor.lastrowid)
            conn.commit()
            return activity_id
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_activity_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return the most recent activity entries for the administrator UI."""
        safe_limit = max(1, min(int(limit), 500))
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, user_id, username, action, target_type,
                           target_id, content, created_at
                    FROM user_activity_logs
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s
                    """,
                    (safe_limit,),
                )
                rows = list(cursor.fetchall())
        finally:
            conn.close()

        for row in rows:
            raw_content = row.get("content")
            if isinstance(raw_content, str):
                try:
                    row["content"] = json.loads(raw_content)
                except json.JSONDecodeError:
                    row["content"] = {"text": raw_content}
            created_at = row.get("created_at")
            if isinstance(created_at, datetime):
                row["created_at"] = created_at.isoformat()
        return rows

    def import_legacy_annotations(
        self, logical_file_key: str, file_name: str, annotations: list[dict[str, Any]]
    ) -> None:
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT COUNT(*) AS count FROM annotations WHERE logical_file_key = %s",
                    (logical_file_key,),
                )
                if cursor.fetchone()["count"]:
                    return
                for index, annotation in enumerate(annotations):
                    item = dict(annotation)
                    legacy_id = hashlib.sha256(
                        f"{logical_file_key}:{item.get('id', index)}:{index}".encode("utf-8")
                    ).hexdigest()[:40]
                    item["id"] = f"legacy-{legacy_id}"
                    cursor.execute(
                        """
                        INSERT IGNORE INTO annotations
                            (id, logical_file_key, file_name,
                             owner_user_id, payload)
                        VALUES (%s, %s, %s, NULL, %s)
                        """,
                        (
                            item["id"],
                            logical_file_key,
                            file_name,
                            json.dumps(item, ensure_ascii=False),
                        ),
                    )
            conn.commit()
        finally:
            conn.close()


_db_instance: Optional[AuthDatabase] = None


def get_auth_db() -> AuthDatabase:
    global _db_instance
    if _db_instance is None:
        _db_instance = AuthDatabase()
    return _db_instance
