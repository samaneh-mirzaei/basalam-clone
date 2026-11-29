from locust import task

from load_tests.common import ApiUser
from load_tests.config import enabled


def choose_product(user: ApiUser) -> dict | None:
    for product in user.products(in_stock=True):
        if not isinstance(product.get("stock_quantity"), int) or product["stock_quantity"] < 1:
            continue
        detail = user.product_detail(product)
        if detail and detail.get("shop", {}).get("owner_id") != user.user_id:
            return detail
    return None


def cart_journey(user: ApiUser, checkout: bool = False) -> None:
    if checkout:
        initial = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart")
        if not isinstance(initial, dict) or initial.get("items"):
            return
    product = choose_product(user)
    if not product:
        return
    product_id = product["id"]
    path = f"/api/v1/users/me/cart/items/{product_id}"
    quantity = 1
    try:
        if user.api("PUT", path, "PUT /users/me/cart/items/:id", expected=(200, 201), json={"quantity": quantity}) is None:
            return
        if not checkout and product["stock_quantity"] >= 2:
            user.api("PUT", path, "PUT /users/me/cart/items/:id", expected=(200,), json={"quantity": 2})
        cart = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart")
        if checkout and isinstance(cart, dict):
            from load_tests.scenarios.campaign_user import try_checkout

            if try_checkout(user, cart):
                return
    finally:
        # Idempotent delete also clears a partially completed cart journey.
        user.api_delete(path)


class ShoppingVisitor(ApiUser):
    weight = 2
    authenticated = True

    @task(5)
    def browse(self):
        self.products(in_stock=True)

    @task(4)
    def view_product(self):
        product = choose_product(self)
        if product:
            self.product_detail(product)

    @task(3)
    def review_cart(self):
        self.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart")

    @task(1)
    def manage_cart(self):
        if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
            cart_journey(self)
