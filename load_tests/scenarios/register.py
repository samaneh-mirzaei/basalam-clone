import secrets

from locust import task

from load_tests.common import ApiUser
from load_tests.config import Account, enabled


class RegisterLoginVisitor(ApiUser):
    @task
    def register_and_login(self):
        if not enabled("LOAD_TEST_DISPOSABLE_DB"):
            raise RuntimeError("Registration requires a disposable database")
        self.client.headers.pop("Authorization", None)
        self.account = Account(f"09{secrets.randbelow(10**9):09d}", secrets.token_urlsafe(24))
        data = self.api("POST", "/api/v1/users", "POST /users", expected=(201,), json={
            "mobile": self.account.mobile, "password": self.account.password, "full_name": "Load visitor",
        })
        if data is not None:
            self.login()
