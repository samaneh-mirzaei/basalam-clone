from locust import task

from load_tests.common import ApiUser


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
        products = self.products()
        if products:
            self.product_detail(products[0])

    @task(2)
    def search_products(self):
        products = self.products()
        if products:
            term = products[0].get("title", "").split()
            if term:
                self.products(q=term[0])
