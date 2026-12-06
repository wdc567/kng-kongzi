"""
MySQL 对话持久化数据库操作模块
"""
import json
import pymysql
from pymysql.cursors import DictCursor
from typing import Optional, List, Dict, Any
from datetime import datetime
import os
from dotenv import load_dotenv
from .auth_db import get_auth_db

load_dotenv()


class ChatDatabase:
    """MySQL 对话数据库管理类"""

    def __init__(self):
        self.host = os.getenv("KNG_MYSQL_HOST", "localhost")
        self.port = int(os.getenv("KNG_MYSQL_PORT", "3306"))
        self.user = os.getenv("KNG_MYSQL_USER", "root")
        self.password = os.getenv("KNG_MYSQL_PASSWORD", "")
        self.database = os.getenv("KNG_MYSQL_DATABASE", "kng_chat")
        self._init_database()

    def _get_connection(self):
        """获取数据库连接"""
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.database,
            charset='utf8mb4',
            cursorclass=DictCursor
        )

    def _init_database(self):
        """初始化数据库和表结构"""
        # Users must exist before chat_sessions can reference them.
        get_auth_db()
        # 先创建数据库（如果不存在）
        conn = pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            charset='utf8mb4'
        )
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{self.database}` "
                    f"CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            conn.commit()
        finally:
            conn.close()

        # 创建表
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                # 创建会话表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS chat_sessions (
                        id VARCHAR(36) PRIMARY KEY,
                        user_id VARCHAR(36) NULL,
                        title VARCHAR(255) NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                        INDEX idx_chat_session_user (user_id, updated_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """)

                # 创建消息表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS chat_messages (
                        id VARCHAR(36) PRIMARY KEY,
                        session_id VARCHAR(36) NOT NULL,
                        role ENUM('user', 'assistant', 'system') NOT NULL,
                        content TEXT NOT NULL,
                        file_paths JSON,
                        context_data JSON,
                        prompt_data JSON,
                        is_analysis BOOLEAN DEFAULT FALSE,
                        analysis_type VARCHAR(50),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE,
                        INDEX idx_session_created (session_id, created_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """)

                # Existing installations need an in-place, data-preserving schema upgrade.
                for column_name in ("context_data", "prompt_data"):
                    cursor.execute(
                        "SHOW COLUMNS FROM chat_messages LIKE %s",
                        (column_name,)
                    )
                    if cursor.fetchone() is None:
                        cursor.execute(
                            f"ALTER TABLE chat_messages ADD COLUMN {column_name} JSON"
                        )
                cursor.execute("SHOW COLUMNS FROM chat_sessions LIKE 'user_id'")
                if cursor.fetchone() is None:
                    cursor.execute(
                        "ALTER TABLE chat_sessions ADD COLUMN user_id VARCHAR(36) NULL"
                    )
                    cursor.execute(
                        "CREATE INDEX idx_chat_session_user "
                        "ON chat_sessions (user_id, updated_at)"
                    )
                cursor.execute("SELECT id FROM users ORDER BY created_at ASC LIMIT 2")
                users = list(cursor.fetchall())
                if len(users) == 1:
                    cursor.execute(
                        "UPDATE chat_sessions SET user_id = %s WHERE user_id IS NULL",
                        (users[0]["id"],)
                    )
            conn.commit()
        finally:
            conn.close()

    def create_session(self, session_id: str, user_id: str,
                       title: str = "新对话") -> Dict[str, Any]:
        """创建新会话"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO chat_sessions (id, user_id, title) VALUES (%s, %s, %s)",
                    (session_id, user_id, title)
                )
            conn.commit()
            return {"id": session_id, "user_id": user_id, "title": title}
        finally:
            conn.close()

    def get_session(self, session_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        """获取单个会话"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id, title, created_at, updated_at FROM chat_sessions "
                    "WHERE id = %s AND user_id = %s",
                    (session_id, user_id)
                )
                result = cursor.fetchone()
                if result:
                    result['created_at'] = result['created_at'].isoformat()
                    result['updated_at'] = result['updated_at'].isoformat()
                return result
        finally:
            conn.close()

    def list_sessions(self, user_id: str) -> List[Dict[str, Any]]:
        """获取所有会话列表"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id, title, created_at, updated_at FROM chat_sessions "
                    "WHERE user_id = %s ORDER BY updated_at DESC",
                    (user_id,)
                )
                results = list(cursor.fetchall())
                for r in results:
                    r['created_at'] = r['created_at'].isoformat()
                    r['updated_at'] = r['updated_at'].isoformat()
                return results
        finally:
            conn.close()

    def update_session_title(self, session_id: str, user_id: str, title: str) -> bool:
        """更新会话标题"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "UPDATE chat_sessions SET title = %s WHERE id = %s AND user_id = %s",
                    (title, session_id, user_id)
                )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    def delete_session(self, session_id: str, user_id: str) -> bool:
        """删除会话及其所有消息"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM chat_sessions WHERE id = %s AND user_id = %s",
                    (session_id, user_id)
                )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    def add_message(self, message_id: str, session_id: str, user_id: str,
                    role: str, content: str,
                    file_paths: Optional[List[str]] = None, is_analysis: bool = False,
                    analysis_type: Optional[str] = None,
                    context_data: Optional[Dict[str, Any]] = None,
                    prompt_data: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """添加消息"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM chat_sessions WHERE id = %s AND user_id = %s",
                    (session_id, user_id)
                )
                if cursor.fetchone() is None:
                    raise PermissionError("Chat session not found for current user")
                cursor.execute(
                    """INSERT INTO chat_messages
                    (id, session_id, role, content, file_paths, context_data,
                     prompt_data, is_analysis, analysis_type)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (message_id, session_id, role, content,
                     json.dumps(file_paths) if file_paths else None,
                     json.dumps(context_data, ensure_ascii=False) if context_data else None,
                     json.dumps(prompt_data, ensure_ascii=False) if prompt_data else None,
                     is_analysis, analysis_type)
                )
            conn.commit()
            return {
                "id": message_id,
                "session_id": session_id,
                "role": role,
                "content": content,
                "file_paths": file_paths,
                "context": context_data,
                "prompt": prompt_data,
                "is_analysis": is_analysis,
                "analysis_type": analysis_type
            }
        finally:
            conn.close()

    def get_session_messages(self, session_id: str, user_id: str,
                             limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """获取会话的所有消息"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                query = """
                    SELECT id, session_id, role, content, file_paths,
                           context_data, prompt_data,
                           is_analysis, analysis_type, created_at
                    FROM chat_messages
                    WHERE session_id = %s
                      AND EXISTS (
                        SELECT 1 FROM chat_sessions s
                        WHERE s.id = chat_messages.session_id AND s.user_id = %s
                      )
                    ORDER BY created_at ASC
                """
                params = [session_id, user_id]
                if limit:
                    query += " LIMIT %s"
                    params.append(limit)

                cursor.execute(query, params)
                results = list(cursor.fetchall())
                for r in results:
                    r['created_at'] = r['created_at'].isoformat()
                    if r['file_paths']:
                        r['file_paths'] = json.loads(r['file_paths'])
                    context_data = r.pop('context_data', None)
                    prompt_data = r.pop('prompt_data', None)
                    r['context'] = json.loads(context_data) if context_data else None
                    r['prompt'] = json.loads(prompt_data) if prompt_data else None
                return results
        finally:
            conn.close()

    def get_recent_messages(self, session_id: str, user_id: str,
                            limit: int = 10) -> List[Dict[str, Any]]:
        """获取最近的 N 条消息（用于上下文记忆）"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, session_id, role, content, file_paths,
                           context_data, prompt_data,
                           is_analysis, analysis_type, created_at
                    FROM chat_messages
                    WHERE session_id = %s
                      AND EXISTS (
                        SELECT 1 FROM chat_sessions s
                        WHERE s.id = chat_messages.session_id AND s.user_id = %s
                      )
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (session_id, user_id, limit)
                )
                results = list(cursor.fetchall())
                # 反转为时间顺序
                results.reverse()
                for r in results:
                    r['created_at'] = r['created_at'].isoformat()
                    if r['file_paths']:
                        r['file_paths'] = json.loads(r['file_paths'])
                    context_data = r.pop('context_data', None)
                    prompt_data = r.pop('prompt_data', None)
                    r['context'] = json.loads(context_data) if context_data else None
                    r['prompt'] = json.loads(prompt_data) if prompt_data else None
                return results
        finally:
            conn.close()

    def delete_message(self, message_id: str, session_id: str, user_id: str) -> bool:
        """删除单条消息"""
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE m FROM chat_messages m
                    JOIN chat_sessions s ON s.id = m.session_id
                    WHERE m.id = %s AND m.session_id = %s AND s.user_id = %s
                    """,
                    (message_id, session_id, user_id)
                )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()


# 全局数据库实例
_db_instance: Optional[ChatDatabase] = None


def get_chat_db() -> ChatDatabase:
    """获取数据库实例（单例）"""
    global _db_instance
    if _db_instance is None:
        _db_instance = ChatDatabase()
    return _db_instance
