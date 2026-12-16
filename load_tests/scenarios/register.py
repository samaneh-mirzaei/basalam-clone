import secrets

from locust import task

from load_tests.common import ApiUser
from load_tests.config import enabled


def signup_session_valid(data):
    session = data.get("session") if isinstance(data, dict) else None
    return (isinstance(session, dict)
            and isinstance(session.get("access_token"), str)
            and bool(session["access_token"])
            and session.get("token_type") == "Bearer"
            and type(session.get("expires_in_seconds")) is int
            and session["expires_in_seconds"] > 0)


class RegisterLoginVisitor(ApiUser):
    @task
    def register_and_login(self):
        if not enabled("LOAD_TEST_DISPOSABLE_DB"):
            raise RuntimeError("Registration requires a disposable database")
        self.outcome("registration", "attempted")
        self.client.headers.pop("Authorization", None)
        data = self.api("POST", "/api/v1/users", "POST /users", expected=(201,),
                        validator=signup_session_valid, json={
            "mobile": f"09{secrets.randbelow(10**9):09d}",
            "password": secrets.token_urlsafe(24),
            "full_name": "Load visitor",
        })
        if data is not None:
            self.outcome("registration", "completed")
            self.outcome("registration-login", "completed")
        else:
            self.outcome("registration", "failed", "registration-or-session-rejected")
