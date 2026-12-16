"""Deterministic, no-network journey checks in a gevent-isolated subprocess."""
import os
from types import SimpleNamespace
from unittest.mock import patch

from load_tests import common, outcomes
from load_tests.common import ApiUser
from load_tests.scenarios.campaign_user import try_checkout
from load_tests.scenarios.reads import ProductDetailReader
from load_tests.scenarios.shopping_user import ShoppingVisitor, cart_journey, saved_journey


class Response:
    headers = {}
    def __init__(self, data, status=200):
        self.data, self.status_code, self.error = data, status, None
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def json(self):
        return {"data": self.data}
    def failure(self, message):
        self.error = message


class Buyer:
    authenticated = False
    user_id = "2"
    account = SimpleNamespace(mobile="09000000001")
    api = ApiUser.api
    api_delete = ApiUser.api_delete
    product_detail = ApiUser.product_detail
    pick_product = ApiUser.pick_product
    outcome = ApiUser.outcome
    def __init__(self):
        self.product = dict(id="1", shop={"owner_id": "1"}, price=10, stock_quantity=10)
        self.fixture_data = {"products": [self.product]}
        self.cart, self.saved, self.calls, self.responses = [], [], [], []
        self.client = SimpleNamespace(headers={}, request=self.request, delete=lambda path, **k: self.request("DELETE", path, **k))
        self.addresses = [{"id": "1"}]
    def summary(self):
        return dict(items=[dict(product_id=i["product_id"], quantity=i["quantity"], product={"available": True}) for i in self.cart], displayed_total=sum(i["quantity"]*10 for i in self.cart))
    def request(self, method, path, **kwargs):
        self.calls.append((method, path))
        status = 200
        if path == "/api/v1/products/1":
            value = self.product
        elif path.endswith("/addresses"):
            value = self.addresses
        elif path.endswith("/wallet"):
            value = {"balance": 1000}
        elif path.endswith("/cart"):
            value = self.summary()
        elif path.endswith("/saved-items"):
            value = [{"product": {"id": i}} for i in self.saved]
        elif "/cart/items/" in path:
            if method == "PUT":
                self.cart = [dict(product_id="1", quantity=kwargs["json"]["quantity"])]
                # Match the real endpoint: PUT wraps the summary in data.cart.
                value = {"item": self.cart[0], "cart": self.summary()}
            else:
                self.cart = []
                value, status = None, 204
        elif "/saved-items/" in path:
            if method == "PUT":
                self.saved = ["1"]
                value, status = {"product": {"id": "1"}}, 201
            else:
                self.saved = []
                value, status = None, 204
        elif path.endswith("/item-transfers"):
            if kwargs["json"]["destination"] == "cart":
                self.saved, self.cart = [], [dict(product_id="1", quantity=1)]
            else:
                self.saved, self.cart = ["1"], []
            value = {"transferred": True}
        elif path == "/api/v1/orders":
            total = self.summary()["displayed_total"]
            self.cart = []
            value, status = {"id": "1", "total_amount": total, "payment": {"amount": total}}, 201
        else:
            raise AssertionError((method, path))
        response = Response(value, status)
        self.responses.append(response)
        return response


def main():
    outcomes.COUNTS.clear()
    user = Buyer()
    ShoppingVisitor.view_product(user)
    assert user.calls == [("GET", "/api/v1/products/1")], "shopping detail must not be duplicated"
    user.calls.clear()
    ProductDetailReader.read(user)
    assert user.calls == [("GET", "/api/v1/products/1")], "isolated detail must not fetch a list"
    cart_journey(user)
    assert not user.cart and not user.saved
    assert outcomes.COUNTS[("cart-write", "completed", "")] == 1
    saved_journey(user)
    assert not user.cart and not user.saved
    assert outcomes.COUNTS[("saved-transfer", "completed", "")] == 1
    with patch.dict(os.environ, {"LOAD_TEST_ENABLE_CHECKOUT": "yes", "LOAD_TEST_DISPOSABLE_DB": "yes", "LOAD_TEST_UNCAPPED_CHECKOUT": "no"}):
        common._checked_out.clear()
        user.cart = [dict(product_id="1", quantity=1)]
        user.addresses = []
        assert not try_checkout(user, user.summary())
        assert outcomes.COUNTS[("checkout", "skipped", "missing-address")] == 1
        assert not any(method == "POST" and path.endswith("/orders") for method, path in user.calls)
        user.addresses = [{"id": "1"}]
        assert try_checkout(user, user.summary())
        user.cart = [dict(product_id="1", quantity=1)]
        assert not try_checkout(user, user.summary())
        assert outcomes.COUNTS[("checkout", "skipped", "attempt-cap")] == 1
    assert not any(response.error for response in user.responses), [r.error for r in user.responses]
    assert not any(n for (_, result, _), n in outcomes.COUNTS.items() if result == "failed")
    print("Journey checks passed: independent detail, cart, saved transfers, checkout, cleanup and caps.")


if __name__ == "__main__":
    main()
