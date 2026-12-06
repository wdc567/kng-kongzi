from kng_app.admin_recovery import (
    EmergencyRecoveryError,
    reset_admin_password,
    select_admin,
)


class _FakeRecoveryDatabase:
    def __init__(self, users):
        self.users = users
        self.password_reset_calls = []
        self.activity_calls = []

    def list_users(self):
        return self.users

    def emergency_reset_admin_password(self, user_id, new_password):
        self.password_reset_calls.append((user_id, new_password))

    def record_activity(self, **kwargs):
        self.activity_calls.append(kwargs)


def test_emergency_reset_changes_only_admin_and_records_system_activity():
    db = _FakeRecoveryDatabase(
        [
            {"id": "user-1", "username": "ordinary", "role": "user"},
            {"id": "admin-1", "username": "admin", "role": "admin"},
        ]
    )
    admin = select_admin(db)
    new_password = "test-recovery-password"
    reset_admin_password(db, admin, new_password)

    assert db.password_reset_calls == [("admin-1", new_password)]
    assert db.activity_calls[0]["user_id"] is None
    assert db.activity_calls[0]["username"] == "system"
    assert db.activity_calls[0]["action"] == "admin_emergency_password_reset"
    assert "password" not in db.activity_calls[0]["content"]


def test_emergency_reset_rejects_non_admin_username():
    db = _FakeRecoveryDatabase(
        [{"id": "user-1", "username": "ordinary", "role": "user"}]
    )
    try:
        select_admin(db, "ordinary")
        raise AssertionError("Expected EmergencyRecoveryError")
    except EmergencyRecoveryError as exc:
        assert "未找到管理员账号" in str(exc)
