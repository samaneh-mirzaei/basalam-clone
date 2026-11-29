from locust import task

from load_tests.common import ApiUser


class RegisteredVisitor(ApiUser):
    weight = 3
    authenticated = True

    @task(5)
    def browse(self):
        self.products()

    @task(3)
    def search_and_filter(self):
        categories = self.categories()
        if categories and isinstance(categories[0].get("id"), int):
            self.products(category_id=categories[0]["id"], in_stock=True)

    @task(3)
    def view_product(self):
        products = self.products()
        if products:
            self.product_detail(products[0])

    @task(2)
    def profile(self):
        self.api("GET", "/api/v1/users/me", "GET /users/me")

    @task(1)
    def wallet(self):
        self.api("GET", "/api/v1/users/me/wallet", "GET /users/me/wallet")
