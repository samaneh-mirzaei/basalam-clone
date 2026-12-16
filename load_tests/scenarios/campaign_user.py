from uuid import uuid4

from locust import between, task

from load_tests.common import ApiUser, reserve_checkout, wallet_valid
from load_tests.config import enabled
from load_tests.scenarios.shopping_user import cart_journey


def try_checkout(user, cart):
    user.outcome("checkout", "attempted")
    def skip(reason):
        user.outcome("checkout", "skipped", reason)
        return False
    if not enabled("LOAD_TEST_ENABLE_CHECKOUT") or user.account is None:
        return skip("checkout-disabled-or-no-account")
    items, total = cart.get("items"), cart.get("displayed_total")
    if not isinstance(items, list) or len(items) != 1 or not items[0].get("product", {}).get("available") or type(total) is not int or total <= 0:
        return skip("cart-not-checkout-ready")
    addresses = user.api("GET", "/api/v1/users/me/addresses", "GET /users/me/addresses", validator=lambda x: isinstance(x, list))
    wallet = user.api("GET", "/api/v1/users/me/wallet", "GET /users/me/wallet", validator=wallet_valid)
    if not addresses:
        return skip("missing-address")
    if not wallet or wallet["balance"] < total:
        return skip("insufficient-wallet")
    if not reserve_checkout(user.account.mobile):
        return skip("attempt-cap")
    receipt = user.api("POST", "/api/v1/orders", "POST /orders", expected=(201,), json={
        "checkout_key": f"load-{uuid4().hex}", "address_id": addresses[0]["id"], "displayed_total": total,
    }, validator=lambda x: isinstance(x, dict) and bool(x.get("id")) and x.get("total_amount") == total and x.get("payment", {}).get("amount") == total)
    user.outcome("checkout", "completed" if receipt else "failed", "" if receipt else "payment-or-receipt-failed")
    return receipt is not None


class CampaignVisitor(ApiUser):
    weight = 1
    authenticated = True
    wait_time = between(0.5, 2)

    @task(7)
    def popular_product(self):
        products = self.products(in_stock=True)
        if products:
            self.product_detail(self.pick_product(products, hot=True), label="campaign-hot")

    @task(4)
    def campaign_search(self):
        term = self.fixture_data["search_terms"]["common"]
        self.products(q=term, in_stock=True, label="campaign-search-common")

    @task(2)
    def cart(self):
        self.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart")

    @task(1)
    def add_and_optionally_checkout(self):
        if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
            cart_journey(self, checkout=enabled("LOAD_TEST_ENABLE_CHECKOUT"))
        else:
            self.outcome("checkout", "skipped", "writes-disabled")
            self.products(in_stock=True)
