from locust import task
from load_tests.common import ApiUser
import random


class AnonymousVisitor(ApiUser):
    weight = 6

    @task(6)
    def browse_products(self):
        self.products()

    @task(3)
    def browse_categories(self):
        self.categories()

    @task(3)
    def view_product(self):
        rows = self.products()
        if rows:
            self.product_detail(self.pick_product(rows))

    @task(2)
    def search_products(self):
        # Stable manifest terms and separate metrics, independent of newest title.
        self.product_case(random.choice(("search-common", "search-selective", "search-no-match")))
