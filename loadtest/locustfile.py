"""NFR-01/NFR-02 load test (spec 19.1): 20 users browsing + 2 users re-running bid leveling.
  locust -f loadtest/locustfile.py --headless -u 22 -r 11 -t 60s --host http://localhost:8000"""
import random

from locust import HttpUser, between, task


class _Base(HttpUser):
    abstract = True

    def on_start(self):
        n = random.randint(1, 10**9)
        self.client.post("/api/v1/identify", json={"name": f"Load User {n}", "email": f"load{n}@example.com"})
        p = self.client.post("/api/v1/projects/demo", name="/api/v1/projects/demo").json()
        self.pid = p["id"]
        self.pkg = self.client.get(f"/api/v1/projects/{self.pid}/packages", name="/packages").json()[0]["id"]
        self.items = [i["id"] for i in self.client.get(f"/api/v1/projects/{self.pid}/items", name="/items").json()]


class Browser(_Base):
    weight = 10
    wait_time = between(1, 3)

    @task(3)
    def home(self):
        self.client.get("/", name="page /")
        self.client.get(f"/api/v1/decisions/pending?project_id={self.pid}", name="/decisions/pending")
        self.client.get(f"/api/v1/alerts?project_id={self.pid}", name="/alerts")
        self.client.get(f"/api/v1/projects/{self.pid}/items", name="/items")

    @task(2)
    def package(self):
        self.client.get(f"/api/v1/packages/{self.pkg}/leveling", name="/leveling")
        self.client.get(f"/api/v1/packages/{self.pkg}/bids", name="/bids")
        self.client.get(f"/api/v1/packages/{self.pkg}/vendors", name="/vendors")

    @task(2)
    def item(self):
        i = random.choice(self.items)
        self.client.get(f"/api/v1/items/{i}", name="/items/{id}")
        self.client.get(f"/api/v1/items/{i}/passport", name="/passport")

    @task(1)
    def ask(self):
        self.client.post("/api/v1/ask", json={"project_id": self.pid, "question": random.choice(
            ["Why not Vendor B?", "Which vendor excluded freight?", "Does the warranty comply?"])}, name="/ask")


class Leveler(_Base):
    weight = 1
    fixed_count = 2
    wait_time = between(2, 4)

    @task
    def level(self):
        self.client.post(f"/api/v1/packages/{self.pkg}/leveling/run", name="/leveling/run")
