"""Independent existing read endpoints and a public browsing workload."""
from locust import task
from load_tests.common import ApiUser


class ProductReader(ApiUser):
    @task
    def read(self):
        self.products()


class CategoryReader(ApiUser):
    @task
    def read(self):
        self.categories()


class ShopReader(ApiUser):
    @task
    def read(self):
        self.api("GET", "/api/v1/shops", "GET /shops")


class CatalogVisitor(ApiUser):
    @task(6)
    def browse(self):
        self.products()

    @task(3)
    def detail(self):
        rows = self.products()
        if rows:
            self.product_detail(rows[0])

    @task(2)
    def category(self):
        self.categories()

    @task(1)
    def shop(self):
        self.api("GET", "/api/v1/shops", "GET /shops")


class AccountReader(ApiUser):
    authenticated = True

    @task
    def read(self):
        for suffix in ("", "/wallet", "/wallet/transactions", "/addresses", "/orders", "/saved-items", "/cart"):
            self.api("GET", "/api/v1/users/me" + suffix, "GET /users/me" + suffix)


class ProductDetailReader(ApiUser):
    @task
    def read(self):
        rows = self.products()
        if rows:
            self.product_detail(rows[0])
