from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from kng_app.auth_db import RegistrationInviteError, hash_password, verify_password
from kng_app.core import ScanProgress
from kng_app.api import create_api


class _FakeAuthDatabase:
    session_days = 7

    def __init__(self):
        self.user = None
        self.password = None
        self.tokens = {}
        self.users = []
        self.passwords = {}
        self.invite_code = None
        self.activity_logs = []
        self.reset_codes = {}

    def create_user(self, username, password, display_name):
        role = "admin" if not self.users else "user"
        user = {
            "id": f"user-{len(self.users) + 1}",
            "username": username,
            "display_name": display_name,
            "role": role,
            "show_other_annotations": True,
            "default_preview_layout": "vertical",
            "interface_density": "comfortable",
            "default_top_k": 10,
            "default_response_type": "Multiple Paragraphs",
            "created_at": None,
        }
        self.users.append(user)
        self.passwords[user["id"]] = password
        self.user = user
        self.password = password
        return user

    def registration_requires_invite(self):
        return bool(self.users)

    def register_user(self, username, password, display_name, invite_code):
        if self.users and invite_code != self.invite_code:
            raise RegistrationInviteError("邀请码无效或已过期")
        return self.create_user(username, password, display_name)

    def create_registration_invite(self, created_by, valid_hours=100):
        self.invite_code = "KNG-REUSABLE-TEST"
        return {
            "code": self.invite_code,
            "expires_at": "2099-01-01T00:00:00",
            "valid_hours": valid_hours,
        }

    def get_active_registration_invite(self):
        if not self.invite_code:
            return None
        return {
            "active": True,
            "expires_at": "2099-01-01T00:00:00",
            "created_at": "2026-01-01T00:00:00",
        }

    def revoke_registration_invite(self):
        self.invite_code = None

    def create_session(self, user_id):
        token = f"token-{len(self.tokens) + 1}"
        self.tokens[token] = user_id
        return token

    def user_for_session(self, token):
        user_id = self.tokens.get(token)
        return next((user for user in self.users if user["id"] == user_id), None)

    def authenticate(self, username, password):
        return next(
            (
                user
                for user in self.users
                if user["username"] == username
                and self.passwords[user["id"]] == password
            ),
            None,
        )

    def get_user(self, user_id):
        return next((user for user in self.users if user["id"] == user_id), None)

    def list_users(self):
        return list(self.users)

    def create_password_reset_code(self, user_id, created_by, valid_minutes=30):
        if not self.get_user(user_id):
            raise ValueError("用户不存在")
        code = f"KNG-RESET-{user_id}"
        self.reset_codes[user_id] = code
        return {
            "code": code,
            "expires_at": "2099-01-01T00:00:00",
            "valid_minutes": valid_minutes,
        }

    def reset_password_with_code(self, username, code, new_password):
        user = next((item for item in self.users if item["username"] == username), None)
        if not user or self.reset_codes.get(user["id"]) != code:
            from kng_app.auth_db import PasswordResetError

            raise PasswordResetError("用户名或重置码无效，或重置码已过期")
        self.reset_codes.pop(user["id"], None)
        self.passwords[user["id"]] = new_password
        self.tokens = {
            token: user_id
            for token, user_id in self.tokens.items()
            if user_id != user["id"]
        }
        return user

    def delete_session(self, token):
        self.tokens.pop(token, None)

    def record_activity(
        self,
        user_id,
        username,
        action,
        target_type=None,
        target_id=None,
        content=None,
        deduplicate=False,
        accumulate_counts=False,
    ):
        if deduplicate:
            existing = next(
                (
                    item
                    for item in self.activity_logs
                    if item["user_id"] == user_id
                    and item["action"] == action
                    and item["target_type"] == target_type
                    and item["target_id"] == target_id
                ),
                None,
            )
            if existing:
                existing["username"] = username
                if accumulate_counts and content:
                    previous = existing.get("content") or {}
                    existing["content"] = {
                        key: int(previous.get(key, 0)) + int(content.get(key, 0))
                        for key in ("added_count", "removed_count", "updated_count")
                        if int(previous.get(key, 0)) + int(content.get(key, 0)) > 0
                    }
                    if "current_count" in content:
                        existing["content"]["current_count"] = content["current_count"]
                else:
                    existing["content"] = content
                return existing["id"]
        activity = {
            "id": len(self.activity_logs) + 1,
            "user_id": user_id,
            "username": username,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "content": content,
            "created_at": "2026-08-03T12:00:00",
        }
        self.activity_logs.append(activity)
        return activity["id"]

    def list_activity_logs(self, limit=50):
        self.last_activity_limit = limit
        return list(reversed(self.activity_logs))[:limit]

    def update_user(
        self,
        user_id,
        display_name=None,
        show_other_annotations=None,
        preferences=None,
    ):
        self.user = next(user for user in self.users if user["id"] == user_id)
        if display_name is not None:
            self.user["display_name"] = display_name
        if show_other_annotations is not None:
            self.user["show_other_annotations"] = show_other_annotations
        if preferences:
            self.user.update(preferences)
        return self.user

    def change_password(self, user_id, current_password, new_password):
        if current_password != self.passwords[user_id]:
            return False
        self.passwords[user_id] = new_password
        self.password = new_password
        return True


class _FakeKng:
    def __init__(self, root):
        self.scan_progress = ScanProgress()
        self.enable_image = True
        self.enable_table = True
        self.enable_equation = True
        self.parser = "hybrid"
        self.mineru_api_url = ""
        self.docling_api_url = ""
        self.input_dir = root
        self.data_dir = root
        self.scanning = False
        self.last_scan_start_time = 0.0
        self.last_scan_end_time = 0.0
        self.last_scan_error = None
        self._last_scan_config = {}

    def get_scanning_status_with_error(self):
        raise AssertionError("/status must not acquire the synchronous R/W lock")

    def _get_llm_model_params(self):
        return {}

    def _get_vision_model_params(self):
        return {}

    def _get_embedding_params(self):
        return {}

    async def start_bot(self):
        pass


def test_password_hash_is_salted_and_verifiable():
    first = hash_password("password-123")
    second = hash_password("password-123")
    assert first != second
    assert verify_password("password-123", first)
    assert not verify_password("wrong-password", first)


def test_auth_http_flow_and_protected_api():
    fake_db = _FakeAuthDatabase()
    with TemporaryDirectory() as root, patch(
        "kng_app.api.get_auth_db", return_value=fake_db
    ):
        api, _ = create_api(_FakeKng(root))
        app = FastAPI()
        app.mount("/api", api)
        with TestClient(app) as client:
            assert client.get("/api/status").status_code == 401
            assert client.get(
                "/api/auth/registration-status"
            ).json()["requires_invite"] is False

            response = client.post(
                "/api/auth/register",
                json={
                    "username": "test_user",
                    "password": "password-123",
                    "display_name": "Test User",
                },
            )
            assert response.status_code == 201
            assert "HttpOnly" in response.headers["set-cookie"]
            assert client.get("/api/auth/me").status_code == 200
            assert client.get("/api/status").status_code == 200
            activity_response = client.get("/api/admin/activity-logs?limit=20")
            assert activity_response.status_code == 200
            assert activity_response.json()["logs"][0]["action"] == "login"
            assert fake_db.last_activity_limit == 20
            assert client.get("/api/admin/activity-logs?limit=999").status_code == 200
            assert fake_db.last_activity_limit == 500
            users_response = client.get("/api/admin/users")
            assert users_response.status_code == 200
            assert users_response.json()["users"][0]["username"] == "test_user"
            reset_response = client.post(
                "/api/admin/users/user-1/password-reset-code"
            )
            assert reset_response.status_code == 201
            reset_code = reset_response.json()["reset"]["code"]
            assert client.get(
                "/api/auth/registration-status"
            ).json()["requires_invite"] is True

            invite_response = client.post("/api/admin/registration-invite")
            assert invite_response.status_code == 201
            assert invite_response.json()["invite"]["valid_hours"] == 100
            reusable_invite = invite_response.json()["invite"]["code"]

            settings = client.patch(
                "/api/auth/settings", json={"show_other_annotations": False}
            )
            assert settings.status_code == 200
            assert settings.json()["user"]["show_other_annotations"] is False

            preferences = client.patch(
                "/api/auth/settings",
                json={
                    "default_preview_layout": "horizontal",
                    "interface_density": "compact",
                    "default_top_k": 20,
                    "default_response_type": "Bullet Points",
                },
            )
            assert preferences.status_code == 200
            assert preferences.json()["user"]["default_top_k"] == 20
            assert (
                client.patch(
                    "/api/auth/settings", json={"default_top_k": 101}
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/auth/password",
                    json={
                        "current_password": "wrong-password",
                        "new_password": "new-password-123",
                    },
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/auth/password",
                    json={
                        "current_password": "password-123",
                        "new_password": "new-password-123",
                    },
                ).status_code
                == 200
            )

            fake_db.user["role"] = "user"
            assert client.get("/api/config/model").status_code == 403
            assert client.get("/api/documents/list").status_code == 403
            assert client.post("/api/scan/cancel").status_code == 403
            assert client.get("/api/admin/activity-logs").status_code == 403
            assert client.get("/api/admin/users").status_code == 403

            fake_db.user["role"] = "admin"
            assert client.get("/api/config/model").status_code == 200

            assert client.post("/api/auth/logout").status_code == 200
            assert client.get("/api/status").status_code == 401
            assert (
                client.post(
                    "/api/auth/register",
                    json={
                        "username": "no_invite",
                        "password": "password-123",
                    },
                ).status_code
                == 400
            )
            for username in ("invited_user_1", "invited_user_2"):
                response = client.post(
                    "/api/auth/register",
                    json={
                        "username": username,
                        "password": "password-123",
                        "invite_code": reusable_invite,
                    },
                )
                assert response.status_code == 201
                assert response.json()["user"]["role"] == "user"
                assert client.post("/api/auth/logout").status_code == 200
            assert (
                client.post(
                    "/api/auth/login",
                    json={"username": "test_user", "password": "wrong"},
                ).status_code
                == 401
            )
            reset = client.post(
                "/api/auth/reset-password",
                json={
                    "username": "test_user",
                    "reset_code": reset_code,
                    "new_password": "recovered-password-123",
                },
            )
            assert reset.status_code == 200
            assert (
                client.post(
                    "/api/auth/reset-password",
                    json={
                        "username": "test_user",
                        "reset_code": reset_code,
                        "new_password": "another-password-123",
                    },
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/auth/login",
                    json={
                        "username": "test_user",
                        "password": "recovered-password-123",
                    },
                ).status_code
                == 200
            )
