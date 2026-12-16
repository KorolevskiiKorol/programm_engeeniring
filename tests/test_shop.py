"""HTTP acceptance tests against an isolated Compose deployment with DEMO_MODE=true."""

import hashlib
import hmac
import json
import os
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

BASE_URL = os.getenv("FLOWER_TEST_URL", "http://127.0.0.1:8014")
PROJECT = os.getenv("FLOWER_TEST_PROJECT", "flower-api-lr3-test")
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "FlowerDemo123!")
PAYMENT_SECRET = os.getenv("PAYMENT_SECRET", "local-payment-acceptance-secret-123456")
DELIVERY_SECRET = os.getenv("DELIVERY_SECRET", "local-delivery-acceptance-secret-123456")


def http(method, path, *, token=None, body=None, headers=None, raw=None):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    request = Request(BASE_URL + path, data=raw, headers=headers, method=method)
    try:
        response = urlopen(request, timeout=15)
    except HTTPError as error:
        response = error
    with response:
        payload = response.read()
        if payload and "application/json" in response.headers.get("Content-Type", ""):
            payload = json.loads(payload)
        return response.status, payload


def login(email, password=DEMO_PASSWORD):
    status, data = http("POST", "/api/auth/token", raw=urlencode({"username": email, "password": password}).encode(),
                        headers={"Content-Type": "application/x-www-form-urlencoded"})
    if status != 200:
        raise AssertionError((status, data))
    return data["access_token"]


class ShopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = login("admin@flowershop.dev")
        cls.florist = login("florist@flowershop.dev")
        cls.courier = login("courier@flowershop.dev")
        status, data = http("GET", "/api/admin/staff", token=cls.admin)
        assert status == 200, data
        cls.courier_id = next(person["id"] for person in data if person["role"] == "courier")

    def call(self, method, path, expected=200, **kwargs):
        status, response = http(method, path, **kwargs)
        self.assertEqual(status, expected, (method, path, response))
        return response

    def customer(self):
        email = f"test-{uuid4().hex}@flowershop.dev"
        self.call("POST", "/api/auth/register", 201, body={"email": email, "name": "Тест Покупатель", "password": DEMO_PASSWORD})
        return login(email), email

    def product(self, query="Букет красных роз"):
        path = "/api/catalog/products?" + urlencode({"q": query, "available": "true"})
        return self.call("GET", path)["items"][0]

    def slot(self):
        return self.call("GET", "/api/delivery/availability?postal_code=190000")["slots"][0]

    def new_slot(self, capacity):
        starts = datetime.now(timezone.utc) + timedelta(days=2, minutes=1)
        zone = self.call("GET", "/api/delivery/availability?postal_code=190000")["zone"]
        return self.call("POST", "/api/admin/delivery/slots", 201, token=self.admin,
                         body={"zone_id": zone["id"], "starts_at": starts.isoformat(),
                               "ends_at": (starts + timedelta(hours=2)).isoformat(), "capacity": capacity})

    def basket(self, token, product_id, quantity=1):
        return self.call("POST", "/api/cart/items", token=token, body={"product_id": product_id, "quantity": quantity})

    def checkout_data(self, slot_id, email, policy="approval"):
        return {"buyer": {"name": "Анна Покупатель", "phone": "+79990001122"}, "buyer_email": email,
                "recipient": {"name": "Мария Получатель", "phone": "+79990003344"}, "postal_code": "190000",
                "address": "Невский проспект, 10", "slot_id": slot_id, "substitution_policy": policy,
                "card_text": "С днём рождения!", "wishes": "В крафте", "anonymous": True,
                "courier_comment": "Хрупкий груз"}

    def sign_event(self, path, event, secret, expected=200):
        raw = json.dumps(event).encode()
        signature = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return self.call("POST", path, expected, raw=raw, headers={"Content-Type": "application/json", "X-Signature": signature})

    def test_catalog_cart_custom_and_guest(self):
        schema = self.call("GET", "/openapi.json")
        self.assertIn("/api/checkout", schema["paths"])
        self.assertIn("GuestCart", schema["components"]["securitySchemes"])
        docs = self.call("GET", "/docs")
        self.assertIn(b"SwaggerUIBundle", docs)
        self.assertIn(b"/swagger-assets/swagger-ui-bundle.js", docs)
        self.assertIn(b"SwaggerUIBundle", self.call("GET", "/swagger-assets/swagger-ui-bundle.js"))
        self.assertTrue(self.call("GET", self.product()["photo"]).startswith(b"\xff\xd8"))
        empty = self.call("GET", "/api/catalog/products?q=zero-flowers-789")
        self.assertEqual(empty["total"], 0)
        self.assertTrue(empty["message"])
        self.assertFalse(self.call("GET", "/api/delivery/availability?postal_code=990001")["available"])
        denied = self.call("GET", "/api/admin/categories", 401)
        self.assertIn("detail", denied)
        customer, _ = self.customer()
        self.call("GET", "/api/admin/categories", 403, token=customer)
        guest = self.call("POST", "/api/cart/guest", 201)
        headers = {"X-Cart-Token": guest["cart_token"]}
        sku = next(sku for sku in self.call("GET", "/api/catalog/custom-bouquets/components")["components"] if sku["code"] == "ROSE-RED")
        recipe = [{"sku_id": sku["id"], "quantity": 3}]
        quote = self.call("POST", "/api/catalog/custom-bouquets/quote", body={"components": recipe})
        cart = self.call("POST", "/api/cart/items", headers=headers, body={"components": recipe})
        self.assertEqual(cart["subtotal"], quote["price"])
        item = cart["items"][0]["id"]
        changed = self.call("PATCH", f"/api/cart/items/{item}", headers=headers, body={"quantity": 2})
        self.assertEqual(changed["total"], 2 * quote["price"])
        self.call("PATCH", f"/api/cart/items/{item}", 422, headers=headers, body={"quantity": 0})
        self.call("PATCH", f"/api/cart/items/{item}", 422, headers=headers, body={"quantity": 1, "components": recipe * 2})
        self.call("DELETE", f"/api/cart/items/{item}", 404, headers={"X-Cart-Token": "someone-else"})
        cart = self.call("DELETE", f"/api/cart/items/{item}", headers=headers)
        self.assertEqual(cart["items"], [])

    def test_full_workflow_and_idempotent_events(self):
        customer, email = self.customer()
        other, _ = self.customer()
        product = self.product()
        self.call("PUT", f"/api/favorites/{product['id']}", 204, token=customer)
        self.assertEqual(self.call("GET", "/api/favorites", token=customer)[0]["id"], product["id"])
        self.call("DELETE", f"/api/favorites/{product['id']}", 204, token=customer)
        self.basket(customer, product["id"])
        slot = self.new_slot(3)
        data = self.checkout_data(slot["id"], email)
        quote = self.call("POST", "/api/checkout/quote", token=customer, body=data)
        self.assertTrue(quote["can_checkout"])
        data["expected_total"] = quote["total"]
        headers = {"Idempotency-Key": uuid4().hex}
        order = self.call("POST", "/api/checkout", 201, token=customer, body=data, headers=headers)
        order_id = order["id"]
        self.assertEqual(order, self.call("POST", "/api/checkout", 201, token=customer, body=data, headers=headers))
        self.call("POST", "/api/checkout", 409, token=customer, body={**data, "card_text": "Другая открытка"}, headers=headers)
        self.call("GET", f"/api/orders/{order_id}", 404, token=other)
        delivery_change = {"slot_id": slot["id"], "postal_code": data["postal_code"], "address": "Невский проспект, 12",
                           "reason": "Уточнение дома", "expected_version": order["version"]}
        changed = self.call("PATCH", f"/api/orders/{order_id}/delivery", token=customer, body=delivery_change)
        self.assertGreater(changed["version"], order["version"])
        self.call("PATCH", f"/api/orders/{order_id}/delivery", 409, token=customer, body=delivery_change)
        self.call("POST", f"/api/admin/orders/{order_id}/confirm", 409, token=self.admin)
        self.call("POST", f"/api/admin/orders/{order_id}/handoff", 409, token=self.admin, body={"courier_id": self.courier_id})
        payment = self.call("POST", f"/api/orders/{order_id}/payment", token=customer)
        self.assertEqual(payment["amount"], quote["total"])
        event = {"event_id": uuid4().hex, "external_id": payment["external_id"], "amount": payment["amount"], "status": "succeeded",
                 "currency": "RUB", "occurred_at": datetime.now(timezone.utc).isoformat()}
        self.call("POST", "/api/webhooks/payment", 401, body=event)
        self.sign_event("/api/webhooks/payment", {**event, "amount": payment["amount"] + 1}, PAYMENT_SECRET, expected=409)
        self.assertFalse(self.sign_event("/api/webhooks/payment", event, PAYMENT_SECRET)["duplicate"])
        self.assertTrue(self.sign_event("/api/webhooks/payment", event, PAYMENT_SECRET)["duplicate"])
        self.call("POST", f"/api/admin/orders/{order_id}/confirm", token=self.admin)
        self.assertIn(order_id, [entry["id"] for entry in self.call("GET", "/api/florist/orders", token=self.florist)])
        self.call("POST", f"/api/florist/orders/{order_id}/start", token=self.florist)
        item = self.call("GET", f"/api/florist/orders/{order_id}", token=self.florist)["items"][0]
        original = next(line for line in product["components"] if line["allow_substitution"])
        alternate = next(rule for rule in original["substitutions"] if rule["equivalent"])
        proposal = self.call("POST", f"/api/florist/orders/{order_id}/substitutions", 201, token=self.florist,
                             body={"item_id": item["id"], "original_id": original["sku_id"], "replacement_id": alternate["replacement_id"],
                                   "quantity": 1, "reason": "Тестовая замена одного стебля"})
        self.assertEqual(proposal["status"], "pending")
        self.call("POST", f"/api/florist/orders/{order_id}/finish", 409, token=self.florist)
        self.call("POST", f"/api/orders/{order_id}/substitutions/{proposal['id']}/decision", token=customer, body={"accept": True})
        self.call("POST", f"/api/florist/orders/{order_id}/finish", token=self.florist)
        task = self.call("POST", f"/api/admin/orders/{order_id}/handoff", token=self.admin, body={"courier_id": self.courier_id})
        visible = self.call("GET", f"/api/courier/tasks/{order_id}", token=self.courier)
        self.assertEqual(visible["contact_phone"], data["recipient"]["phone"])
        self.assertNotIn("buyer", visible)
        self.assertNotIn("payment", visible)
        delivery = {"event_id": uuid4().hex, "external_id": task["external_id"], "status": "delivered",
                    "occurred_at": datetime.now(timezone.utc).isoformat()}
        self.assertFalse(self.sign_event("/api/webhooks/delivery", delivery, DELIVERY_SECRET)["duplicate"])
        self.assertTrue(self.sign_event("/api/webhooks/delivery", delivery, DELIVERY_SECRET)["duplicate"])
        final = self.call("GET", f"/api/admin/orders/{order_id}", token=self.admin)
        self.assertEqual(final["status"], "delivered")
        self.assertEqual(final["total"], quote["total"])
        self.assertEqual(final["checkout"]["buyer"], data["buyer"])
        self.assertEqual(final["checkout"]["recipient"], data["recipient"])
        self.assertTrue(any(row["state"] == "consumed" for row in final["reservations"]))
        self.assertNotEqual(final["items"][0]["original_recipe"], final["items"][0]["actual_recipe"])
        self.assertEqual(sum(log["status"] == "paid" for log in final["history"]), 1)
        review = self.call("POST", f"/api/orders/{order_id}/review", 201, token=customer, body={"rating": 5, "text": "Красивый букет"})
        self.call("PATCH", f"/api/admin/reviews/{review['id']}", token=self.admin, body={"visible": False})
        self.assertNotIn(review["id"], [review["id"] for review in self.call("GET", "/api/reviews")])
        for _ in range(10):
            notices = self.call("GET", "/api/admin/notifications?limit=100", token=self.admin)
            sent = {notice["event"] for notice in notices if notice["order_id"] == order_id and notice["status"] == "sent"}
            if {"payment_succeeded", "order_confirmed", "order_in_delivery", "order_delivered"} <= sent:
                break
            time.sleep(0.5)
        else:
            self.fail(f"Уведомления не отправлены: {sent}")

    def test_last_slot_is_reserved_once(self):
        interval = self.new_slot(1)
        product = self.product()
        buyers = [self.customer(), self.customer()]
        for token, _ in buyers:
            self.basket(token, product["id"])

        def attempt(buyer):
            token, email = buyer
            return http("POST", "/api/checkout", token=token, body=self.checkout_data(interval["id"], email),
                        headers={"Idempotency-Key": uuid4().hex})

        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = list(executor.map(attempt, buyers))
        self.assertEqual(sorted(status for status, _ in attempts), [201, 409], attempts)
        self.assertNotIn(interval["id"], [slot["id"] for slot in self.call("GET", "/api/delivery/availability?postal_code=190000")["slots"]])
        order_id = next(row["id"] for status, row in attempts if status == 201)
        self.call("POST", f"/api/admin/orders/{order_id}/cancel", token=self.admin, body={"reason": "Тест завершен"})

    def test_last_component_is_reserved_once(self):
        category = self.call("GET", "/api/catalog/categories")[0]
        code = f"test-{uuid4().hex}"
        sku = self.call("POST", "/api/admin/skus", 201, token=self.admin,
                        body={"code": code, "name": "Тестовая упаковка", "kind": "accessory", "unit_price": 500})
        batch = self.call("POST", "/api/admin/inventory/batches", 201, token=self.admin,
                          body={"sku_id": sku["id"], "lot": code, "quantity": 1, "reason": "Тест склада"})
        product = self.call("POST", "/api/admin/products", 201, token=self.admin,
                            body={"category_id": category["id"], "name": f"Тестовый товар {code}",
                                  "description": "Осталась одна штука", "price": 500, "photos": ["/media/flower-card.jpg"],
                                  "components": [{"sku_id": sku["id"], "quantity": 1, "allow_substitution": False}]})
        interval = self.new_slot(3)
        buyers = [self.customer(), self.customer()]
        for token, _ in buyers:
            self.basket(token, product["id"])

        def attempt(buyer):
            token, email = buyer
            return http("POST", "/api/checkout", token=token, body=self.checkout_data(interval["id"], email, "none"),
                        headers={"Idempotency-Key": uuid4().hex})

        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = list(executor.map(attempt, buyers))
        self.assertEqual(sorted(status for status, _ in attempts), [201, 409], attempts)
        inventory = self.call("GET", "/api/admin/inventory", token=self.admin)
        stock = next(row for row in inventory["batches"] if row["id"] == batch["id"])
        self.assertEqual((stock["quantity"], stock["reserved"], stock["available"]), (1, 1, 0))
        self.call("PATCH", f"/api/admin/inventory/batches/{batch['id']}", 409, token=self.admin,
                  body={"quantity": 0, "reason": "Тест корректировки активного резерва"})
        order_id = next(row["id"] for status, row in attempts if status == 201)
        self.call("POST", f"/api/admin/orders/{order_id}/cancel", token=self.admin, body={"reason": "Тест завершен"})
        self.call("PATCH", f"/api/admin/products/{product['id']}/visibility", token=self.admin, body={"active": False})

    def test_expiry_and_late_payment(self):
        buyer, email = self.customer()
        product = self.product()
        slot = self.new_slot(1)
        self.basket(buyer, product["id"])
        checkout = self.checkout_data(slot["id"], email)
        order = self.call("POST", "/api/checkout", 201, token=buyer, body=checkout,
                          headers={"Idempotency-Key": uuid4().hex})
        order_id = order["id"]
        payment = self.call("POST", f"/api/orders/{order_id}/payment", token=buyer)
        subprocess.run(["docker", "compose", "-p", PROJECT, "exec", "-T", "db", "psql", "-v", "ON_ERROR_STOP=1",
                        "-U", "flower_dba", "-d", "flowers", "-c",
                        f"UPDATE orders SET reserve_until=clock_timestamp()-interval '1 second' WHERE id='{order_id}'"],
                       check=True, capture_output=True)
        for _ in range(15):
            state = self.call("GET", f"/api/orders/{order_id}", token=buyer)
            if state["status"] == "cancelled":
                break
            time.sleep(0.35)
        else:
            self.fail("Фоновая обработка не освободила резерв")
        self.assertIn(slot["id"], [interval["id"] for interval in self.call("GET", "/api/delivery/availability?postal_code=190000")["slots"]])
        payload = {"status": "succeeded", "event_id": uuid4().hex}
        url = f"/api/demo/payments/{payment['external_id']}/event"
        self.assertEqual(self.call("POST", url, token=self.admin, body=payload)["status"], "refund_required")
        self.assertTrue(self.call("POST", url, token=self.admin, body=payload)["duplicate"])
        self.assertEqual(self.call("GET", f"/api/orders/{order_id}", token=buyer)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main(verbosity=2)
