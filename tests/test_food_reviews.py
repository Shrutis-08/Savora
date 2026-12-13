import unittest
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import patch

from food_reviews import (
    FoodReviewError,
    get_customer_food_review,
    get_eligible_food_orders,
    get_food_rating_summary,
    get_food_reviews,
    review_document_id,
    submit_food_review,
)


class FakeSnapshot:
    def __init__(self, document_id, data):
        self.id = document_id
        self._data = deepcopy(data)
        self.exists = data is not None

    def to_dict(self):
        return deepcopy(self._data)


class FakeDocumentReference:
    def __init__(self, collection, document_id):
        self.collection = collection
        self.id = document_id

    def get(self, transaction=None):
        self.collection.last_transaction = transaction
        return FakeSnapshot(self.id, self.collection.documents.get(self.id))

    def set(self, data, merge=False):
        if merge:
            current = self.collection.documents.get(self.id, {})
            self.collection.documents[self.id] = {**current, **deepcopy(data)}
        else:
            self.collection.documents[self.id] = deepcopy(data)


class FakeQuery:
    def __init__(self, collection, filters=(), limit=None):
        self.collection = collection
        self.filters = list(filters)
        self.result_limit = limit

    def where(self, field, operator, value):
        return FakeQuery(
            self.collection,
            [*self.filters, (field, operator, value)],
            self.result_limit,
        )

    def order_by(self, field, direction=None):
        self.order_field = field
        self.order_direction = direction
        return self

    def limit(self, count):
        return FakeQuery(self.collection, self.filters, count)

    def get(self):
        matches = []
        for document_id, data in self.collection.documents.items():
            if all(
                operator == "==" and data.get(field) == value
                for field, operator, value in self.filters
            ):
                matches.append(FakeSnapshot(document_id, data))
        matches.sort(
            key=lambda snapshot: snapshot.to_dict().get("created_at", datetime.min.replace(tzinfo=timezone.utc)),
            reverse=True,
        )
        return matches[: self.result_limit]


class FakeCollection:
    def __init__(self):
        self.documents = {}
        self.last_transaction = None

    def document(self, document_id):
        return FakeDocumentReference(self, document_id)

    def where(self, field, operator, value):
        return FakeQuery(self).where(field, operator, value)


class FakeTransaction:
    def set(self, reference, data):
        reference.set(data)


class FakeFirestoreClient:
    def __init__(self):
        self.collections = {}

    def collection(self, name):
        return self.collections.setdefault(name, FakeCollection())

    def transaction(self):
        return FakeTransaction()


class FoodReviewTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeFirestoreClient()
        self.order_id = "SAV-ORDER-1"
        self.customer_uid = "firebase-user-123"
        self.food_id = "sample-food-0"
        self.seller_id = "seller-anitas-kitchen"
        self.client.collection("orders").document(self.order_id).set(
            {
                "customer_uid": self.customer_uid,
                "seller_statuses": {"Anita's Kitchen": "Completed"},
                "created_at": datetime.now(timezone.utc),
                "items": [
                    {
                        "food_id": self.food_id,
                        "name": "Sunday Chicken Thali",
                        "seller": "Anita's Kitchen",
                        "sellerId": self.seller_id,
                        "quantity": 1,
                    }
                ],
            }
        )

    def submit(self, rating=5, text="Fresh, tasty, and comforting."):
        return submit_food_review(
            self.client,
            self.customer_uid,
            self.order_id,
            self.food_id,
            "Sunday Chicken Thali",
            self.seller_id,
            rating,
            text,
        )

    @patch("food_reviews.firestore.transactional", new=lambda function: function)
    def test_submit_persists_verified_review_and_display_data(self):
        submitted = self.submit()

        self.assertEqual(submitted["rating"], 5)
        self.assertEqual(submitted["text"], "Fresh, tasty, and comforting.")
        self.assertEqual(
            get_food_rating_summary(self.client, self.food_id),
            {"average_rating": 5.0, "review_count": 1},
        )
        self.assertEqual(
            get_customer_food_review(self.client, self.customer_uid, self.food_id)["order_id"],
            self.order_id,
        )
        displayed_reviews = get_food_reviews(self.client, self.food_id)
        self.assertEqual(
            displayed_reviews,
            [
                {
                    "rating": 5,
                    "text": "Fresh, tasty, and comforting.",
                    "created_at": submitted["created_at"],
                    "verified_order": True,
                }
            ],
        )
        self.assertNotIn("customer_uid", displayed_reviews[0])
        self.assertNotIn("order_id", displayed_reviews[0])
        stored_review = next(iter(self.client.collection("food_reviews").documents.values()))
        self.assertNotIn("name", stored_review)
        self.assertNotIn("email", stored_review)
        self.assertNotIn("mobile", stored_review)

    @patch("food_reviews.firestore.transactional", new=lambda function: function)
    def test_second_submission_edits_one_review_and_updates_average(self):
        self.submit(5, "Excellent meal.")
        self.submit(2, "The flavour was not for me.")

        self.assertEqual(
            get_food_rating_summary(self.client, self.food_id),
            {"average_rating": 2.0, "review_count": 1},
        )
        self.assertEqual(
            len(self.client.collection("food_reviews").documents),
            1,
        )
        self.assertEqual(
            get_food_reviews(self.client, self.food_id)[0]["text"],
            "The flavour was not for me.",
        )
        self.assertEqual(
            review_document_id(self.customer_uid, self.food_id),
            next(iter(self.client.collection("food_reviews").documents)),
        )

    @patch("food_reviews.firestore.transactional", new=lambda function: function)
    def test_requires_matching_customer_completed_order_and_order_item(self):
        order = self.client.collection("orders").document(self.order_id)
        original_order = order.get().to_dict()
        invalid_orders = [
            {**original_order, "customer_uid": "another-customer"},
            {**original_order, "seller_statuses": {"Anita's Kitchen": "Preparing"}},
            {
                **original_order,
                "items": [{**original_order["items"][0], "sellerId": "another-seller"}],
            },
        ]
        expected_messages = (
            "Only the customer",
            "after its order is completed",
            "not part of that order",
        )

        for invalid_order, expected_message in zip(invalid_orders, expected_messages):
            with self.subTest(expected_message=expected_message):
                order.set(invalid_order)
                with self.assertRaisesRegex(FoodReviewError, expected_message):
                    self.submit()
                self.assertEqual(self.client.collection("food_reviews").documents, {})
                self.assertEqual(
                    self.client.collection("food_rating_summaries").documents,
                    {},
                )
        order.set(original_order)

    def test_validates_rating_and_short_review(self):
        with self.assertRaisesRegex(FoodReviewError, "1 to 5"):
            self.submit(rating=6)
        with self.assertRaisesRegex(FoodReviewError, "short review"):
            self.submit(text="   ")
        with self.assertRaisesRegex(FoodReviewError, "500 characters"):
            self.submit(text="x" * 501)

    def test_only_customer_owned_completed_orders_are_returned(self):
        eligible = get_eligible_food_orders(
            self.client,
            self.customer_uid,
            self.food_id,
            self.seller_id,
        )
        self.assertEqual([order["order_id"] for order in eligible], [self.order_id])
        self.assertEqual(
            get_eligible_food_orders(self.client, "another-customer", self.food_id, self.seller_id),
            [],
        )


if __name__ == "__main__":
    unittest.main()
