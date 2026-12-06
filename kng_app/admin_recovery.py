#!/usr/bin/env python
"""Reset the sole administrator password from the deployment server."""

from __future__ import annotations

import argparse
from getpass import getpass
import sys
from typing import Any, Optional, Sequence

from .auth_db import get_auth_db

class EmergencyRecoveryError(RuntimeError):
    """Raised when no unambiguous administrator can be recovered."""


def select_admin(db: Any, username: Optional[str] = None) -> dict[str, Any]:
    admins = [user for user in db.list_users() if user.get("role") == "admin"]
    if username:
        admin = next(
            (user for user in admins if user.get("username") == username), None
        )
        if not admin:
            raise EmergencyRecoveryError(f"未找到管理员账号：{username}")
        return admin
    if not admins:
        raise EmergencyRecoveryError("数据库中没有管理员账号")
    if len(admins) > 1:
        names = "、".join(str(user.get("username")) for user in admins)
        raise EmergencyRecoveryError(
            f"检测到多个管理员（{names}），请使用 --username 指定账号"
        )
    return admins[0]


def reset_admin_password(db: Any, admin: dict[str, Any], new_password: str) -> None:
    if not 8 <= len(new_password) <= 128:
        raise ValueError("新密码长度须为 8 至 128 位")
    db.emergency_reset_admin_password(admin["id"], new_password)
    try:
        db.record_activity(
            user_id=None,
            username="system",
            action="admin_emergency_password_reset",
            target_type="user",
            target_id=admin["id"],
            content={
                "target_username": admin["username"],
                "source": "server_cli",
            },
        )
    except Exception as exc:
        print(f"警告：密码已重置，但行为日志写入失败：{exc}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="在部署服务器上将唯一管理员密码应急重置"
    )
    parser.add_argument(
        "--username",
        help="管理员用户名；只有一个管理员时可以省略",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="跳过账号确认，仍需输入新密码",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        db = get_auth_db()
        admin = select_admin(db, args.username)
        if not args.yes:
            answer = input(
                f"将把管理员 {admin['username']} 的密码重置，继续？[y/N] "
            )
            if answer.strip().lower() not in {"y", "yes"}:
                print("已取消，密码未修改。")
                return 0
        new_password = getpass("新密码：")
        if new_password != getpass("再次输入新密码："):
            raise ValueError("两次输入的密码不一致")
        reset_admin_password(db, admin, new_password)
    except (EmergencyRecoveryError, OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"应急恢复失败：{exc}", file=sys.stderr)
        return 1

    print()
    print(f"管理员账号：{admin['username']}")
    print("警告：旧登录会话已全部注销，请立即登录并在用户设置中修改密码。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
