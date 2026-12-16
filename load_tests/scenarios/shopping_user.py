import random
from locust import task
from load_tests.common import ApiUser, cart_valid
from load_tests.config import enabled


def contains(cart, product_id, quantity):
    return cart_valid(cart) and any(str(row.get("product_id")) == str(product_id) and row.get("quantity") == quantity for row in cart["items"])


def choose_product(user, hot=False):
    pool = [row for row in user.fixture_data.get("products", []) if row["stock_quantity"] > 0]
    if not pool:
        pool = user.products(in_stock=True)
    if hot:
        pool = pool[:3]
    else:
        pool = random.sample(pool, len(pool))
    for product in pool[:10]:
        detail = user.product_detail(product, label="shopping-selection")
        if detail and detail.get("shop", {}).get("owner_id") != user.user_id and detail.get("stock_quantity", 0) > 0:
            return detail
    user.outcome("product-selection", "skipped", "no-buyable-nonowned-product")
    return None


def cart_journey(user, checkout=False):
    user.outcome("cart-write", "attempted")
    initial = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [journey-start]", validator=cart_valid)
    if initial is None or initial["items"]:
        user.outcome("cart-write", "skipped", "cart-not-empty-or-unavailable")
        return
    product = choose_product(user, hot=checkout)
    if not product:
        user.outcome("cart-write", "skipped", "no-product")
        return
    product_id = product["id"]
    path = f"/api/v1/users/me/cart/items/{product_id}"
    purchased = False
    try:
        result = user.api("PUT", path, "PUT /users/me/cart/items/:id [add]", expected=(200, 201), json={"quantity": 1}, validator=lambda x: isinstance(x, dict) and contains(x.get("cart"), product_id, 1))
        if result is None:
            user.outcome("cart-write", "failed", "add-failed")
            return
        quantity = 1
        if not checkout and product["stock_quantity"] >= 2:
            quantity = 2
            result = user.api("PUT", path, "PUT /users/me/cart/items/:id [quantity]", json={"quantity": 2}, validator=lambda x: isinstance(x, dict) and contains(x.get("cart"), product_id, 2))
            if result is None:
                user.outcome("cart-write", "failed", "quantity-failed")
                return
        cart = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [verify]", validator=lambda x: contains(x, product_id, quantity))
        if cart is None:
            user.outcome("cart-write", "failed", "readback-failed")
            return
        user.outcome("cart-write", "completed")
        if checkout:
            from load_tests.scenarios.campaign_user import try_checkout
            purchased = try_checkout(user, cart)
    finally:
        if not purchased:
            if not user.api_delete(path):
                user.outcome("cart-cleanup", "failed", "delete-failed")
            verified = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [cleanup-verify]", validator=lambda x: cart_valid(x) and not x["items"])
            if verified is None:
                user.outcome("cart-cleanup", "failed", "cart-not-empty-after-cleanup")


def saved_journey(user):
    user.outcome("saved-transfer", "attempted")
    cart = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [saved-precheck]", validator=cart_valid)
    if cart is None or cart["items"]:
        user.outcome("saved-transfer", "skipped", "cart-not-empty-or-unavailable")
        return
    product = choose_product(user)
    if not product:
        user.outcome("saved-transfer", "skipped", "no-product")
        return
    identifier = str(product["id"])
    path = "/api/v1/users/me/saved-items/" + identifier
    try:
        saved = user.api("PUT", path, "PUT /users/me/saved-items/:id", expected=(200, 201))
        if saved is None:
            user.outcome("saved-transfer", "failed", "save-failed")
            return
        rows = user.api("GET", "/api/v1/users/me/saved-items", "GET /users/me/saved-items [verify]", validator=lambda x: isinstance(x, list) and any(str(row.get("product", {}).get("id")) == identifier for row in x))
        if rows is None:
            user.outcome("saved-transfer", "failed", "saved-readback-failed")
            return
        for source, destination in (("saved", "cart"), ("cart", "saved")):
            result = user.api("POST", "/api/v1/users/me/item-transfers", f"POST /users/me/item-transfers [{source}-to-{destination}]", json={"product_id": identifier, "source": source, "destination": destination})
            if result is None:
                user.outcome("saved-transfer", "failed", "transfer-failed")
                return
            if destination == "cart":
                verified = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [transfer-verify]", validator=lambda x: contains(x, identifier, 1))
                if verified is None:
                    user.outcome("saved-transfer", "failed", "cart-readback-failed")
                    return
        rows = user.api("GET", "/api/v1/users/me/saved-items", "GET /users/me/saved-items [reverse-transfer-verify]", validator=lambda x: isinstance(x, list) and any(str(row.get("product", {}).get("id")) == identifier for row in x))
        cart = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [reverse-transfer-verify]", validator=lambda x: cart_valid(x) and not x["items"])
        if rows is None or cart is None:
            user.outcome("saved-transfer", "failed", "reverse-transfer-readback-failed")
            return
        user.outcome("saved-transfer", "completed")
    finally:
        if not user.api_delete(path, name="DELETE /users/me/saved-items/:id"):
            user.outcome("saved-cleanup", "failed", "saved-delete-failed")
        if not user.api_delete("/api/v1/users/me/cart/items/" + identifier):
            user.outcome("saved-cleanup", "failed", "cart-delete-failed")
        saved = user.api("GET", "/api/v1/users/me/saved-items", "GET /users/me/saved-items [cleanup-verify]", validator=lambda x: isinstance(x, list) and not x)
        cart = user.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [cleanup-verify]", validator=lambda x: cart_valid(x) and not x["items"])
        if saved is None or cart is None:
            user.outcome("saved-cleanup", "failed", "items-remain-after-cleanup")


class ShoppingVisitor(ApiUser):
    weight = 2
    authenticated = True

    @task(5)
    def browse(self):
        self.products(in_stock=True)

    @task(4)
    def view_product(self):
        # choose_product already performs the single detail request.
        choose_product(self)

    @task(3)
    def review_cart(self):
        self.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart", validator=cart_valid)

    @task(1)
    def manage_cart(self):
        if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
            cart_journey(self)
        else:
            self.outcome("cart-write", "skipped", "writes-disabled")
            self.review_cart()

    @task(1)
    def manage_saved(self):
        if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
            saved_journey(self)
        else:
            self.outcome("saved-transfer", "skipped", "writes-disabled")
            self.review_cart()
