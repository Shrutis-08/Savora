# Savora

Savora is a Streamlit prototype for discovering homemade meals and neighbourhood home chefs in Ahilyanagar, Maharashtra.

## Run locally

```powershell
cd C:\Users\HP\Projects\savora
python -m pip install -r requirements.txt
streamlit run app.py
```

The homepage includes dish and home-chef search, category and dietary filters, mood-based recommendations, the “Find Something Delicious” section, budget picks, favourites, and sample navigation. The Explore Food page adds dish/seller search, category, vegetarian, and budget filters, plus popularity and price sorting. Seller profiles show sample introductions, locations, reviews, availability, and menus. The cart supports quantities and a staged checkout with customer detail validation, review/edit, Firestore order confirmation, and order history. Checkout details are collected only during checkout and are not displayed in food listings or the seller order workspace. Details can be explicitly remembered for reuse during the current session.

### Configure Firestore

Install the requirements, then add a `[firebase_service_account]` TOML section containing the fields from a Firebase Admin service-account JSON file and a `firebase_web_api_key` value to your private Streamlit secrets file (`.streamlit/secrets.toml`, relative to the project root) or deployment secrets. Enable Email/Password under Firebase Authentication providers. The web API key is used only for Firebase Authentication; the Admin service-account key remains server-side. Do not paste the service-account JSON object directly into TOML, commit secrets, or share the private key. The app reuses an existing default Firebase Admin app when present; otherwise, it initializes one from these secrets.

Customers can browse and build a cart without signing in, but must sign in before placing an order. New orders store the verified Firebase Authentication UID as `customer_uid`. Reviews are saved to `food_reviews`; aggregate totals are transactionally maintained in `food_rating_summaries`. Review document IDs are derived from the customer UID and food ID, allowing one editable review per customer and food item. The server verifies the order owner, food/seller match, and completed seller status inside the same Firestore transaction as the review write. Review records do not include customer names, email addresses, or phone numbers, and the customer-facing review list never returns the internal UID or order ID. Existing orders without a verified customer UID cannot be used to submit reviews; order history, lookup, cart, favourites, and reorder behavior remain available.

Deploy the composite index in `firestore.indexes.json` for the food review list. If the Firebase project already has other composite indexes, merge this index into the existing index configuration before deploying it. The app accesses Firestore through the server-side Firebase Admin SDK; do not expose service-account credentials or allow untrusted clients to write review or summary documents.

Run the focused review tests with `python -m unittest discover -s tests -v`.

New orders are created in the `orders` collection with create-only writes, so retries do not overwrite order details; seller status changes and eligible cancellations transactionally update the existing order's status fields. New order item snapshots include a stable `sellerId` alongside the seller name; existing orders without `sellerId` remain supported.

My Orders lists orders placed in the current session and listens for live status changes on each active Firestore order document. Completed orders can be reordered from the current menu: available items are matched to their original food and seller, quantities are added to the existing cart, and the cart uses current menu prices. Missing, unavailable, or ambiguous items are skipped and identified. To retrieve an order from another session, customers enter its order ID and checkout mobile number. Keep the order ID private; this lookup is not a replacement for Firebase Authentication. Customers can cancel only while every seller status is Pending. The Seller Dashboard (Demo) listens for its Firestore orders and saves status changes to those same order documents; menu editing, image uploads, availability controls, and seller profile editing remain session-only. No payment is processed and no real delivery is arranged. Delivery charges shown in the demo are sample amounts only.

The homepage's Special Features cards open working prototypes for group ordering (create/join by session code and build a combined meal summary), budget-based meal filtering and sorting, local home-chef and menu discovery, and neighbourhood food gems. These features reuse the sample food and seller listings and remain temporary session data.

The customer profile and settings are available from the profile icon and bottom navigation. They support a demo profile and picture, multiple editable addresses, food and seller favourites, discovery preferences, and session-only notification settings. Preference filtering can be enabled for Home and Explore. Use fictional information only; none of these profile details are sent to a service or saved to a database.
