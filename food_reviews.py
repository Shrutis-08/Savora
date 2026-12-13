from datetime import datetime, timezone
from hashlib import sha256

from firebase_admin import firestore
from firebase_admin.exceptions import FirebaseError
from google.api_core.exceptions import GoogleAPICallError


class FoodReviewError(Exception):
    pass


def review_document_id(customer_uid, food_id):
    identity = f"{customer_uid}\0{food_id}".encode("utf-8")
    return sha256(identity).hexdigest()


def _completed_seller_status(order_data, seller_name):
    seller_statuses = order_data.get("seller_statuses")
    if isinstance(seller_statuses, dict) and seller_name in seller_statuses:
        status = seller_statuses[seller_name]
    else:
        status = order_data.get("status", "Pending")
    if status == "Delivered":
        status = "Completed"
    return status


def submit_food_review(
    client,
    customer_uid,
    order_id,
    food_id,
    food_name,
    seller_id,
    rating,
    review_text,
):
    if not customer_uid or not order_id or not food_id or not seller_id:
        raise FoodReviewError("A signed-in customer, order, food, and seller are required.")
    if type(rating) is not int or not 1 <= rating <= 5:
        raise FoodReviewError("Choose a rating from 1 to 5 stars.")
    if not isinstance(review_text, str) or not review_text.strip():
        raise FoodReviewError("Write a short review before submitting.")
    review_text = review_text.strip()
    if len(review_text) > 500:
        raise FoodReviewError("Reviews must be 500 characters or fewer.")

    order_ref = client.collection("orders").document(order_id)
    review_ref = client.collection("food_reviews").document(
        review_document_id(customer_uid, food_id)
    )
    summary_ref = client.collection("food_rating_summaries").document(food_id)
    now = datetime.now(timezone.utc)
    transaction = client.transaction()

    @firestore.transactional
    def save_review(transaction):
        order_snapshot = order_ref.get(transaction=transaction)
        review_snapshot = review_ref.get(transaction=transaction)
        summary_snapshot = summary_ref.get(transaction=transaction)

        if not order_snapshot.exists:
            raise FoodReviewError("That order could not be found.")
        order_data = order_snapshot.to_dict() or {}
        if order_data.get("customer_uid") != customer_uid:
            raise FoodReviewError("Only the customer who placed this order can review it.")

        matching_item = next(
            (
                item
                for item in order_data.get("items", [])
                if item.get("food_id") == food_id
                and item.get("sellerId") == seller_id
            ),
            None,
        )
        if matching_item is None:
            raise FoodReviewError("This food item is not part of that order.")
        seller_name = matching_item.get("seller")
        if not seller_name or _completed_seller_status(order_data, seller_name) != "Completed":
            raise FoodReviewError("You can review this food after its order is completed.")

        existing_review = review_snapshot.to_dict() if review_snapshot.exists else None
        if existing_review and existing_review.get("customer_uid") != customer_uid:
            raise FoodReviewError("This review is not available to edit.")

        summary = summary_snapshot.to_dict() if summary_snapshot.exists else {}
        review_count = summary.get("review_count", 0)
        rating_sum = summary.get("rating_sum", 0)
        if (
            type(review_count) is not int
            or review_count < 0
            or type(rating_sum) is not int
            or rating_sum < 0
        ):
            raise FoodReviewError("The saved rating summary is invalid. Please contact support.")

        created_at = now
        if existing_review:
            existing_rating = existing_review.get("rating")
            if type(existing_rating) is not int or not 1 <= existing_rating <= 5:
                raise FoodReviewError("The saved review is invalid. Please contact support.")
            if review_count < 1 or rating_sum < existing_rating:
                raise FoodReviewError("The saved rating summary is inconsistent.")
            rating_sum += rating - existing_rating
            created_at = existing_review.get("created_at", now)
        else:
            review_count += 1
            rating_sum += rating

        transaction.set(
            review_ref,
            {
                "customer_uid": customer_uid,
                "food_id": food_id,
                "food_name": food_name,
                "seller_id": seller_id,
                "order_id": order_id,
                "rating": rating,
                "text": review_text,
                "created_at": created_at,
                "updated_at": now,
            },
        )
        transaction.set(
            summary_ref,
            {
                "food_id": food_id,
                "seller_id": seller_id,
                "rating_sum": rating_sum,
                "review_count": review_count,
                "updated_at": now,
            },
        )
        return {
            "rating": rating,
            "text": review_text,
            "order_id": order_id,
            "created_at": created_at,
            "updated_at": now,
        }

    try:
        return save_review(transaction)
    except FoodReviewError:
        raise
    except (FirebaseError, GoogleAPICallError) as error:
        raise FoodReviewError(
            "Firestore could not save your review. Check your connection and try again."
        ) from error


def get_food_rating_summary(client, food_id):
    try:
        snapshot = client.collection("food_rating_summaries").document(food_id).get()
    except (FirebaseError, GoogleAPICallError) as error:
        raise FoodReviewError(
            "Firestore could not load food ratings. Check your connection and try again."
        ) from error
    if not snapshot.exists:
        return {"average_rating": None, "review_count": 0}

    summary = snapshot.to_dict() or {}
    review_count = summary.get("review_count", 0)
    rating_sum = summary.get("rating_sum", 0)
    if (
        type(review_count) is not int
        or review_count < 1
        or type(rating_sum) is not int
        or not review_count <= rating_sum <= review_count * 5
    ):
        raise FoodReviewError("The saved rating summary is invalid. Please contact support.")
    return {
        "average_rating": round(rating_sum / review_count, 1),
        "review_count": review_count,
    }


def get_food_reviews(client, food_id, limit=20):
    try:
        snapshots = (
            client.collection("food_reviews")
            .where("food_id", "==", food_id)
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(limit)
            .get()
        )
    except (FirebaseError, GoogleAPICallError) as error:
        raise FoodReviewError(
            "Firestore could not load customer reviews. Check your connection and try again."
        ) from error

    reviews = []
    for snapshot in snapshots:
        review = snapshot.to_dict() or {}
        rating = review.get("rating")
        text = review.get("text")
        if (
            type(rating) is not int
            or not 1 <= rating <= 5
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 500
        ):
            continue
        reviews.append(
            {
                "rating": rating,
                "text": text,
                "created_at": review.get("created_at"),
                "verified_order": True,
            }
        )
    return reviews


def get_customer_food_review(client, customer_uid, food_id):
    try:
        snapshot = client.collection("food_reviews").document(
            review_document_id(customer_uid, food_id)
        ).get()
    except (FirebaseError, GoogleAPICallError) as error:
        raise FoodReviewError(
            "Firestore could not load your review. Check your connection and try again."
        ) from error
    if not snapshot.exists:
        return None

    review = snapshot.to_dict() or {}
    if review.get("customer_uid") != customer_uid:
        raise FoodReviewError("This review is not available to edit.")
    rating = review.get("rating")
    text = review.get("text")
    order_id = review.get("order_id")
    if (
        type(rating) is not int
        or not 1 <= rating <= 5
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > 500
        or not isinstance(order_id, str)
    ):
        raise FoodReviewError("The saved review is invalid. Please contact support.")
    return {
        "rating": rating,
        "text": text,
        "order_id": order_id,
    }


def get_eligible_food_orders(client, customer_uid, food_id, seller_id):
    try:
        snapshots = (
            client.collection("orders")
            .where("customer_uid", "==", customer_uid)
            .get()
        )
    except (FirebaseError, GoogleAPICallError) as error:
        raise FoodReviewError(
            "Firestore could not load completed orders. Check your connection and try again."
        ) from error

    eligible_orders = []
    for snapshot in snapshots:
        order_data = snapshot.to_dict() or {}
        matching_items = [
            item
            for item in order_data.get("items", [])
            if item.get("food_id") == food_id and item.get("sellerId") == seller_id
        ]
        if not any(
            item.get("seller")
            and _completed_seller_status(order_data, item["seller"]) == "Completed"
            for item in matching_items
        ):
            continue
        eligible_orders.append(
            {
                "order_id": snapshot.id,
                "created_at": order_data.get("created_at"),
            }
        )

    def order_timestamp(order):
        created_at = order["created_at"]
        if not isinstance(created_at, datetime):
            return float("-inf")
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return created_at.timestamp()

    eligible_orders.sort(key=order_timestamp, reverse=True)
    return eligible_orders
