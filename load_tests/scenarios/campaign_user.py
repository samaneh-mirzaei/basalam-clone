from uuid import uuid4

from locust import between, task

from load_tests.common import ApiUser, reserve_checkout
from load_tests.config import enabled
from load_tests.scenarios.shopping_user import cart_journey


def try_checkout(user: ApiUser, cart: dict) -> bool:
    """One wallet checkout per dedicated account, only on an explicitly disposable DB."""
    if not enabled("LOAD_TEST_ENABLE_CHECKOUT") or user.account is None:
        return False
    items = cart.get("items")
    total = cart.get("displayed_total")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict) or not isinstance(items[0].get("product"), dict) or not items[0]["product"].get("available") or not isinstance(total, int) or total <= 0:
        return False
    addresses = user.api("GET", "/api/v1/users/me/addresses", "GET /users/me/addresses")
    wallet = user.api("GET", "/api/v1/users/me/wallet", "GET /users/me/wallet")
    if not isinstance(addresses, list) or not addresses or not isinstance(addresses[0], dict) or not addresses[0].get("id") or not isinstance(wallet, dict) or not isinstance(wallet.get("balance"), int) or wallet["balance"] < total:
        return False
    if not reserve_checkout(user.account.mobile):
        return False
    receipt = user.api("POST", "/api/v1/orders", "POST /orders", expected=(201,), json={
        "checkout_key": f"load-{uuid4().hex}",
        "address_id": addresses[0]["id"],
        "displayed_total": total,
    })
    return isinstance(receipt, dict)


class CampaignVisitor(ApiUser):
    weight = 1
    authenticated = True
    wait_time = between(0.5, 2)

    @task(7)
    def popular_product(self):
        products = self.products(in_stock=True)
        if products:
            self.product_detail(products[0])

    @task(4)
    def campaign_search(self):
        products = self.products(in_stock=True)
        if products:
            term = products[0].get("title", "").split()
            if term:
                self.products(q=term[0], in_stock=True)

    @task(2)
    def cart(self):
        self.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart")

    @task(1)
    def add_and_optionally_checkout(self):
        if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
            cart_journey(self, checkout=enabled("LOAD_TEST_ENABLE_CHECKOUT"))
