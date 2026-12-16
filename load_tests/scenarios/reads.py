"""Independent reads plus a deliberately simple catalog baseline."""
import os
import random
from locust import task
from load_tests.common import ApiUser, cart_valid, wallet_valid
from load_tests.workloads import VARIANTS


class ProductReader(ApiUser):
    @task
    def read(self):
        self.products()


class CategoryReader(ApiUser):
    @task(2)
    def flat(self):
        self.categories()

    @task(1)
    def tree(self):
        self.categories(format="tree")


class ShopReader(ApiUser):
    @task
    def read(self):
        self.api("GET", "/api/v1/shops", "GET /shops [page-1]")


class CatalogVisitor(ApiUser):
    @task(6)
    def browse(self):
        self.products()

    @task(3)
    def detail(self):
        rows = self.products()
        if rows:
            self.product_detail(self.pick_product(rows))

    @task(2)
    def category(self):
        self.categories()

    @task(1)
    def shop(self):
        self.api("GET", "/api/v1/shops", "GET /shops [page-1]")


class ProductDetailReader(ApiUser):
    @task
    def read(self):
        # Discovery already ran before measurement; only detail is requested here.
        product = self.pick_product()
        if product:
            self.product_detail(product, label="isolated")


class ProductVariantReader(ApiUser):
    @task
    def read(self):
        variant = os.getenv("LOAD_TEST_VARIANT", "all")
        if variant == "all":
            index = self.case_index if hasattr(self, "case_index") else random.randrange(len(VARIANTS))
            variant = VARIANTS[index % len(VARIANTS)]
            self.case_index = index + 1
        self.product_case(variant)


class ProductSearchReader(ApiUser):
    @task
    def read(self):
        self.product_case(random.choice(("search-common", "search-selective", "search-no-match")))


class CategoryDetailReader(ApiUser):
    @task
    def read(self):
        identifier = random.choice(self.fixture_data["category_ids"])
        self.api("GET", f"/api/v1/categories/{identifier}", "GET /categories/:id", validator=lambda x: isinstance(x, dict) and str(x.get("id")) == str(identifier))


class ShopDetailReader(ApiUser):
    @task
    def read(self):
        identifier = random.choice(self.fixture_data["shop_ids"])
        self.api("GET", f"/api/v1/shops/{identifier}", "GET /shops/:id", validator=lambda x: isinstance(x, dict) and str(x.get("id")) == str(identifier))


class ConditionalCatalogReader(ApiUser):
    @task
    def read(self):
        payload = self.product_page("etag-prime")
        etag = self.last_response_headers.get("ETag") or self.last_response_headers.get("etag")
        if payload and etag:
            self.api("GET", "/api/v1/products", "GET /products [etag-revalidate]", expected=(200, 304),
                     params={"limit": 20}, headers={"If-None-Match": etag})
        else:
            self.outcome("etag", "failed", "missing-response-or-etag")


class AccountReader(ApiUser):
    authenticated = True

    def collection(self, suffix):
        payload = self.api("GET", "/api/v1/users/me/" + suffix, "GET /users/me/" + suffix + " [page-1]",
                           validator=lambda x: isinstance(x, list), return_envelope=True)
        cursor = payload.get("page", {}).get("next_cursor") if payload else None
        if cursor:
            first = {str(r["id"]) for r in payload["data"] if isinstance(r, dict) and "id" in r}
            self.api("GET", "/api/v1/users/me/" + suffix, "GET /users/me/" + suffix + " [page-2]",
                     params={"cursor": cursor}, validator=lambda rows: isinstance(rows, list) and all(isinstance(r, dict) and str(r.get("id")) not in first for r in rows))

    @task(3)
    def profile(self):
        self.api("GET", "/api/v1/users/me", "GET /users/me", validator=lambda x: isinstance(x, dict) and str(x.get("id")) == str(self.user_id))

    @task(2)
    def wallet(self):
        self.api("GET", "/api/v1/users/me/wallet", "GET /users/me/wallet", validator=wallet_valid)

    @task(1)
    def transactions(self):
        self.collection("wallet/transactions")

    @task(1)
    def addresses(self):
        self.api("GET", "/api/v1/users/me/addresses", "GET /users/me/addresses", validator=lambda x: isinstance(x, list))

    @task(2)
    def orders(self):
        self.collection("orders")

    @task(2)
    def saved(self):
        self.collection("saved-items")

    @task(3)
    def cart(self):
        self.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart", validator=cart_valid)

    @task(1)
    def receipt(self):
        read_receipt(self)


def read_receipt(user):
    user.outcome("order-detail", "attempted")
    rows = user.api("GET", "/api/v1/users/me/orders", "GET /users/me/orders [receipt-discovery]", validator=lambda x: isinstance(x, list))
    if not rows:
        user.outcome("order-detail", "skipped", "no-owned-orders")
        return
    identifier = str(random.choice(rows)["id"])
    result = user.api("GET", f"/api/v1/orders/{identifier}", "GET /orders/:id", validator=lambda x: isinstance(x, dict) and str(x.get("id")) == identifier)
    user.outcome("order-detail", "completed" if result else "failed", "" if result else "request-or-validation")


class OrderDetailReader(ApiUser):
    authenticated = True

    @task
    def read(self):
        read_receipt(self)
