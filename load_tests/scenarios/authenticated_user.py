import random
from locust import task
from load_tests.common import ApiUser
from load_tests.config import accounts


class RegisteredVisitor(ApiUser):
    weight = 3
    authenticated = True

    @task(5)
    def browse(self):
        self.products()

    @task(2)
    def search(self):
        self.product_case(random.choice(("search-common", "search-selective")))

    @task(1)
    def filter_category(self):
        if self.fixture_data["category_ids"]:
            self.products(category_id=random.choice(self.fixture_data["category_ids"]), in_stock=True, label="category-in-stock")
        else:
            self.outcome("category-filter", "skipped", "no-categories")
            self.products(in_stock=True)

    @task(3)
    def view_product(self):
        product = self.pick_product()
        if product:
            self.product_detail(product)

    @task(2)
    def profile(self):
        self.api("GET", "/api/v1/users/me", "GET /users/me")

    @task(1)
    def wallet(self):
        self.api("GET", "/api/v1/users/me/wallet", "GET /users/me/wallet")


class LoginVisitor(ApiUser):
    def on_start(self):
        super().on_start()
        pool = accounts()
        self.account = random.choice(pool)

    @task
    def sign_in(self):
        self.client.headers.pop("Authorization", None)
        self.outcome("login-only", "attempted")
        ok = self.login(label="login-only")
        self.outcome("login-only", "completed" if ok else "failed", "" if ok else "login-failed")
