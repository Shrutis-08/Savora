import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from html import escape
import logging
from pathlib import Path
from queue import Empty, Queue
import re
from uuid import uuid4

import firebase_admin
from firebase_admin import auth as firebase_admin_auth
from firebase_admin import credentials, firestore
from firebase_admin.exceptions import FirebaseError
from google.auth.exceptions import GoogleAuthError
from google.api_core.exceptions import AlreadyExists, GoogleAPICallError
from google.cloud.firestore_v1.field_path import FieldPath
from streamlit.errors import StreamlitSecretNotFoundError
import streamlit as st

from firebase_auth import FirebaseAuthError, refresh_id_token, sign_in_with_email_password
from food_reviews import (
    FoodReviewError,
    get_customer_food_review,
    get_eligible_food_orders,
    get_food_rating_summary,
    get_food_reviews,
    submit_food_review,
)


st.set_page_config(
    page_title="Savora | Your Cravings, Our Delivery",
    page_icon="🍲",
    layout="wide",
    initial_sidebar_state="collapsed",
)

SAMPLE_DELIVERY_CHARGE = 30
FOOD_REVIEW_SUBMISSIONS_ENABLED = False
ORDER_TRACKER_STAGES = ("Order Placed", "Order Accepted", "Preparing", "Completed")
SELLER_STATUS_TRANSITIONS = {
    "Pending": ("Accepted", "Rejected"),
    "Accepted": ("Preparing", "Rejected"),
    "Preparing": ("Ready", "Completed", "Rejected"),
    "Ready": ("Completed", "Rejected"),
    "Completed": (),
    "Rejected": (),
    "Cancelled": (),
}
SELLER_ORDER_QUERY_STATUSES = [
    "Pending",
    "Accepted",
    "Preparing",
    "Ready",
    "Completed",
    "Rejected",
    "Cancelled",
]


class OrderStorageError(Exception):
    pass


FOODS = [
    {
        "name": "Sunday Chicken Thali",
        "seller": "Anita's Kitchen",
        "sellerId": "seller-anitas-kitchen",
        "category": "Lunch",
        "price": 149,
        "rating": "4.9",
        "time": "25–30 min",
        "image": "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/a3/Chicken_Thali_Kolhapuri.jpg/960px-Chicken_Thali_Kolhapuri.jpg",
        "photo_credit": {
            "name": "Sureshkhole",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Chicken_Thali_Kolhapuri.jpg",
        },
        "tag": "Bestseller",
        "description": "A comforting Sunday spread with chicken curry, rice, and homestyle sides.",
        "vegetarian": False,
        "rating_value": 4.9,
        "availability": "Available today",
    },
    {
        "name": "Paneer Tikka Bowl",
        "seller": "Maa's Rasoi",
        "sellerId": "seller-maas-rasoi",
        "category": "Vegetarian",
        "price": 129,
        "rating": "4.8",
        "time": "20–25 min",
        "image": "https://upload.wikimedia.org/wikipedia/commons/a/a5/Malai_Paneer_Tikka%2C_PK_007.jpg",
        "photo_credit": {
            "name": "PallaviKhale",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Malai_Paneer_Tikka,_PK_007.jpg",
        },
        "tag": "Veg favourite",
        "description": "Tender paneer tikka served with fresh, satisfying vegetarian sides.",
        "vegetarian": True,
        "rating_value": 4.8,
        "availability": "Available today",
    },
    {
        "name": "Poha & Masala Chai",
        "seller": "Sunrise Dabba",
        "sellerId": "seller-sunrise-dabba",
        "category": "Breakfast",
        "price": 59,
        "rating": "4.7",
        "time": "15–20 min",
        "image": "https://thumb.wikimedia.org/wikipedia/commons/thumb/1/19/Poha_4.jpg/960px-Poha_4.jpg",
        "photo_credit": {
            "name": "Gannu03",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Poha_4.jpg",
        },
        "tag": "Fresh this morning",
        "description": "A light, freshly made poha paired with a cup of masala chai.",
        "vegetarian": True,
        "rating_value": 4.7,
        "availability": "Available today",
    },
    {
        "name": "Gharacha Mini Thali",
        "seller": "Gharacha Swad",
        "sellerId": "seller-gharacha-swad",
        "category": "Thalis",
        "price": 179,
        "rating": "4.9",
        "time": "30–35 min",
        "image": "https://thumb.wikimedia.org/wikipedia/commons/thumb/c/c5/Vegetarian_Thali_4.jpg/960px-Vegetarian_Thali_4.jpg",
        "photo_credit": {
            "name": "Ganesh Mohan T",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Vegetarian_Thali_4.jpg",
        },
        "tag": "Local favourite",
        "description": "A mini thali of familiar Gharacha Swad favourites, made fresh.",
        "vegetarian": True,
        "rating_value": 4.9,
        "availability": "Available today",
    },
    {
        "name": "Crispy Kanda Bhaji",
        "seller": "Tapri Specials",
        "sellerId": "seller-tapri-specials",
        "category": "Snacks",
        "price": 79,
        "rating": "4.6",
        "time": "15–20 min",
        "image": "https://thumb.wikimedia.org/wikipedia/commons/thumb/b/b1/Onion_Pakora_01.jpg/960px-Onion_Pakora_01.jpg",
        "photo_credit": {
            "name": "Marajozkee",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Onion_Pakora_01.jpg",
        },
        "tag": "Just-made",
        "description": "Crisp onion fritters, prepared to order for a savoury snack.",
        "vegetarian": True,
        "rating_value": 4.6,
        "availability": "Available today",
    },
    {
        "name": "Paneer Pulao Bowl",
        "seller": "Spice & Soul",
        "sellerId": "seller-spice-and-soul",
        "category": "Dinner",
        "price": 129,
        "rating": "4.8",
        "time": "25–30 min",
        "image": "https://upload.wikimedia.org/wikipedia/commons/a/a4/Paneer_pulao_and_raita.jpg",
        "photo_credit": {
            "name": "Shruti1493",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Paneer_pulao_and_raita.jpg",
        },
        "tag": "Comfort food",
        "description": "A hearty paneer pulao bowl with warming spices and homestyle flavour.",
        "vegetarian": True,
        "rating_value": 4.8,
        "availability": "Available today",
    },
    {
        "name": "Kesar Ukadiche Modak",
        "seller": "Gharacha Swad",
        "sellerId": "seller-gharacha-swad",
        "category": "Sweets",
        "price": 99,
        "rating": "4.9",
        "time": "20–25 min",
        "image": "https://thumb.wikimedia.org/wikipedia/commons/thumb/0/02/Sweet_Modak_4.jpg/960px-Sweet_Modak_4.jpg",
        "photo_credit": {
            "name": "Yakshitha",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Sweet_Modak_4.jpg",
        },
        "tag": "Made in small batches",
        "description": "Soft, steamed modaks filled with coconut, jaggery, and a hint of saffron.",
        "vegetarian": True,
        "rating_value": 4.9,
        "availability": "Available today",
    },
    {
        "name": "Mini Idli Breakfast",
        "seller": "Sunrise Dabba",
        "sellerId": "seller-sunrise-dabba",
        "category": "Breakfast",
        "price": 45,
        "rating": "4.8",
        "time": "15–20 min",
        "image": "https://commons.wikimedia.org/wiki/Special:FilePath/Idli_Sambhar.jpg?width=900",
        "photo_credit": {
            "name": "Soumya Dey",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Idli_Sambar.JPG",
        },
        "tag": "A gentle morning start",
        "description": "Soft mini idlis with a mild, freshly made sambar and coconut chutney.",
        "vegetarian": True,
        "rating_value": 4.8,
        "availability": "Available today",
    },
    {
        "name": "Mumbai Masala Pav",
        "seller": "Tapri Specials",
        "sellerId": "seller-tapri-specials",
        "category": "Street Food",
        "price": 89,
        "rating": "4.8",
        "time": "15–20 min",
        "image": "https://commons.wikimedia.org/wiki/Special:FilePath/Masala_Pav.jpg?width=900",
        "photo_credit": {
            "name": "Vsk2701",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Masala_Pav.jpg",
        },
        "tag": "Street-food gem",
        "description": "Buttery pav with a generous serving of slow-cooked, spiced vegetables.",
        "vegetarian": True,
        "rating_value": 4.8,
        "availability": "Available today",
    },
    {
        "name": "Sunday Egg Curry",
        "seller": "Anita's Kitchen",
        "sellerId": "seller-anitas-kitchen",
        "category": "Dinner",
        "price": 119,
        "rating": "4.7",
        "time": "25–30 min",
        "image": "https://thumb.wikimedia.org/wikipedia/commons/thumb/f/fb/Egg_curry_Indian_style.jpg/960px-Egg_curry_Indian_style.jpg",
        "photo_credit": {
            "name": "Nayan j Nath",
            "license": "CC BY-SA 4.0",
            "url": "https://commons.wikimedia.org/wiki/File:Egg_curry_Indian_style.jpg",
        },
        "tag": "Comfort food",
        "description": "A homestyle egg curry with fragrant rice and freshly ground spices.",
        "vegetarian": False,
        "rating_value": 4.7,
        "availability": "Available today",
    },
]

SELLERS = [
    {
        "name": "Anita's Kitchen",
        "sellerId": "seller-anitas-kitchen",
        "specialty": "Everyday Maharashtrian meals",
        "rating": "4.9",
        "meals": "12 dishes today",
        "image": "https://images.unsplash.com/photo-1556911220-e15b29be8c8f?auto=format&fit=crop&w=900&q=85",
        "initials": "AK",
        "description": "Fresh Maharashtrian meals, cooked in small batches every day.",
        "location": "Maliwada, Ahilyanagar",
        "reviews": "48 sample reviews",
        "review_snippets": ["Just like a Sunday lunch at home.", "Fresh, generous portions and lovely flavours."],
    },
    {
        "name": "Maa's Rasoi",
        "sellerId": "seller-maas-rasoi",
        "specialty": "Vegetarian comfort classics",
        "rating": "4.8",
        "meals": "8 dishes today",
        "image": "https://images.unsplash.com/photo-1556910103-1c02745aae4d?auto=format&fit=crop&w=900&q=85",
        "initials": "MR",
        "description": "Vegetarian comfort classics with the warmth of a family kitchen.",
        "location": "Savedi, Ahilyanagar",
        "reviews": "36 sample reviews",
        "review_snippets": ["The paneer bowl was fresh and full of flavour.", "A new favourite for weekday lunches."],
    },
    {
        "name": "Sunrise Dabba",
        "sellerId": "seller-sunrise-dabba",
        "specialty": "Breakfast made with love",
        "rating": "4.7",
        "meals": "6 dishes today",
        "image": "https://images.unsplash.com/photo-1556911261-6bd341186b2f?auto=format&fit=crop&w=900&q=85",
        "initials": "SD",
        "description": "Breakfast favourites made fresh each morning.",
        "location": "Kedgaon, Ahilyanagar",
        "reviews": "29 sample reviews",
        "review_snippets": ["A warm, comforting breakfast to start the day.", "The poha tastes just like home."],
    },
    {
        "name": "Gharacha Swad",
        "sellerId": "seller-gharacha-swad",
        "specialty": "Thalis & festive sweets",
        "rating": "4.9",
        "meals": "9 dishes today",
        "image": "https://images.unsplash.com/photo-1556911220-bff31c812dba?auto=format&fit=crop&w=900&q=85",
        "initials": "GS",
        "description": "Traditional thalis and festive treats from our home to yours.",
        "location": "Bhingar, Ahilyanagar",
        "reviews": "42 sample reviews",
        "review_snippets": ["Beautifully made sweets and a lovely thali.", "The modaks were soft and delicious."],
    },
    {
        "name": "Tapri Specials",
        "sellerId": "seller-tapri-specials",
        "specialty": "Street-food favourites",
        "rating": "4.7",
        "meals": "7 dishes today",
        "image": "https://images.unsplash.com/photo-1556910103-1c02745aae4d?auto=format&fit=crop&w=900&q=85",
        "initials": "TS",
        "description": "Local street-food favourites, freshly prepared by a neighbourhood cook.",
        "location": "Market Yard, Ahilyanagar",
        "reviews": "31 sample reviews",
        "review_snippets": ["Crispy, savoury, and freshly prepared.", "A tasty local snack worth sharing."],
    },
    {
        "name": "Spice & Soul",
        "sellerId": "seller-spice-and-soul",
        "specialty": "Hearty bowls & pulao",
        "rating": "4.8",
        "meals": "5 dishes today",
        "image": "https://images.unsplash.com/photo-1556911261-6bd341186b2f?auto=format&fit=crop&w=900&q=85",
        "initials": "SS",
        "description": "Filling bowls and fragrant pulao for an easy, comforting meal.",
        "location": "Tarapur, Ahilyanagar",
        "reviews": "22 sample reviews",
        "review_snippets": ["A filling bowl with comforting spices.", "The pulao was fragrant and satisfying."],
    },
]

CATEGORIES = [
    ("🍛", "Thalis", "Sunday Chicken Thali"),
    ("🥗", "Vegetarian", "Paneer Tikka Bowl"),
    ("🍳", "Breakfast", "Poha & Masala Chai"),
    ("🍱", "Lunch", "Sunday Chicken Thali"),
    ("🥘", "Dinner", "Paneer Pulao Bowl"),
    ("🥟", "Snacks", "Crispy Kanda Bhaji"),
    ("🍮", "Sweets", "Kesar Ukadiche Modak"),
    ("🌮", "Street Food", "Mumbai Masala Pav"),
]

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@500;600;700;800&display=swap');

    :root {
        --cream: #F7F8FF;
        --paper: #FFFFFF;
        --ink: #1D2340;
        --muted: #68708A;
        --terracotta: #6C63FF;
        --terracotta-dark: #5146D8;
        --accent: #22D3EE;
        --orange: #8B5CF6;
        --line: #E5E7F5;
        --sage: #EDEBFF;
        --sage-text: #5B55B8;
    }

    .stApp { background:var(--cream); color:var(--ink); }
    [data-testid="stHeader"], #MainMenu, footer, [data-testid="stSidebar"] { display:none !important; }
    .block-container { max-width:1280px; padding:1.15rem 2rem 7rem; }
    p, span, label, div { font-family:'DM Sans',sans-serif; }
    h1, h2, h3 { font-family:'Manrope',sans-serif !important; color:var(--ink) !important; }
    a, a:visited, [data-testid="stMarkdownContainer"] a { color:var(--terracotta-dark) !important; text-decoration:none; }

    .site-header { display:flex; align-items:center; justify-content:space-between; gap:18px; padding:4px 0 16px; }
    .brand { display:flex; align-items:center; flex:0 1 190px; color:var(--ink) !important; }
    .brand-logo { display:block; width:100%; height:auto; }
    .header-note { color:var(--muted); font-size:12px; }
    .header-note strong { display:block; margin-top:3px; color:var(--ink); font-size:14px; }
    .hero { position:relative; display:flex; align-items:center; min-height:320px; padding:42px 6%; overflow:hidden; border-radius:30px; background:linear-gradient(90deg,rgba(35,29,25,.86),rgba(48,42,37,.58) 48%,rgba(48,42,37,.08)),url('https://images.unsplash.com/photo-1546833999-b9f581a1996d?auto=format&fit=crop&w=1700&q=90') center 53%/cover; box-shadow:0 18px 42px #35251F1a; }
    .hero-content { max-width:600px; }
    .eyebrow { color:#F5D8C6; font-size:11px; font-weight:800; letter-spacing:.13em; text-transform:uppercase; }
    .hero h1 { margin:14px 0 12px; max-width:560px; color:#fff !important; font-size:clamp(36px,5vw,58px); line-height:1.03; letter-spacing:-2.3px; }
    .hero p { margin:0; max-width:460px; color:#FFF8ED; font-size:15px; font-weight:600; line-height:1.65; }
    .hero-copy { margin-top:5px !important; color:#FFF8ED !important; font-size:13px !important; font-weight:400 !important; }
    .section-heading { display:flex; justify-content:space-between; align-items:end; margin:34px 0 14px; }
    .section-kicker { color:var(--terracotta-dark); font-size:10px; font-weight:800; letter-spacing:.13em; text-transform:uppercase; }
    .section-heading h2 { margin:4px 0 0; font-size:23px; letter-spacing:-.6px; }
    .section-copy { margin:4px 0 0; color:var(--ink); font-size:13px; }

    [data-testid="stSelectbox"] { margin:0; }
    [data-testid="stSelectbox"] [data-baseweb="select"] > div { min-height:43px; border-color:var(--line); border-radius:13px; background:var(--paper); }
    [data-testid="stSelectbox"] [data-baseweb="select"] div,
    [data-testid="stSelectbox"] [data-baseweb="select"] input { color:var(--ink) !important; }
    [data-testid="stCheckbox"] label,
    [data-testid="stCheckbox"] label * { color:var(--ink) !important; }
    [data-testid="stCheckbox"] label { display:flex; align-items:center; gap:.6rem; }
    [data-testid="stCheckbox"] input[type="checkbox"] { accent-color:var(--terracotta); }
    [data-testid="stCheckbox"] [data-baseweb="checkbox"] { flex:none; }
    [data-testid="stCheckbox"] [data-baseweb="checkbox"] > span {
        border:2px solid #000 !important;
        background:#fff !important;
    }
    [data-testid="stCheckbox"] [data-baseweb="checkbox"]:has(input:checked) > span {
        border-color:var(--terracotta) !important;
        background:var(--terracotta) !important;
    }
    [data-testid="stCheckbox"] [data-baseweb="checkbox"]:has(input:checked) svg { color:#fff !important; fill:#fff !important; }
    [data-testid="stCheckbox"] [data-baseweb="checkbox"]:has(input:focus-visible) > span { outline:2px solid var(--terracotta); outline-offset:2px; }
    .st-key-customer_details_form [data-testid="stCheckbox"] {
        margin:0;
        padding:8px 10px;
        border:1px solid var(--line);
        border-radius:12px;
        background:var(--paper);
        transition:border-color .15s ease,background .15s ease;
    }
    .st-key-customer_details_form [data-testid="stCheckbox"]:has(input[type="checkbox"]:checked) {
        border-color:var(--terracotta);
        background:#F8F1E7;
    }
    [data-testid="stRadio"] label,
    [data-testid="stRadio"] label * { color:var(--ink) !important; }
    [data-testid="stRadio"] input[type="radio"] { accent-color:var(--terracotta); }
    .st-key-checkout_fulfillment [data-testid="stRadio"] label:has(input[type="radio"]) {
        padding:8px 12px;
        border:1px solid var(--line);
        border-radius:12px;
        background:var(--paper);
        transition:border-color .15s ease,background .15s ease;
    }
    .st-key-checkout_fulfillment [data-testid="stRadio"] label:has(input[type="radio"]:checked) {
        border-color:var(--terracotta);
        background:#F8F1E7;
        color:var(--terracotta-dark) !important;
    }
    [data-testid="stWidgetLabel"],
    [data-testid="stWidgetLabel"] *,
    [data-testid="stCaptionContainer"],
    [data-testid="stCaptionContainer"] *,
    [data-testid="stAlert"] p { color:var(--ink) !important; }
    [data-testid="stTextInput"] { margin:8px 0 12px; }
    [data-testid="stTextInput"] input,
    [data-testid="stTextArea"] textarea,
    [data-testid="stNumberInput"] input { min-height:48px; border:1px solid #E2D5C6 !important; border-radius:13px !important; background:var(--paper) !important; color:var(--ink) !important; padding:0 14px !important; box-shadow:0 4px 16px #35251F08; }
    [data-testid="stTextArea"] textarea { padding:12px 14px !important; }
    [data-testid="stTextInput"] input:focus { border-color:#C65D3B !important; box-shadow:0 0 0 2px #C65D3B22; }
    [data-testid="stTextInput"] input::placeholder,
    [data-testid="stTextArea"] textarea::placeholder { color:#75675B !important; opacity:1; }
    [data-testid="stButton"] button { min-height:42px; border:1px solid #E2D5C6; border-radius:13px; background:var(--paper); color:var(--ink); font-weight:700; }
    [data-testid="stButton"] button:hover { border-color:#C65D3B; background:#F7F1E8; color:#285943; }
    [data-testid="stButton"] button[kind="primary"] { border-color:#285943; background:#285943; color:#fff; }
    [data-testid="stButton"] button[kind="primary"]:hover { border-color:#1D4534; background:#1D4534; color:#fff; }
    [data-testid="stButton"] button:disabled,
    [data-testid="stButton"] button[disabled] { border-color:#E2D5C6 !important; background:#E5EDE2 !important; color:#75675B !important; opacity:1 !important; cursor:not-allowed; }
    [data-testid="stButton"] button:focus { box-shadow:0 0 0 2px #C65D3B44; }
    [data-testid="stButton"] button p { color:inherit; font-size:12px; }
    [data-testid="stFormSubmitButton"] button {
        min-height:42px;
        border:1px solid #E2D5C6;
        border-radius:13px;
        background:var(--paper);
        color:var(--ink);
        font-weight:700;
    }
    [data-testid="stFormSubmitButton"] button p { color:inherit !important; }
    [data-testid="stFormSubmitButton"] button:hover:not(:disabled) {
        border-color:var(--terracotta);
        background:#F7F1E8;
        color:var(--terracotta-dark);
    }
    [data-testid="stFormSubmitButton"] button:focus-visible {
        outline:2px solid var(--terracotta);
        outline-offset:2px;
        box-shadow:0 0 0 2px #C65D3B44;
    }
    [data-testid="stFormSubmitButton"] button:disabled,
    [data-testid="stFormSubmitButton"] button[disabled],
    [data-testid="stFormSubmitButton"] button[aria-busy="true"] {
        border-color:#E2D5C6 !important;
        background:#E5EDE2 !important;
        color:#75675B !important;
        opacity:1 !important;
        cursor:not-allowed;
    }
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"] {
        min-height:42px;
        border:1px solid var(--terracotta) !important;
        border-radius:13px;
        background:var(--terracotta) !important;
        color:#fff !important;
        font-weight:700;
    }
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"] p { color:inherit !important; }
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"]:hover:not(:disabled) {
        border-color:#285943 !important;
        background:#285943 !important;
        color:#fff !important;
    }
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"]:focus-visible {
        outline:2px solid var(--terracotta);
        outline-offset:2px;
        box-shadow:0 0 0 3px #C65D3B44;
    }
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"]:disabled,
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"][aria-busy="true"] {
        border-color:#E2D5C6 !important;
        background:#E5EDE2 !important;
        color:#75675B !important;
        opacity:1;
        cursor:not-allowed;
    }
    [data-testid="stFileUploader"] button {
        border:1px solid var(--terracotta) !important;
        background:var(--terracotta) !important;
        color:#fff !important;
        font-weight:700;
    }
    [data-testid="stFileUploader"] button p { color:inherit !important; }
    [data-testid="stFileUploader"] button:hover:not(:disabled) {
        border-color:#285943 !important;
        background:#285943 !important;
        color:#fff !important;
    }
    [data-testid="stFileUploader"] button:focus-visible {
        outline:2px solid var(--terracotta);
        outline-offset:2px;
    }
    [data-testid="stFileUploader"] button:disabled {
        border-color:#E2D5C6 !important;
        background:#E5EDE2 !important;
        color:#75675B !important;
        opacity:1;
    }
    .quick-row [data-testid="stButton"] button { min-height:38px; border-radius:999px; }
    .quick-row [data-testid="stButton"] button[kind="primary"] { border-color:var(--terracotta); background:var(--terracotta); color:#fff; }
    .category-card { overflow:hidden; border:1px solid var(--line); border-radius:20px; background:var(--paper); text-align:center; box-shadow:0 5px 16px #35251F08; transition:transform .18s ease, box-shadow .18s ease; }
    .category-card:hover { transform:translateY(-3px); box-shadow:0 10px 24px #35251F14; }
    .category-card img { display:block; width:100%; aspect-ratio:1.15; object-fit:cover; padding:7px; border-radius:15px; }
    .category-card .category-name { display:block; min-height:34px; padding:4px 4px 10px; color:var(--ink); font-size:12px; font-weight:700; }

    .mood-card { min-height:126px; display:flex; flex-direction:column; justify-content:space-between; margin:2px 0 6px; padding:17px; border:1px solid var(--line); border-radius:19px; background:var(--paper); box-shadow:0 7px 20px #35251F08; transition:border-color .18s ease,background .18s ease,box-shadow .18s ease; }
    .mood-card.is-active { border-color:var(--terracotta); background:#F8F1E7; box-shadow:0 9px 22px #C65D3B20; }
    .mood-card strong { display:block; color:var(--ink); font:700 15px 'Manrope',sans-serif; line-height:1.35; }
    .mood-card.is-active strong { color:var(--terracotta-dark); }
    .mood-card .mood-copy { display:block; margin-top:7px; color:var(--muted); font-size:11px; line-height:1.5; }
    .mood-icon { display:inline-block; margin-right:4px; font-size:18px; vertical-align:-1px; }
    .food-availability { display:flex; align-items:center; gap:7px; margin-top:10px; color:var(--sage-text); font-size:11px; font-weight:700; }
    .availability-dot { width:7px; height:7px; flex:none; border-radius:50%; background:var(--sage); }
    .budget-intro { margin:2px 0 15px; color:var(--muted); font-size:13px; }
    .budget-choice { min-height:114px; display:flex; flex-direction:column; justify-content:space-between; margin:0 0 5px; padding:16px; border:1px solid var(--line); border-radius:19px; background:var(--paper); box-shadow:0 7px 20px #35251F08; }
    .budget-choice-icon { color:var(--terracotta); font-size:22px; line-height:1; }
    .budget-choice strong { display:block; margin-top:13px; color:var(--ink); font:800 17px 'Manrope',sans-serif; }
    .budget-choice span { display:block; margin-top:3px; color:var(--muted); font-size:11px; }
    .budget-custom { margin-top:8px; padding:15px 17px; border:1px solid var(--line); border-radius:18px; background:#F0E9DC; }
    .budget-custom-title { margin-bottom:5px; color:var(--ink); font:700 14px 'Manrope',sans-serif; }
    .budget-custom-copy { margin-bottom:6px; color:var(--muted); font-size:11px; }
    .budget-custom-error { margin:8px 0 0; color:var(--terracotta-dark); font-size:12px; font-weight:700; }

    .promo-card { min-height:155px; display:flex; flex-direction:column; justify-content:space-between; margin:4px 0 0; padding:19px; border-radius:21px; color:#fff; }
    .promo-card h3 { margin:10px 0 4px; color:#fff !important; font-size:21px; line-height:1.15; }
    .promo-card p { margin:0; color:#fff; font-size:12px; }
    .promo-one { background:linear-gradient(135deg,#285943,#C65D3B); }
    .promo-two { background:linear-gradient(135deg,#47634F,#6D7656); }
    .promo-label { font-size:10px; font-weight:800; letter-spacing:.1em; text-transform:uppercase; }

    .food-card { display:flex; height:100%; min-width:0; flex-direction:column; overflow:hidden; margin:0 0 5px; border:1px solid var(--line); border-radius:19px; background:var(--paper); transition:transform .18s ease,box-shadow .18s ease; }
    .food-card:hover { transform:translateY(-3px); box-shadow:0 12px 30px #49351c12; }
    .food-image-wrap { position:relative; width:100%; flex:none; aspect-ratio:16/10; overflow:hidden; background:#E5EDE2; }
    .food-card img { display:block; width:100%; height:100%; object-fit:cover; }
    .food-tag { position:absolute; top:11px; left:11px; padding:6px 9px; border-radius:999px; background:#fffdf0ed; color:#55483b; font-size:10px; font-weight:800; }
    .food-credit { padding:5px 13px 0; color:var(--muted); font-size:9px; line-height:1.35; }
    .food-card .food-credit { position:absolute; right:0; bottom:0; left:0; padding:17px 11px 6px; background:linear-gradient(transparent,#35251FC9); color:#fff; }
    .food-card .food-credit a,.food-card .food-credit a:visited { color:#fff !important; }
    .food-credit a,.food-credit a:visited { color:var(--muted) !important; text-decoration:underline; text-underline-offset:2px; }
    .food-body { display:flex; min-width:0; flex:1; flex-direction:column; padding:13px 15px 14px; }
    .food-title-row,.seller-top { display:flex; justify-content:space-between; align-items:start; gap:8px; min-width:0; }
    .food-title,.seller-name { min-width:0; color:var(--ink); font:700 15px 'Manrope',sans-serif; line-height:1.3; overflow-wrap:anywhere; }
    .food-title { display:-webkit-box; min-height:2.6em; overflow:hidden; -webkit-box-orient:vertical; -webkit-line-clamp:2; }
    .rating { flex:none; color:#fff; border-radius:7px; background:var(--sage-text); padding:3px 6px; font-size:11px; font-weight:800; }
    .food-seller { display:-webkit-box; min-height:1.45em; overflow:hidden; margin-top:6px; color:var(--muted); font-size:12px; -webkit-box-orient:vertical; -webkit-line-clamp:1; }
    .food-description { display:-webkit-box; min-height:2.8em; overflow:hidden; margin:7px 0 10px; color:var(--muted); font-size:12px; line-height:1.4; -webkit-box-orient:vertical; -webkit-line-clamp:2; }
    .food-meta { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:auto; padding-top:10px; border-top:1px solid #f1eae0; }
    .food-price { color:var(--ink); font:800 17px 'Manrope',sans-serif; }
    .food-time { color:var(--muted); font-size:11px; }
    .seller-card { height:100%; overflow:hidden; margin:0 0 5px; border:1px solid var(--line); border-radius:19px; background:var(--paper); }
    .seller-image { display:block; width:100%; aspect-ratio:16/9; object-fit:cover; }
    .seller-body { padding:14px; }
    .seller-specialty { min-height:18px; margin:7px 0 12px; color:var(--muted); font-size:12px; }
    .seller-stats { display:flex; justify-content:space-between; gap:8px; padding-top:10px; border-top:1px solid #f1eae0; color:#6d6358; font-size:11px; }
    .st-key-seller-profile-panel { height:100%; padding:20px; border:1px solid var(--line); border-radius:20px; background:var(--paper); }
    .seller-profile-location { margin:9px 0; color:var(--terracotta-dark); font-size:13px; font-weight:700; }
    .seller-review { margin:7px 0; padding:11px 13px; border-left:3px solid #C65D3B; border-radius:0 10px 10px 0; background:#f6f0e7; color:#62584e; font-size:12px; }
    .menu-description { min-height:40px; margin:7px 0 10px; color:var(--muted); font-size:12px; line-height:1.55; }
    .availability { margin-top:10px; color:var(--sage-text); font-size:11px; font-weight:700; }
    .cart-item { margin:6px 0 12px; padding:13px; border:1px solid var(--line); border-radius:17px; background:var(--paper); }
    .cart-summary { padding:18px; border:1px solid var(--line); border-radius:18px; background:var(--paper); }
    .cart-total { display:flex; justify-content:space-between; gap:12px; margin:7px 0; color:#655c52; font-size:14px; }
    .cart-total-final { padding-top:11px; border-top:1px solid var(--line); color:var(--ink); font-size:18px; font-weight:800; }
    .test-data-note { margin:10px 0; padding:12px 14px; border:1px solid #e8d6c1; border-radius:13px; background:#f6f0e7; color:#665d52; font-size:12px; }
    .st-key-cart-items [data-testid="stHorizontalBlock"] { flex-wrap:nowrap !important; }
    .st-key-cart-items [data-testid="stColumn"] { min-width:0 !important; }
    .empty-state { padding:22px; border:1px dashed #bba995; border-radius:16px; color:var(--ink); text-align:center; }
    .order-status { display:inline-flex; align-items:center; padding:5px 10px; border-radius:999px; font-size:11px; font-weight:800; }
    .order-status-pending { background:#F8E8C9; color:#76551E; }
    .order-status-accepted { background:#E4EAD8; color:#4F613D; }
    .order-status-preparing { background:#F5DDCF; color:#8A492F; }
    .order-status-completed { background:#DFEADF; color:#3F6444; }
    .order-status-rejected, .order-status-cancelled { background:#F8E2DF; color:#9B342A; }
    .order-status-in-progress { background:#E5EDE2; color:var(--ink); }
    .order-status-other { background:#E5EDE2; color:var(--ink); }
    .order-status-message { margin:9px 0; color:var(--terracotta-dark); font-size:13px; font-weight:700; }
    .seller-order-status { margin-top:10px; color:var(--muted); font-size:12px; font-weight:700; }
    .order-tracker { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:0; margin:20px 2px 22px; }
    .order-tracker-step { position:relative; display:flex; min-width:0; align-items:center; flex-direction:column; gap:7px; text-align:center; }
    .order-tracker-dot { z-index:1; display:flex; width:27px; height:27px; align-items:center; justify-content:center; border:2px solid #D9CFC3; border-radius:50%; background:var(--paper); color:var(--muted); font-size:11px; font-weight:800; }
    .order-tracker-step.complete .order-tracker-dot { border-color:var(--terracotta); background:var(--terracotta); color:#fff; }
    .order-tracker-step.active .order-tracker-dot { border-color:var(--terracotta); background:#FFF5EF; color:var(--terracotta-dark); box-shadow:0 0 0 4px #C65D3B1A; }
    .order-tracker-label { max-width:100%; color:var(--muted); font-size:11px; font-weight:700; line-height:1.35; }
    .order-tracker-step.active .order-tracker-label, .order-tracker-step.complete .order-tracker-label { color:var(--terracotta-dark); }
    .order-tracker-connector { position:absolute; top:13px; left:calc(50% + 14px); width:calc(100% - 28px); height:2px; background:#E5EDE2; }
    .order-tracker-connector.filled { background:var(--terracotta); }
    .order-tracker-step:last-child .order-tracker-connector { display:none; }
    .order-item { padding:8px 0; border-bottom:1px solid var(--line); }
    .order-item:last-child { border-bottom:0; }
    .checkout-panel { padding:20px; border:1px solid var(--line); border-radius:20px; background:var(--paper); box-shadow:0 8px 24px #35251F08; }
    .checkout-panel h3 { margin:0 0 8px; color:var(--ink); font:700 18px 'Manrope',sans-serif; }
    .checkout-summary-item { display:flex; justify-content:space-between; gap:12px; padding:10px 0; border-bottom:1px solid var(--line); color:var(--ink); font-size:13px; }
    .checkout-summary-item:last-of-type { border-bottom:0; }
    .checkout-item-detail { color:var(--muted); font-size:11px; }
    .checkout-review-detail { padding:14px 16px; border:1px solid var(--line); border-radius:15px; background:#F0E9DC; color:var(--ink); line-height:1.75; overflow-wrap:anywhere; }
    .checkout-review-actions { margin-top:14px; }
    .checkout-privacy { margin:8px 0 14px; padding:12px 14px; border:1px solid #D9C6A7; border-radius:13px; background:#F0E9DC; color:var(--ink); font-size:12px; line-height:1.5; }
    .stApp:has(.checkout-privacy) .block-container { padding-bottom:calc(9rem + env(safe-area-inset-bottom)) !important; }
    .stApp:has(.checkout-privacy) .st-key-customer_details_form [data-testid="stVerticalBlock"] { gap:0.8rem; }
    [class*="st-key-food-grid-"] { display:grid !important; grid-template-columns:repeat(3,minmax(0,1fr)); align-items:stretch; gap:18px !important; }
    [class*="st-key-food-grid-"] > [data-testid="stLayoutWrapper"] { display:contents !important; }
    [class*="st-key-food-card-slot-"] { min-width:0 !important; }

    .seller-dashboard-sidebar { padding:18px 14px; border:1px solid var(--line); border-radius:18px; background:var(--paper); }
    .seller-dashboard-sidebar h3 { margin:2px 0 5px; font-size:17px; }
    .seller-dashboard-sidebar p { margin:0 0 12px; color:var(--muted); font-size:11px; }
    .st-key-seller-dashboard-main { min-width:0; }
    .seller-dashboard-note { margin:8px 0 16px; padding:12px 14px; border:1px solid #e8d6c1; border-radius:13px; background:#f6f0e7; color:#665d52; font-size:12px; }
    .seller-dashboard-stat { min-height:100px; padding:17px; border:1px solid var(--line); border-radius:17px; background:var(--paper); }
    .seller-dashboard-stat span { display:block; color:var(--muted); font-size:12px; }
    .seller-dashboard-stat strong { display:block; margin-top:9px; color:var(--ink); font:800 27px 'Manrope',sans-serif; }
    .seller-order-card { margin:10px 0; padding:15px; border:1px solid var(--line); border-radius:16px; background:var(--paper); }
    .seller-order-card small { color:var(--muted); }
    .seller-menu-row { padding:13px; border:1px solid var(--line); border-radius:15px; background:var(--paper); }
    .st-key-seller-dashboard-sidebar [data-testid="stButton"] button { width:100%; text-align:left; }
    .customer-profile-sidebar { padding:18px 14px; border:1px solid var(--line); border-radius:18px; background:var(--paper); }
    .customer-profile-sidebar h3 { margin:2px 0 5px; font-size:17px; }
    .customer-profile-sidebar p { margin:0 0 12px; color:var(--muted); font-size:11px; }
    .st-key-customer-profile-sidebar [data-testid="stButton"] button { width:100%; text-align:left; }
    .st-key-customer-profile-main { min-width:0; }
    .profile-avatar { display:grid; place-items:center; width:112px; height:112px; overflow:hidden; border:3px solid #f0dfd1; border-radius:50%; background:#f2e7db; color:var(--terracotta-dark); font:800 34px 'Manrope',sans-serif; }
    .profile-avatar img { width:100%; height:100%; object-fit:cover; }
    .profile-address-card { margin:8px 0; padding:15px; border:1px solid var(--line); border-radius:16px; background:var(--paper); }
    .profile-address-default { color:var(--terracotta-dark); font-size:11px; font-weight:800; letter-spacing:.04em; text-transform:uppercase; }
    .profile-demo-note { margin:8px 0 16px; padding:12px 14px; border:1px solid #e8d6c1; border-radius:13px; background:#f6f0e7; color:#665d52; font-size:12px; }

    .feature-card { min-height:165px; margin:0 0 5px; padding:18px; border:1px solid var(--line); border-radius:18px; background:var(--paper); }
    .feature-icon { font-size:25px; }
    .feature-card h3 { margin:9px 0 5px; font-size:16px; }
    .feature-card p { min-height:36px; margin:0 0 12px; color:var(--muted); font-size:12px; line-height:1.5; }
    .gem-location { margin:0 0 7px; color:var(--terracotta-dark); font-size:12px; font-weight:700; }
    .group-code-card { margin:10px 0 16px; padding:16px; border:1px dashed #C65D3B; border-radius:16px; background:#fff8f0; }
    .group-code-card strong { color:var(--terracotta-dark); font:800 22px 'Manrope',sans-serif; letter-spacing:.12em; }
    .group-summary { padding:16px; border:1px solid var(--line); border-radius:16px; background:var(--paper); }
    .trust-row { display:flex; justify-content:center; flex-wrap:wrap; gap:20px; margin:26px 0 4px; padding:17px 10px; border-top:1px solid var(--line); border-bottom:1px solid var(--line); color:#71675b; font-size:12px; }
    .site-footer { display:flex; justify-content:space-between; flex-wrap:wrap; gap:14px; align-items:center; padding:22px 0 8px; color:var(--muted); font-size:12px; }
    .footer-brand { color:var(--ink); font:800 18px 'Manrope',sans-serif; }
    .footer-nav { display:flex; flex-wrap:wrap; gap:8px; }
    .st-key-bottom-nav { position:fixed; z-index:999; right:0; bottom:0; left:0; box-sizing:border-box; width:min(760px,calc(100% - 24px)); margin:0 auto; padding:7px; border:1px solid var(--line); border-radius:18px 18px 0 0; background:#fffdf9f5; box-shadow:0 -6px 22px #49351c12; backdrop-filter:blur(12px); }
    .st-key-bottom-nav [data-testid="stHorizontalBlock"] { flex-wrap:nowrap !important; gap:0; }
    .st-key-bottom-nav [data-testid="stColumn"] { box-sizing:border-box; width:0 !important; min-width:0 !important; max-width:none !important; flex:1 1 0% !important; }
    .st-key-bottom-nav [data-testid="stButton"] button { width:100%; min-width:0; min-height:42px; padding:4px 1px; border:0; border-radius:10px; background:transparent; color:var(--ink); font-size:11px; }
    .st-key-bottom-nav [data-testid="stButton"] button p { margin:0; color:inherit; font-size:inherit; line-height:1.15; text-align:center; white-space:normal; overflow-wrap:anywhere; }
    .st-key-bottom-nav [data-testid="stButton"] button[kind="primary"] { background:#C65D3B; color:#fff; }
    .st-key-bottom-nav [data-testid="stButton"] button[kind="primary"]:hover { background:#C65D3B; color:#fff; }

    .st-key-ask-savora-panel { margin:14px 0 28px; padding:18px; border:1px solid #DCD9FF; border-radius:20px; background:linear-gradient(135deg,#FFFFFF,#F0F2FF); box-shadow:0 10px 28px #5146D812; }
    .st-key-ask-savora-panel [data-testid="stFormSubmitButton"] button { border:0 !important; background:linear-gradient(100deg,#6C63FF,#8B5CF6) !important; color:#fff !important; }
    .st-key-ask-savora-panel [data-testid="stFormSubmitButton"] button p { color:#fff !important; }
    @media (min-width: 721px) and (max-width: 1024px) {
        .block-container { padding:1rem 1.5rem 5rem; }
        .food-image-wrap { aspect-ratio:4/3; }
        [class*="st-key-food-grid-"] { grid-template-columns:repeat(2,minmax(0,1fr)); }
    }
    @media (max-width: 720px) {
        .block-container { padding:.65rem .85rem calc(9rem + env(safe-area-inset-bottom)); }
        .site-header { padding-bottom:12px; }
        .order-tracker { margin:16px 0 18px; }
        .order-tracker-label { font-size:9px; }
        .order-tracker-dot { width:25px; height:25px; }
        .order-tracker-connector { top:12px; }
        .hero { min-height:250px; padding:28px 24px; border-radius:22px; }
        .hero h1 { font-size:38px; }
        .section-heading { margin-top:26px; }
        .section-heading h2 { font-size:21px; }
        .stHorizontalBlock { gap:10px; }
        .st-key-header-actions [data-testid="stHorizontalBlock"],
        .st-key-quick-filter-grid [data-testid="stHorizontalBlock"],
        .st-key-category-grid [data-testid="stHorizontalBlock"],
        .st-key-promo-grid [data-testid="stHorizontalBlock"] { flex-wrap:nowrap !important; }
        .st-key-header-actions [data-testid="stHorizontalBlock"] { gap:8px !important; }
        .st-key-header-actions [data-testid="stColumn"] { min-width:0 !important; }
        .st-key-header-actions [data-testid="stColumn"]:first-child { width:auto !important; flex:1 1 0% !important; }
        .st-key-header-actions [data-testid="stColumn"]:nth-child(2) { box-sizing:border-box; width:48px !important; min-width:48px !important; flex:0 0 48px !important; }
        .st-key-header-actions [data-testid="stButton"] { width:100%; min-width:0; }
        .st-key-header-actions [data-testid="stButton"] button { box-sizing:border-box; min-width:0; padding:6px 4px; white-space:nowrap; font-size:12px; }
        .st-key-header-actions [data-testid="stButton"] button p { margin:0; font-size:clamp(10px,3vw,12px) !important; white-space:nowrap; overflow-wrap:normal; }
        .st-key-category-grid [data-testid="stHorizontalBlock"] { gap:0 !important; }
        .st-key-feature-grid [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .st-key-quick-filter-grid [data-testid="stColumn"] { min-width:0 !important; width:20% !important; flex:1 1 20% !important; }
        .st-key-category-grid [data-testid="stColumn"] { box-sizing:border-box; width:20% !important; min-width:0 !important; max-width:20%; flex:0 0 20% !important; }
        .st-key-category-grid [data-testid="stButton"] { width:100%; min-width:0; }
        .st-key-category-grid [data-testid="stButton"] button { box-sizing:border-box; width:100%; min-width:0; min-height:38px; padding:4px 2px; white-space:nowrap; font-size:clamp(8px,2.5vw,10px); }
        .st-key-category-grid [data-testid="stButton"] button p { margin:0; font-size:clamp(8px,2.5vw,10px) !important; white-space:nowrap; overflow-wrap:normal; }
        .st-key-mood-grid [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .st-key-mood-grid [data-testid="stColumn"] { min-width:0 !important; width:calc(33.33% - 7px) !important; flex:1 1 calc(33.33% - 7px) !important; }
        .st-key-budget-options [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .st-key-budget-options [data-testid="stColumn"] { min-width:0 !important; width:calc(50% - 6px) !important; flex:1 1 calc(50% - 6px) !important; }
        .st-key-budget-custom-controls [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .st-key-budget-custom-controls [data-testid="stColumn"] { min-width:0 !important; }
        .st-key-promo-grid [data-testid="stColumn"] { min-width:0 !important; width:50% !important; flex:1 1 50% !important; }
        .st-key-feature-grid [data-testid="stColumn"] { min-width:0 !important; width:calc(50% - 6px) !important; flex:1 1 calc(50% - 6px) !important; }
        .st-key-seller-dashboard-stats [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .st-key-seller-dashboard-stats [data-testid="stColumn"] { min-width:0 !important; width:calc(50% - 6px) !important; flex:1 1 calc(50% - 6px) !important; }
        .st-key-quick-filter-grid [data-testid="stButton"] button { min-height:36px; padding:3px 1px; }
        .st-key-quick-filter-grid [data-testid="stButton"] button p { font-size:9px; }
        .food-image-wrap { aspect-ratio:16/10; }
        .st-key-bottom-nav { right:0; bottom:0; left:0; box-sizing:border-box; width:100%; padding:6px max(6px,env(safe-area-inset-right)) calc(6px + env(safe-area-inset-bottom)) max(6px,env(safe-area-inset-left)); overflow:hidden; border-right:0; border-bottom:0; border-left:0; border-radius:16px 16px 0 0; }
        .st-key-bottom-nav [data-testid="stHorizontalBlock"] { display:flex !important; flex-wrap:nowrap !important; align-items:stretch; gap:0 !important; width:100%; }
        .st-key-bottom-nav [data-testid="stColumn"] { box-sizing:border-box; width:0 !important; min-width:0 !important; max-width:none !important; flex:1 1 0% !important; }
        .st-key-bottom-nav [data-testid="stButton"] { width:100%; min-width:0; }
        .st-key-bottom-nav [data-testid="stButton"] button { display:flex; align-items:center; justify-content:center; box-sizing:border-box; width:100%; min-width:0; min-height:44px; padding:2px 0; white-space:normal; text-align:center; font-size:clamp(8px,2.4vw,10px); line-height:1.15; }
        .st-key-bottom-nav [data-testid="stButton"] button p { margin:0; font-size:clamp(8px,2.4vw,10px) !important; line-height:1.15; text-align:center; white-space:normal; overflow-wrap:anywhere; }
        [class*="st-key-food-grid-"] { grid-template-columns:minmax(0,1fr); }
        .st-key-cart-items [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .stApp:has(.checkout-privacy) .st-key-customer_details_form [data-testid="stHorizontalBlock"],
        .stApp:has(.checkout-privacy) .st-key-checkout-review-actions [data-testid="stHorizontalBlock"] { flex-wrap:wrap !important; }
        .stApp:has(.checkout-privacy) .st-key-customer_details_form [data-testid="stColumn"],
        .stApp:has(.checkout-privacy) .st-key-checkout-review-actions [data-testid="stColumn"] { box-sizing:border-box; width:100% !important; min-width:0 !important; flex:1 1 100% !important; }
    }
    @media (max-width: 480px) {
        .block-container { padding-right:.7rem; padding-left:.7rem; }
        .brand { flex-basis:128px; }
        .header-note { font-size:10px; }
        .header-note strong { font-size:12px; }
        .hero { min-height:220px; padding:22px 18px; background-position:58% center; }
        .hero h1 { font-size:32px; }
        .hero p { font-size:13px; }
        .st-key-quick-filter-grid [data-testid="stHorizontalBlock"] { align-items:stretch; gap:0 !important; }
        .st-key-quick-filter-grid [data-testid="stColumn"] { box-sizing:border-box; width:20% !important; min-width:0 !important; max-width:20%; flex:0 0 20% !important; }
        .st-key-quick-filter-grid [data-testid="stButton"] { width:100%; min-width:0; }
        .st-key-quick-filter-grid [data-testid="stButton"] button { display:flex; align-items:center; justify-content:center; box-sizing:border-box; width:100%; min-width:0; height:38px; min-height:38px; padding:2px 0; line-height:1; white-space:nowrap; }
        .st-key-quick-filter-grid [data-testid="stButton"] button p { margin:0; font-size:clamp(8px,2.4vw,9px) !important; line-height:1.15; white-space:nowrap; overflow-wrap:normal; }
        .category-card img { padding:4px; }
        .category-card .category-name { min-height:30px; padding:2px 1px 8px; font-size:9px; }
        .st-key-category-grid [data-testid="stColumn"] { width:20% !important; max-width:20%; flex:0 0 20% !important; }
        .st-key-mood-grid [data-testid="stColumn"] { width:100% !important; flex:1 1 100% !important; }
        .st-key-budget-options [data-testid="stColumn"] { width:calc(50% - 6px) !important; flex:1 1 calc(50% - 6px) !important; }
        .promo-card { min-height:145px; padding:14px; }
        .promo-card h3 { font-size:17px; }
        .food-body { padding:11px; }
        .food-title { font-size:13px; }
        .cart-item { padding:9px; }
        .st-key-cart-items [data-testid="stButton"] button { min-height:36px; padding:2px; }
        .st-key-cart-items [data-testid="stButton"] button p { font-size:10px; }
    }

    /* Savora AI-inspired visual refresh — UI only; no AI service is implied. */
    :root {
        --cream:#F7F8FF;
        --paper:#FFFFFF;
        --ink:#1D2340;
        --muted:#68708A;
        --terracotta:#6C63FF;
        --terracotta-dark:#5146D8;
        --accent:#22D3EE;
        --orange:#8B5CF6;
        --line:#E5E7F5;
        --sage:#EDEBFF;
        --sage-text:#5B55B8;
    }
    .stApp {
        background:
            radial-gradient(ellipse at 8% 0%, rgba(108,99,255,.10), transparent 32%),
            radial-gradient(ellipse at 96% 14%, rgba(34,211,238,.09), transparent 28%),
            #F7F8FF !important;
        color:var(--ink) !important;
    }
    h1,h2,h3,h4,[data-testid="stMarkdownContainer"] p,
    [data-testid="stWidgetLabel"] { color:var(--ink); }
    .site-header { padding-top:8px; }
    .hero {
        border:1px solid rgba(255,255,255,.24);
        box-shadow:0 22px 55px rgba(48,55,110,.18);
    }
    .section-kicker { color:var(--terracotta-dark) !important; }
    .section-heading h2 { letter-spacing:-.8px; }
    .category-card,.mood-card,.budget-choice,.food-card,.seller-card,
    .cart-item,.cart-summary,.checkout-panel,.seller-dashboard-stat,
    .seller-order-card,.seller-menu-row,.profile-address-card,
    .feature-card,.group-summary,.st-key-seller-profile-panel {
        border-color:var(--line) !important;
        box-shadow:0 8px 26px rgba(57,65,130,.055);
        border-radius:20px !important;
    }
    .category-card:hover,.food-card:hover {
        box-shadow:0 16px 34px rgba(83,75,190,.13);
    }
    .mood-card.is-active,.st-key-customer_details_form [data-testid="stCheckbox"]:has(input:checked),
    .st-key-checkout_fulfillment [data-testid="stRadio"] label:has(input[type="radio"]:checked) {
        border-color:var(--terracotta) !important;
        background:#F0EFFF !important;
    }
    .budget-custom,.checkout-review-detail,.checkout-privacy {
        border-color:#DCD9FF !important;
        background:#F1F0FF !important;
    }
    [data-testid="stSelectbox"] [data-baseweb="select"] > div,
    [data-testid="stTextInput"] input,[data-testid="stTextArea"] textarea,
    [data-testid="stNumberInput"] input {
        border-color:#E0E3F3 !important;
        border-radius:14px !important;
        background:#FFFFFF !important;
        color:var(--ink) !important;
    }
    [data-testid="stTextInput"] input:focus,
    [data-testid="stTextArea"] textarea:focus,
    [data-testid="stNumberInput"] input:focus {
        border-color:var(--terracotta) !important;
        box-shadow:0 0 0 3px rgba(108,99,255,.13) !important;
    }
    [data-testid="stButton"] button,
    [data-testid="stFormSubmitButton"] button {
        border-color:#E1E3F3 !important;
        border-radius:14px !important;
        background:#FFFFFF !important;
        color:var(--ink) !important;
        transition:all .18s ease;
    }
    [data-testid="stButton"] button:hover,
    [data-testid="stFormSubmitButton"] button:hover:not(:disabled) {
        border-color:#B9B4FF !important;
        background:#F3F2FF !important;
        color:var(--terracotta-dark) !important;
        transform:translateY(-1px);
    }
    [data-testid="stButton"] button[kind="primary"],
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"] {
        border-color:#6C63FF !important;
        background:linear-gradient(135deg,#6C63FF,#8B5CF6) !important;
        color:#FFFFFF !important;
        box-shadow:0 7px 18px rgba(108,99,255,.22);
    }
    [data-testid="stButton"] button[kind="primary"]:hover,
    [data-testid="stFormSubmitButton"] button[data-testid="stBaseButton-primaryFormSubmit"]:hover:not(:disabled) {
        border-color:#5146D8 !important;
        background:linear-gradient(135deg,#5B52EA,#7950E8) !important;
        color:#FFFFFF !important;
    }
    .rating { background:#5B55B8 !important; }
    .food-availability,.availability { color:#4F7C68 !important; }
    .availability-dot { background:#49B98A !important; }
    .promo-one { background:linear-gradient(135deg,#625BEE,#9B75F5) !important; }
    .promo-two { background:linear-gradient(135deg,#218FA8,#35C4C7) !important; }
    .group-code-card {
        border-color:#B9B4FF !important;
        background:#F2F0FF !important;
    }
    .group-code-card strong,.seller-profile-location,.gem-location {
        color:var(--terracotta-dark) !important;
    }
    .trust-row { border-color:var(--line) !important; color:var(--muted) !important; }
    .st-key-bottom-nav {
        border-color:rgba(224,226,245,.95) !important;
        background:rgba(255,255,255,.94) !important;
        box-shadow:0 -8px 28px rgba(57,65,130,.10) !important;
    }
    .st-key-bottom-nav [data-testid="stButton"] button[kind="primary"] {
        background:linear-gradient(135deg,#6C63FF,#8B5CF6) !important;
        color:#FFFFFF !important;
    }
    .order-tracker-step.complete .order-tracker-dot {
        border-color:#6C63FF !important;
        background:#6C63FF !important;
    }
    .order-tracker-step.active .order-tracker-dot {
        border-color:#6C63FF !important;
        background:#F0EFFF !important;
        color:#5146D8 !important;
        box-shadow:0 0 0 4px rgba(108,99,255,.13) !important;
    }
    .order-tracker-connector.filled { background:#6C63FF !important; }
    .order-status-accepted,.order-status-completed {
        background:#E4F5EC !important;
        color:#347454 !important;
    }
    .order-status-in-progress,.order-status-other {
        background:#EDEBFF !important;
        color:#5146D8 !important;
    }
    /* Mobile polish: keep the hero copy readable and search visually unified. */
    .hero .hero-tagline {
        display:block;
        margin:0 0 8px;
        color:#FFFFFF !important;
        font-family:'Manrope',sans-serif;
        font-size:clamp(16px,2vw,20px);
        font-weight:800;
        line-height:1.4;
        text-shadow:0 2px 12px rgba(0,0,0,.55);
    }
    .hero .hero-copy {
        color:#FFFFFF !important;
        text-shadow:0 1px 8px rgba(0,0,0,.45);
    }
    .st-key-home-search [data-testid="stTextInput"] {
        margin:18px 0 16px;
        padding:4px 8px 4px 42px;
        border:1px solid #E0E3F3;
        border-radius:16px;
        background-color:#FFFFFF;
        background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='22' height='22' viewBox='0 0 24 24' fill='none' stroke='%236C63FF' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Ccircle cx='11' cy='11' r='7'/%3E%3Cpath d='m20 20-4-4'/%3E%3C/svg%3E");
        background-repeat:no-repeat;
        background-position:15px center;
        box-shadow:0 7px 22px rgba(57,65,130,.07);
    }
    .st-key-home-search [data-testid="stTextInput"] input {
        min-height:46px;
        padding-left:4px !important;
        border:0 !important;
        box-shadow:none !important;
        background:transparent !important;
    }
    .st-key-home-search [data-testid="stTextInput"] input:focus {
        border:0 !important;
        box-shadow:none !important;
    }
    .st-key-home-search [data-testid="stTextInput"] > div {
        border:0 !important;
        background:transparent !important;
    }
    /* Final search-field correction: Streamlit/BaseWeb can retain a dark input surface
       even when the outer search wrapper is white. Set every nested layer explicitly. */
    .st-key-home-search [data-testid="stTextInput"],
    .st-key-home-search [data-testid="stTextInput"] > div,
    .st-key-home-search [data-baseweb="input"],
    .st-key-home-search [data-baseweb="base-input"],
    .st-key-home-search [data-baseweb="input"] > div,
    .st-key-home-search [data-baseweb="base-input"] > div {
        background:#FFFFFF !important;
        background-color:#FFFFFF !important;
        border-color:#E0E3F3 !important;
        box-shadow:none !important;
    }
    .st-key-home-search input,
    .st-key-home-search [data-testid="stTextInput"] input {
        background:#FFFFFF !important;
        background-color:#FFFFFF !important;
        color:#25243A !important;
        -webkit-text-fill-color:#25243A !important;
        caret-color:#6C63FF !important;
        opacity:1 !important;
        border:0 !important;
        box-shadow:none !important;
    }
    .st-key-home-search input::placeholder {
        color:#77758A !important;
        -webkit-text-fill-color:#77758A !important;
        opacity:1 !important;
    }
    .st-key-bottom-nav { z-index:1000; }
    @media (min-width:721px) {
        .block-container {
            padding-bottom:8rem !important;
        }
    }
    @media (max-width:720px) {
        .block-container {
            padding-bottom:calc(11rem + env(safe-area-inset-bottom)) !important;
        }
        .site-header {
            align-items:center;
            gap:10px;
            padding-top:4px;
            padding-bottom:14px;
        }
        .brand { flex-basis:124px; }
        .header-note {
            max-width:58%;
            text-align:right;
            line-height:1.35;
        }
        .header-note strong {
            font-size:12px;
            line-height:1.35;
        }
        .hero { margin-top:4px; }
    }
    @media (max-width:480px) {
        .hero .hero-tagline { font-size:15px; }
        .st-key-home-search [data-testid="stTextInput"] {
            margin-top:14px;
            padding-left:39px;
            background-position:13px center;
        }
    }

    /* Mobile budget controls: give the amount field its own row and keep actions side by side. */
    @media (max-width:720px) {
        .st-key-budget-custom-controls [data-testid="stHorizontalBlock"] {
            display:flex !important;
            flex-wrap:wrap !important;
            align-items:stretch !important;
            gap:8px !important;
        }
        .st-key-budget-custom-controls [data-testid="stColumn"] {
            min-width:0 !important;
        }
        .st-key-budget-custom-controls [data-testid="stColumn"]:first-child {
            width:100% !important;
            flex:1 1 100% !important;
        }
        .st-key-budget-custom-controls [data-testid="stColumn"]:nth-child(2),
        .st-key-budget-custom-controls [data-testid="stColumn"]:nth-child(3) {
            width:calc(50% - 4px) !important;
            flex:1 1 calc(50% - 4px) !important;
        }
        .st-key-budget-custom-controls [data-testid="stNumberInput"] {
            width:100% !important;
        }
        .st-key-budget-custom-controls [data-testid="stButton"] button {
            min-height:46px;
            white-space:normal;
        }
        .stApp:has(.budget-custom) .block-container {
            padding-bottom:calc(13rem + env(safe-area-inset-bottom)) !important;
        }
    }

    @media (prefers-reduced-motion: reduce) {
        *,*::before,*::after { transition:none !important; animation:none !important; }
    }

    </style>
    """,
    unsafe_allow_html=True,
)


def get_food_catalog():
    if "food_catalog" not in st.session_state:
        catalog = deepcopy(FOODS)
        for index, food in enumerate(catalog):
            food["_id"] = f"sample-food-{index}"
            food["is_available"] = food.get("availability") != "Unavailable"
        st.session_state["food_catalog"] = catalog

    catalog = st.session_state["food_catalog"]
    seller_ids_by_name = {
        seller["name"]: seller["sellerId"] for seller in get_seller_profiles()
    }
    for food in catalog:
        seller_id = seller_ids_by_name.get(food.get("seller"))
        if seller_id is None:
            raise ValueError(f"No stable seller ID found for {food.get('seller')!r}.")
        food["sellerId"] = seller_id
    return catalog


def get_seller_profiles():
    if "seller_profiles" not in st.session_state:
        profiles = deepcopy(SELLERS)
        st.session_state["seller_profiles"] = profiles

    profiles = st.session_state["seller_profiles"]
    seller_ids_by_name = {
        seller["name"]: seller["sellerId"] for seller in SELLERS
    }
    seller_ids_by_legacy_id = {
        f"sample-seller-{index}": seller["sellerId"]
        for index, seller in enumerate(SELLERS)
    }
    known_seller_ids = set(seller_ids_by_name.values())
    for seller in profiles:
        seller_id = seller.get("sellerId")
        if seller_id not in known_seller_ids:
            seller_id = seller_ids_by_name.get(seller.get("name"))
        if seller_id not in known_seller_ids:
            seller_id = seller_ids_by_legacy_id.get(seller.get("_id"))
        if seller_id is None:
            raise ValueError(f"No stable seller ID found for {seller.get('name')!r}.")
        seller["sellerId"] = seller_id
        seller["_id"] = seller_id
        seller.setdefault("contact", "Demo contact only")
    return profiles


def get_customer_profile():
    if "customer_profile" not in st.session_state:
        st.session_state["customer_profile"] = {
            "name": "Demo Diner",
            "email": "diner@example.test",
            "contact": "0000000000",
            "image": None,
        }
    return st.session_state["customer_profile"]


def get_customer_addresses():
    return st.session_state.setdefault("customer_addresses", [])


def get_customer_preferences():
    if "customer_preferences" not in st.session_state:
        st.session_state["customer_preferences"] = {
            "vegetarian_only": False,
            "favorite_categories": [],
            "meal_budget": 150,
            "apply_to_discovery": False,
            "notifications": {
                "order_updates": True,
                "food_recommendations": True,
                "local_offers": False,
            },
        }
    return st.session_state["customer_preferences"]


def food_matches_customer_preferences(food):
    preferences = get_customer_preferences()
    if not preferences.get("apply_to_discovery"):
        return True
    if preferences.get("vegetarian_only") and not food["vegetarian"]:
        return False
    if food["price"] > preferences.get("meal_budget", 150):
        return False
    categories = preferences.get("favorite_categories", [])
    if categories:
        matches_category = food["category"] in categories
        matches_thali = "Thalis" in categories and "thali" in food["name"].casefold()
        if not matches_category and not matches_thali:
            return False
    return True


def toggle_food_favourite(food_name):
    favourites = st.session_state.setdefault("favourites", [])
    if food_name in favourites:
        favourites.remove(food_name)
    else:
        favourites.append(food_name)
    st.session_state["favourites"] = favourites


def toggle_seller_favourite(seller_name):
    favourites = st.session_state.setdefault("favourite_sellers", [])
    if seller_name in favourites:
        favourites.remove(seller_name)
    else:
        favourites.append(seller_name)
    st.session_state["favourite_sellers"] = favourites


def get_image_source(image):
    if isinstance(image, dict) and isinstance(image.get("data"), bytes):
        image_data = base64.b64encode(image["data"]).decode("ascii")
        return f"data:{image.get('mime_type', 'image/jpeg')};base64,{image_data}"
    return image


def food_photo_credit_markup(food):
    credit = food.get("photo_credit")
    if not credit:
        return ""
    return (
        f'<div class="food-credit"><a href="{escape(credit["url"], quote=True)}" '
        f'target="_blank" rel="noopener noreferrer">Photo: {escape(credit["name"])} · '
        f'{escape(credit["license"])}</a></div>'
    )


def render_food_photo_credit(food):
    credit_markup = food_photo_credit_markup(food)
    if credit_markup:
        st.markdown(credit_markup, unsafe_allow_html=True)


def show_image(image, **kwargs):
    if isinstance(image, dict) and isinstance(image.get("data"), bytes):
        st.image(image["data"], **kwargs)
    else:
        st.image(image, **kwargs)


def food_is_available(food):
    return food.get("is_available", food.get("availability") != "Unavailable")


def food_rating_label(food_id):
    try:
        summary = get_cached_food_rating_summary(food_id)
    except (FoodReviewError, OrderStorageError) as error:
        logging.error("Could not load Savora food ratings: %s", error)
        return "Ratings unavailable"
    average_rating = summary["average_rating"]
    review_count = summary["review_count"]
    if average_rating is None:
        return "No reviews yet"
    review_label = "review" if review_count == 1 else "reviews"
    return f"★ {average_rating:.1f} · {review_count} {review_label}"


def get_seller_order_status(order, seller_name):
    statuses = order.get("seller_statuses", {})
    if isinstance(statuses, dict) and seller_name in statuses:
        return normalize_order_status(statuses[seller_name])
    return normalize_order_status(order.get("status", "Pending"))


def get_order_status(order):
    seller_statuses = order.get("seller_statuses", {})
    if not isinstance(seller_statuses, dict):
        seller_statuses = {}
    statuses = [
        normalize_order_status(status)
        for status in seller_statuses.values()
    ]
    if not statuses:
        return normalize_order_status(order.get("status", "Pending"))
    unique_statuses = set(statuses)
    if "Cancelled" in unique_statuses:
        return "Cancelled"
    if "Rejected" in unique_statuses:
        return "Rejected"
    return statuses[0] if len(unique_statuses) == 1 else "In progress"


def normalize_order_status(status):
    return {
        "Test order placed": "Pending",
        "Confirmed": "Accepted",
        "Delivered": "Completed",
    }.get(status, status)


def order_status_markup(status):
    status_classes = {
        "Pending": "pending",
        "Accepted": "accepted",
        "Preparing": "preparing",
        "Ready": "preparing",
        "Completed": "completed",
        "Rejected": "rejected",
        "Cancelled": "cancelled",
        "In progress": "in-progress",
    }
    css_class = status_classes.get(status, "other") if isinstance(status, str) else "other"
    return (
        f'<span class="order-status order-status-{css_class}">'
        f'{escape(str(status))}</span>'
    )


def order_tracker_markup(status):
    normalized_status = normalize_order_status(status)
    stage_indexes = {
        "Pending": 0,
        "Accepted": 1,
        "Preparing": 2,
        "Ready": 2,
        "Completed": 3,
    }
    active_index = stage_indexes.get(normalized_status, 0)
    terminal_status = normalized_status in ("Rejected", "Cancelled")
    markup = ['<div class="order-tracker" aria-label="Order progress">']
    for index, stage in enumerate(ORDER_TRACKER_STAGES):
        if terminal_status:
            step_class = "complete" if index == 0 else "pending"
        elif index < active_index or normalized_status == "Completed":
            step_class = "complete"
        elif index == active_index:
            step_class = "active"
        else:
            step_class = "pending"
        connector_class = "filled" if index < active_index else "pending"
        if normalized_status == "Completed":
            connector_class = "filled"
        markup.append(
            f'<div class="order-tracker-step {step_class}">'
            f'<span class="order-tracker-dot">{ "✓" if step_class == "complete" else index + 1 }</span>'
            f'<span class="order-tracker-label">{escape(stage)}</span>'
            f'<span class="order-tracker-connector {connector_class}"></span>'
            "</div>"
        )
    markup.append("</div>")
    return "".join(markup)


def section_heading(kicker, title, action_label=None, action_view=None):
    heading = (
        f'<div class="section-heading"><div><div class="section-kicker">{escape(kicker)}</div>'
        f'<h2>{escape(title)}</h2></div></div>'
    )
    if action_label and action_view:
        heading_column, action_column = st.columns([5, 1], vertical_alignment="bottom")
        with heading_column:
            st.markdown(heading, unsafe_allow_html=True)
        with action_column:
            st.button(
                f"{action_label} →",
                key=f"open_{action_view}",
                use_container_width=True,
                on_click=open_listing,
                args=(action_view,),
            )
    else:
        st.markdown(heading, unsafe_allow_html=True)


def food_card(food, key_prefix, show_availability=False):
    food_image = escape(get_image_source(food["image"]), quote=True)
    food_description = escape(
        food.get("description") or "Freshly prepared with care by a local home kitchen."
    )
    catalog_food = next(
        (item for item in get_food_catalog() if item["name"] == food["name"]),
        None,
    )
    availability_markup = ""
    if show_availability:
        availability = escape(
            food.get("availability") or ("Available today" if food_is_available(food) else "Unavailable")
        )
        availability_markup = (
            f'<div class="food-availability"><span class="availability-dot"></span>'
            f'{availability}</div>'
        )
    st.markdown(
        f'<article class="food-card"><div class="food-image-wrap">'
        f'<img src="{food_image}" alt="{escape(food["name"], quote=True)}">'
        f'<span class="food-tag">{escape(food["tag"])}</span>{food_photo_credit_markup(food)}</div>'
        f'<div class="food-body"><div class="food-title-row">'
        f'<span class="food-title">{escape(food["name"])}</span>'
        f'<span class="rating">{escape(food_rating_label(catalog_food["_id"]))}</span></div>'
        f'<div class="food-seller">Made by {escape(food["seller"])}</div>'
        f'<p class="food-description">{food_description}</p>'
        f'<div class="food-meta"><span class="food-price">₹{food["price"]}</span>'
        f'<span class="food-time">◷ {food["time"]}</span></div>'
        f'{availability_markup}</div></article>',
        unsafe_allow_html=True,
    )
    button_column, save_column = st.columns([3, 1])
    with button_column:
        if st.button(
            "View details",
            key=f"details_{key_prefix}_{food['name']}",
            use_container_width=True,
            disabled=catalog_food is None,
        ):
            st.session_state["detail_return_view"] = st.session_state.get("active_view")
            st.session_state["active_view"] = "food_detail"
            st.session_state["selected_food"] = food["name"]
            st.rerun()
    with save_column:
        saved = food["name"] in st.session_state.get("favourites", [])
        st.button(
            "♥" if saved else "♡",
            key=f"favourite_{key_prefix}_{food['name']}",
            help="Remove from favourites" if saved else "Save to favourites",
            use_container_width=True,
            on_click=toggle_food_favourite,
            args=(food["name"],),
        )
    if not food_is_available(food):
        st.caption("Currently unavailable · remove it from favourites or check back later.")
    st.button(
        "Add to Cart",
        key=f"add_cart_{key_prefix}_{food['name']}",
        use_container_width=True,
        on_click=add_food_to_cart,
        args=(food["name"],),
        disabled=(
            not food_is_available(food)
            or catalog_food is None
            or not food_is_available(catalog_food)
        ),
    )


def seller_card(seller):
    seller_image = escape(get_image_source(seller["image"]), quote=True)
    st.markdown(
        f'<article class="seller-card"><img class="seller-image" src="{seller_image}" '
        f'alt="{escape(seller["name"], quote=True)} home kitchen"><div class="seller-body">'
        f'<div class="seller-badge">{escape(seller["initials"])}</div>'
        f'<div class="seller-top"><span class="seller-name">{escape(seller["name"])}</span>'
        f'<span class="rating">★ {escape(seller["rating"])}</span></div>'
        f'<div class="seller-specialty">{escape(seller["specialty"])}</div>'
        f'<div class="seller-stats"><span>⌂ Home kitchen</span>'
        f'<span>{seller["meals"]}</span></div></div></article>',
        unsafe_allow_html=True,
    )
    profile_column, favourite_column = st.columns([3, 1])
    with profile_column:
        if st.button("Meet this chef", key=f"seller_{seller['name']}", use_container_width=True):
            st.session_state["seller_return_view"] = st.session_state.get("active_view")
            st.session_state["active_view"] = "seller_detail"
            st.session_state["selected_seller"] = seller["name"]
            st.rerun()
    with favourite_column:
        saved = seller["name"] in st.session_state.get("favourite_sellers", [])
        st.button(
            "♥" if saved else "♡",
            key=f"seller_favourite_{seller['name']}",
            help="Remove home chef from favourites" if saved else "Save home chef to favourites",
            use_container_width=True,
            on_click=toggle_seller_favourite,
            args=(seller["name"],),
        )


def seller_menu_card(food):
    food_image = escape(get_image_source(food["image"]), quote=True)
    st.markdown(
        f'<article class="food-card"><div class="food-image-wrap">'
        f'<img src="{food_image}" alt="{escape(food["name"], quote=True)}">'
        f'<span class="food-tag">{escape(food["tag"])}</span>{food_photo_credit_markup(food)}</div>'
        f'<div class="food-body"><div class="food-title-row">'
        f'<span class="food-title">{escape(food["name"])}</span>'
        f'<span class="rating">{escape(food_rating_label(food["_id"]))}</span></div>'
        f'<p class="menu-description">{escape(food["description"])}</p>'
        f'<div class="food-meta"><span class="food-price">₹{food["price"]}</span>'
        f'<span class="food-time">◷ {food["time"]}</span></div>'
        f'<div class="availability">● &nbsp;{escape(food.get("availability", "Available today"))}</div></div></article>',
        unsafe_allow_html=True,
    )
    details_column, cart_column = st.columns(2)
    with details_column:
        if st.button("View Details", key=f"profile_details_{food['name']}", use_container_width=True):
            st.session_state["detail_return_view"] = "seller_detail"
            st.session_state["active_view"] = "food_detail"
            st.session_state["selected_food"] = food["name"]
            st.rerun()
    with cart_column:
        st.button(
            "Add to Cart",
            key=f"profile_cart_{food['name']}",
            use_container_width=True,
            on_click=add_food_to_cart,
            args=(food["name"],),
            disabled=not food_is_available(food),
        )


def matching_foods(
    category=None,
    quick_filter=None,
    budget_limit=None,
    price_min=None,
    price_max=None,
    price_max_exclusive=False,
    catalog=None,
):
    catalog = get_food_catalog() if catalog is None else catalog
    foods = [
        food for food in catalog
        if food_is_available(food) and food_matches_customer_preferences(food)
    ]
    if category and category != "All":
        foods = [food for food in foods if food["category"] == category]
    query = st.session_state.get("food_search", "").strip().casefold()
    if query:
        foods = [
            food
            for food in foods
            if query in food["name"].casefold()
            or query in food["seller"].casefold()
            or query in food["category"].casefold()
            or query in food["description"].casefold()
        ]
    if quick_filter == "Pure Veg":
        foods = [food for food in foods if food["vegetarian"]]
    elif quick_filter == "Popular":
        foods = [food for food in foods if food["rating_value"] >= 4.8]
    elif quick_filter == "Budget" and budget_limit:
        foods = [food for food in foods if food["price"] < budget_limit]
    elif quick_filter == "Homemade":
        foods = [food for food in foods if food["seller"] in {seller["name"] for seller in get_seller_profiles()}]
    elif quick_filter == "Hidden Gems":
        foods = [food for food in foods if food["rating_value"] <= 4.8]
    if price_min is not None:
        foods = [food for food in foods if food["price"] >= price_min]
    if price_max is not None:
        if price_max_exclusive:
            foods = [food for food in foods if food["price"] < price_max]
        else:
            foods = [food for food in foods if food["price"] <= price_max]
    return foods


def home_recommendations(category, quick_filter, budget_limit):
    foods = matching_foods(category, quick_filter, budget_limit)
    sample_fallback = False
    if not foods:
        foods = matching_foods(category, quick_filter, budget_limit, catalog=FOODS)
        sample_fallback = bool(foods)
    foods.sort(key=lambda food: food.get("rating_value", 0), reverse=True)
    sample_catalog_ids = {f"sample-food-{index}" for index in range(len(FOODS))}
    uses_sample_foods = sample_fallback or any(
        food.get("_id") in sample_catalog_ids for food in foods
    )
    return foods[:3], uses_sample_foods


def render_food_grid(foods, key_prefix, show_availability=False, empty_message=None):
    if not foods:
        st.markdown(
            f'<div class="empty-state">{escape(empty_message or "No dishes found just yet. Try another search or category.")}</div>',
            unsafe_allow_html=True,
        )
        return
    with st.container(key=f"food-grid-{key_prefix}"):
        for index, food in enumerate(foods):
            with st.container(key=f"food-card-slot-{key_prefix}-{index}"):
                food_card(food, key_prefix, show_availability=show_availability)


def render_seller_grid(sellers):
    if not sellers:
        st.markdown('<div class="empty-state">No home chefs match your search yet.</div>', unsafe_allow_html=True)
        return
    seller_columns = st.columns(3)
    for index, seller in enumerate(sellers):
        with seller_columns[index % 3]:
            seller_card(seller)


def section_title(kicker, title, copy=None):
    copy_markup = f'<p class="section-copy">{escape(copy)}</p>' if copy else ""
    st.markdown(
        f'<div class="section-heading"><div><div class="section-kicker">{escape(kicker)}</div>'
        f'<h2>{escape(title)}</h2>{copy_markup}</div></div>',
        unsafe_allow_html=True,
    )


def add_food_to_cart(food_name):
    cart = st.session_state.setdefault("cart", {})
    cart[food_name] = cart.get(food_name, 0) + 1
    st.session_state["cart"] = cart
    st.session_state["cart_notice"] = f"{food_name} added to your sample cart."
    food = next(item for item in get_food_catalog() if item["name"] == food_name)
    st.session_state["cart_notice_seller"] = food["seller"]


def change_cart_quantity(food_name, change):
    cart = st.session_state.get("cart", {})
    new_quantity = cart.get(food_name, 0) + change
    if new_quantity <= 0:
        cart.pop(food_name, None)
    else:
        cart[food_name] = new_quantity
    st.session_state["cart"] = cart


def remove_cart_item(food_name):
    cart = st.session_state.get("cart", {})
    cart.pop(food_name, None)
    st.session_state["cart"] = cart


def get_cart_items():
    cart = st.session_state.get("cart", {})
    food_by_name = {food["name"]: food for food in get_food_catalog()}
    return [
        (food_by_name[name], quantity)
        for name, quantity in cart.items()
        if name in food_by_name and quantity > 0
    ]


def reorder_completed_order_items(order, catalog=None):
    catalog = get_food_catalog() if catalog is None else catalog
    foods_by_id = {food.get("_id"): food for food in catalog if food.get("_id")}
    cart = st.session_state.setdefault("cart", {})
    additions = {}
    unavailable = []
    order_items = order.get("items", [])

    for item in order_items:
        item_name = str(item.get("name") or "Unnamed item")
        seller_name = item.get("seller")
        seller_id = item.get("sellerId")
        food_id = item.get("food_id")
        food = foods_by_id.get(food_id) if food_id else None
        reason = None

        if food_id and food is None:
            reason = "no longer in the current menu"
        elif not food:
            matches = [
                candidate
                for candidate in catalog
                if candidate.get("name") == item.get("name")
                and (
                    candidate.get("sellerId") == seller_id
                    if seller_id
                    else candidate.get("seller") == seller_name
                )
            ]
            if len(matches) == 1:
                food = matches[0]
            elif len(matches) > 1:
                reason = "matches more than one menu item for this seller"
            else:
                reason = "no longer in the current menu"

        if food and not reason:
            if seller_id and food.get("sellerId") != seller_id:
                reason = "the current item belongs to a different seller"
            elif not seller_id and seller_name and food.get("seller") != seller_name:
                reason = "the current item belongs to a different seller"

        if food and not reason:
            same_name_items = [
                candidate
                for candidate in catalog
                if candidate.get("name") == food.get("name")
            ]
            if len(same_name_items) > 1:
                reason = "cannot be safely added because the cart identifies items by name"

        if food and not reason and not food_is_available(food):
            reason = "currently unavailable"

        quantity = item.get("quantity")
        if (
            food
            and not reason
            and (
                isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity < 1
            )
        ):
            reason = "has an invalid saved quantity"

        price = food.get("price") if food else None
        if (
            food
            and not reason
            and (
                isinstance(price, bool)
                or not isinstance(price, (int, float))
                or price < 0
            )
        ):
            reason = "does not have a valid current price"

        current_quantity = cart.get(food["name"], 0) if food else 0
        if (
            food
            and not reason
            and (
                isinstance(current_quantity, bool)
                or not isinstance(current_quantity, int)
                or current_quantity < 0
            )
        ):
            reason = "could not be safely combined with the current cart quantity"

        if reason:
            unavailable.append(
                {"name": item_name, "seller": seller_name, "reason": reason}
            )
            continue

        name = food["name"]
        if name not in additions:
            additions[name] = {"food": food, "quantity": 0}
        additions[name]["quantity"] += quantity

    for name, addition in additions.items():
        cart[name] = cart.get(name, 0) + addition["quantity"]
    st.session_state["cart"] = cart

    added_items = [
        {
            "name": name,
            "seller": addition["food"]["seller"],
            "quantity": addition["quantity"],
            "unit_price": addition["food"]["price"],
        }
        for name, addition in additions.items()
    ]
    added_quantity = sum(item["quantity"] for item in added_items)
    if added_quantity:
        st.session_state["checkout_step"] = "cart"
        st.session_state.pop("checkout_pending_order", None)
        st.session_state["checkout_errors"] = {}
    seller_keys = {
        item.get("sellerId") or item.get("seller")
        for item in order_items
        if item.get("sellerId") or item.get("seller")
    }
    return {
        "added_items": added_items,
        "added_quantity": added_quantity,
        "unavailable": unavailable,
        "seller_names": list(dict.fromkeys(
            item.get("seller")
            for item in order_items
            if item.get("seller")
        )),
        "multiple_sellers": len(seller_keys) > 1,
    }


@st.cache_resource
def get_firestore_client():
    try:
        service_account_info = dict(st.secrets["firebase_service_account"])
    except KeyError as error:
        raise OrderStorageError(
          "Firestore is not configured: the [firebase_service_account] section is missing from Streamlit secrets."         ) from error
    except (FileNotFoundError, StreamlitSecretNotFoundError) as error:
        raise OrderStorageError(
            "Streamlit could not load secrets. Verify that .streamlit/secrets.toml exists relative to the project root and contains valid TOML."
        ) from error
    except TypeError as error:
        raise OrderStorageError(
            "The [firebase_service_account] section must contain valid TOML key-value entries."
        ) from error

    try:
        credential = credentials.Certificate(service_account_info)
        try:
            app = firebase_admin.get_app()
        except ValueError:
            app = firebase_admin.initialize_app(credential)
        return firestore.client(app=app)
    except (FirebaseError, GoogleAuthError, KeyError, TypeError, ValueError) as error:
        raise OrderStorageError(
            "Firebase could not initialize from [firebase_service_account]. Check that the section contains valid Firebase Admin service-account fields."
        ) from error


def get_firebase_web_api_key():
    try:
        return st.secrets["firebase_web_api_key"]
    except (KeyError, FileNotFoundError, StreamlitSecretNotFoundError):
        return ""


def verify_customer_id_token(id_token):
    get_firestore_client()
    app = firebase_admin.get_app()
    return firebase_admin_auth.verify_id_token(
        id_token,
        app=app,
        check_revoked=True,
    )


def clear_customer_auth():
    for key in ("customer_id_token", "customer_refresh_token", "customer_uid"):
        st.session_state.pop(key, None)


def store_customer_auth_response(response):
    id_token = response.get("idToken") or response.get("id_token")
    refresh_token = response.get("refreshToken") or response.get("refresh_token")
    response_uid = response.get("localId") or response.get("user_id")
    if not id_token or not refresh_token or not response_uid:
        raise FirebaseAuthError("Firebase Authentication returned incomplete sign-in details.")

    try:
        claims = verify_customer_id_token(id_token)
    except (
        firebase_admin_auth.InvalidIdTokenError,
        firebase_admin_auth.RevokedIdTokenError,
        firebase_admin_auth.UserDisabledError,
        OrderStorageError,
        FirebaseError,
        GoogleAPICallError,
        GoogleAuthError,
        ValueError,
    ) as error:
        raise FirebaseAuthError(
            "Firebase could not verify your account. Check your Firebase configuration and try again."
        ) from error
    verified_uid = claims.get("uid")
    if verified_uid != response_uid:
        raise FirebaseAuthError("Firebase returned an account identity that could not be verified.")

    st.session_state["customer_id_token"] = id_token
    st.session_state["customer_refresh_token"] = refresh_token
    st.session_state["customer_uid"] = verified_uid
    st.session_state.pop("customer_auth_error", None)
    st.session_state["customer_auth_notice"] = "You are signed in securely."


def get_verified_customer_uid():
    id_token = st.session_state.get("customer_id_token")
    if not id_token:
        return None
    try:
        claims = verify_customer_id_token(id_token)
    except firebase_admin_auth.ExpiredIdTokenError:
        try:
            response = refresh_id_token(
                get_firebase_web_api_key(),
                st.session_state.get("customer_refresh_token"),
            )
            store_customer_auth_response(response)
            return st.session_state["customer_uid"]
        except FirebaseAuthError as error:
            clear_customer_auth()
            st.session_state["customer_auth_error"] = str(error)
            return None
    except (
        firebase_admin_auth.InvalidIdTokenError,
        firebase_admin_auth.RevokedIdTokenError,
        firebase_admin_auth.UserDisabledError,
        OrderStorageError,
        FirebaseError,
        GoogleAPICallError,
        GoogleAuthError,
        ValueError,
    ) as error:
        logging.error("Could not verify Savora customer identity: %s", error)
        clear_customer_auth()
        st.session_state["customer_auth_error"] = (
            "Your account could not be verified. Sign in again to continue."
        )
        return None

    verified_uid = claims.get("uid")
    if verified_uid != st.session_state.get("customer_uid"):
        clear_customer_auth()
        st.session_state["customer_auth_error"] = (
            "Your account could not be verified. Sign in again to continue."
        )
        return None
    return verified_uid


def render_customer_auth_panel(key_suffix):
    customer_uid = get_verified_customer_uid()
    if customer_uid:
        notice = st.session_state.pop("customer_auth_notice", None)
        if notice:
            st.success(notice)
        st.caption("Signed in with a verified Savora customer account.")
        if st.button("Sign out", key=f"customer_sign_out_{key_suffix}"):
            clear_customer_auth()
            st.rerun()
        return customer_uid

    auth_error = st.session_state.pop("customer_auth_error", None)
    if auth_error:
        st.error(auth_error)
    with st.expander("Sign in or create a customer account", expanded=False):
        # Keep the account-mode selector outside the form so Streamlit reruns
        # immediately when the user switches modes. This keeps the submit
        # button label and password autocomplete in sync with the selection.
        account_action = st.radio(
            "Customer account",
            ["Sign in", "Create account"],
            horizontal=True,
            key=f"customer_auth_action_{key_suffix}",
        )
        with st.form(f"customer_auth_form_{key_suffix}", clear_on_submit=True):
            email = st.text_input(
                "Email address",
                key=f"customer_auth_email_{key_suffix}",
                autocomplete="email",
            )
            password = st.text_input(
                "Password",
                type="password",
                key=f"customer_auth_password_{key_suffix}",
                autocomplete="new-password" if account_action == "Create account" else "current-password",
            )
            submitted = st.form_submit_button(
                "Create account" if account_action == "Create account" else "Sign in",
                type="primary",
                use_container_width=True,
            )
        if submitted:
            if not email.strip() or not password:
                st.error("Enter your email address and password.")
            else:
                try:
                    response = sign_in_with_email_password(
                        get_firebase_web_api_key(),
                        email,
                        password,
                        create_account=account_action == "Create account",
                    )
                    store_customer_auth_response(response)
                    st.rerun()
                except (FirebaseAuthError, OrderStorageError) as error:
                    st.error(str(error))
                except (FirebaseError, GoogleAPICallError, GoogleAuthError) as error:
                    logging.error("Could not sign in to Savora: %s", error)
                    st.error(
                        "Firebase could not verify your account. Check your Firebase configuration and try again."
                    )
    return None


@st.cache_data(ttl=45)
def get_cached_food_rating_summary(food_id):
    return get_food_rating_summary(get_firestore_client(), food_id)


def save_order_to_firestore(order):
    try:
        order_ref = get_firestore_client().collection("orders").document(order["id"])
        try:
            order_ref.create(order["firestore_data"])
        except AlreadyExists:
            existing_order = order_ref.get()
            if not existing_order.exists or existing_order.to_dict() != order["firestore_data"]:
                raise OrderStorageError(
                    "This order ID already exists with different order details. Please contact support."
                )
    except (FirebaseError, GoogleAPICallError) as error:
        raise OrderStorageError(
            "Firestore could not save your order. Check your connection and Firebase configuration, then try again."
        ) from error


def normalize_mobile_number(mobile):
    mobile = re.sub(r"[\s().-]", "", mobile)
    return mobile[3:] if mobile.startswith("+91") else mobile


def order_from_firestore(order_id, order_data):
    created_at = order_data.get("created_at")
    if not isinstance(created_at, datetime):
        raise OrderStorageError("The saved order has an invalid timestamp. Please contact support.")
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    customer = dict(order_data.get("customer", {}))
    customer["contact"] = customer.get("mobile", "")
    return {
        **order_data,
        "id": order_id,
        "date": created_at.astimezone().strftime("%b %d, %Y · %I:%M %p"),
        "customer": customer,
        "delivery_charge": order_data.get("delivery_fee", 0),
    }


def find_order_for_customer(order_id, mobile):
    try:
        snapshot = get_firestore_client().collection("orders").document(order_id).get()
    except (FirebaseError, GoogleAPICallError) as error:
        raise OrderStorageError(
            "Firestore could not retrieve your order. Check your connection and Firebase configuration, then try again."
        ) from error

    if not snapshot.exists:
        return None
    saved_order = snapshot.to_dict()
    saved_mobile = normalize_mobile_number(saved_order.get("customer", {}).get("mobile", ""))
    if saved_mobile != mobile:
        return None
    return order_from_firestore(snapshot.id, saved_order)


def refresh_session_orders_from_firestore(orders):
    refreshed_orders = []
    errors = []
    seen_order_ids = set()
    for order in orders:
        order_id = order.get("id")
        if order_id in seen_order_ids:
            continue
        if order_id:
            seen_order_ids.add(order_id)
        customer = order.get("customer") or {}
        mobile = normalize_mobile_number(customer.get("mobile", customer.get("contact", "")))
        if not order_id or not mobile:
            refreshed_orders.append(order)
            continue
        try:
            saved_order = find_order_for_customer(order_id, mobile)
        except OrderStorageError as error:
            errors.append(str(error))
            refreshed_orders.append(order)
            continue
        if saved_order is None:
            refreshed_orders.append(order)
            continue
        refreshed_orders.append(saved_order)
    return refreshed_orders, errors


def upsert_session_order(order):
    orders = st.session_state.setdefault("orders", [])
    for index, existing in enumerate(orders):
        if existing.get("id") == order["id"]:
            orders[index] = order
            break
    else:
        orders.insert(0, order)
    st.session_state["orders"] = orders
    lookup_order = st.session_state.get("orders_lookup_result")
    if lookup_order and lookup_order.get("id") == order["id"]:
        st.session_state["orders_lookup_result"] = order


def update_seller_order_status_in_firestore(order_id, seller_name, status):
    try:
        client = get_firestore_client()
        order_ref = client.collection("orders").document(order_id)
        transaction = client.transaction()

        @firestore.transactional
        def update_status(transaction):
            snapshot = order_ref.get(transaction=transaction)
            if not snapshot.exists:
                raise OrderStorageError("This order is no longer available.")
            order_data = snapshot.to_dict() or {}
            if not any(
                item.get("seller") == seller_name
                for item in order_data.get("items", [])
            ):
                raise OrderStorageError("This order does not belong to this seller.")

            current_status = get_seller_order_status(order_data, seller_name)
            if status == current_status:
                return order_data
            if status not in SELLER_STATUS_TRANSITIONS.get(current_status, ()):
                raise OrderStorageError(
                    f"This order cannot move from {current_status} to {status}."
                )

            stored_statuses = order_data.get("seller_statuses")
            seller_statuses = dict(stored_statuses) if isinstance(stored_statuses, dict) else {}
            seller_statuses[seller_name] = status
            updated_order = {
                **order_data,
                "seller_statuses": seller_statuses,
            }
            updated_order["status"] = get_order_status(updated_order)
            updated_order["updated_at"] = datetime.now(timezone.utc)
            transaction.update(
                order_ref,
                {
                    "seller_statuses": seller_statuses,
                    "status": updated_order["status"],
                    "updated_at": updated_order["updated_at"],
                },
            )
            return updated_order

        updated_order = update_status(transaction)
        return order_from_firestore(order_id, updated_order)
    except OrderStorageError:
        raise
    except (FirebaseError, GoogleAPICallError) as error:
        raise OrderStorageError(
            "Firestore could not update this order. Check your connection and try again."
        ) from error


def cancel_order_in_firestore(order_id):
    try:
        client = get_firestore_client()
        order_ref = client.collection("orders").document(order_id)
        transaction = client.transaction()

        @firestore.transactional
        def cancel_order(transaction):
            snapshot = order_ref.get(transaction=transaction)
            if not snapshot.exists:
                raise OrderStorageError("This order is no longer available.")
            order_data = snapshot.to_dict() or {}
            stored_statuses = order_data.get("seller_statuses")
            seller_statuses = dict(stored_statuses) if isinstance(stored_statuses, dict) else {}
            current_status = get_order_status(order_data)
            all_sellers_pending = all(
                normalize_order_status(status) == "Pending"
                for status in seller_statuses.values()
            )
            if current_status != "Pending" or not all_sellers_pending:
                raise OrderStorageError(
                    "This order can only be cancelled before a seller accepts it."
                )

            cancelled_at = datetime.now(timezone.utc)
            seller_statuses = {
                seller_name: "Cancelled"
                for seller_name in seller_statuses
            }
            updated_order = {
                **order_data,
                "status": "Cancelled",
                "seller_statuses": seller_statuses,
                "cancelled_at": cancelled_at,
            }
            transaction.update(
                order_ref,
                {
                    "status": "Cancelled",
                    "seller_statuses": seller_statuses,
                    "cancelled_at": cancelled_at,
                },
            )
            return updated_order

        updated_order = cancel_order(transaction)
        return order_from_firestore(order_id, updated_order)
    except OrderStorageError:
        raise
    except (FirebaseError, GoogleAPICallError) as error:
        raise OrderStorageError(
            "Firestore could not cancel this order. Check your connection and try again."
        ) from error


def stop_live_order_listeners(keep_keys=()):
    listeners = st.session_state.setdefault("live_order_listeners", {})
    for listener_key in list(listeners):
        if listener_key in keep_keys:
            continue
        listener = listeners.pop(listener_key)
        watch = listener.get("watch")
        if watch is None:
            continue
        try:
            watch.unsubscribe()
        except (FirebaseError, GoogleAPICallError) as error:
            logging.warning(
                "Could not stop Savora order listener %s: %s",
                listener_key,
                error,
            )


def ensure_live_order_listener(listener_key, subscribe):
    listeners = st.session_state.setdefault("live_order_listeners", {})
    listener = listeners.setdefault(
        listener_key,
        {
            "events": Queue(),
            "watch": None,
            "error": None,
            "retry_at": None,
            "started_at": datetime.now(timezone.utc),
            "last_received": None,
        },
    )
    now = datetime.now(timezone.utc)
    if listener["watch"] is not None:
        return listener
    retry_at = listener.get("retry_at")
    if retry_at and now < retry_at:
        return listener
    try:
        listener["watch"] = subscribe(
            lambda *args: listener["events"].put(args)
        )
        listener["error"] = None
        listener["started_at"] = now
        listener["retry_at"] = None
    except (OrderStorageError, FirebaseError, GoogleAPICallError) as error:
        logging.error(
            "Could not start Savora order listener %s: %s",
            listener_key,
            error,
        )
        listener["error"] = (
            "Live updates are temporarily unavailable. Use Refresh or try again shortly."
        )
        listener["retry_at"] = now + timedelta(seconds=30)
    return listener


def start_order_document_listener(order_id):
    listener_key = f"order:{order_id}"
    return ensure_live_order_listener(
        listener_key,
        lambda callback: get_firestore_client()
        .collection("orders")
        .document(order_id)
        .on_snapshot(callback),
    )


def start_seller_orders_listener(seller_name):
    listener_key = f"seller:{seller_name}"
    seller_status_field = FieldPath("seller_statuses", seller_name).to_api_repr()
    return ensure_live_order_listener(
        listener_key,
        lambda callback: get_firestore_client()
        .collection("orders")
        .where(
            filter=firestore.FieldFilter(
                seller_status_field,
                "in",
                SELLER_ORDER_QUERY_STATUSES,
            )
        )
        .on_snapshot(callback),
    )


def consume_order_listener_events(listener_key, seller_name=None):
    listener = st.session_state.setdefault("live_order_listeners", {}).get(
        listener_key
    )
    if not listener:
        return
    while True:
        try:
            event_args = listener["events"].get_nowait()
        except Empty:
            break

        try:
            snapshots = event_args[0]
            if seller_name is None:
                snapshot = snapshots[0] if snapshots else None
                if snapshot is None or not snapshot.exists:
                    listener["error"] = "This saved order is no longer available."
                    continue
                order = order_from_firestore(snapshot.id, snapshot.to_dict() or {})
                upsert_session_order(order)
            else:
                remote_orders = []
                for snapshot in snapshots:
                    remote_orders.append(
                        order_from_firestore(
                            snapshot.id,
                            snapshot.to_dict() or {},
                        )
                    )
                existing_orders = st.session_state.get("orders", [])
                other_orders = [
                    order
                    for order in existing_orders
                    if not any(
                        item.get("seller") == seller_name
                        for item in order.get("items", [])
                    )
                ]
                st.session_state["orders"] = remote_orders + other_orders
            listener["last_received"] = datetime.now(timezone.utc)
            listener["error"] = None
        except OrderStorageError as error:
            logging.error("Could not apply Savora order update: %s", error)
            listener["error"] = str(error)


def listener_status_message(listener):
    if not listener:
        return "Live order updates are not connected."
    if listener.get("error"):
        return listener["error"]
    if listener.get("last_received") is None:
        if datetime.now(timezone.utc) - listener["started_at"] > timedelta(seconds=15):
            return "Still waiting for Firestore. Use Refresh to reconnect."
        return "Connecting to live order updates…"
    return "Live order updates are on."


def clear_checkout_form():
    for field in (
        "checkout_customer_name",
        "checkout_contact_number",
        "checkout_delivery_address",
        "checkout_city_area",
        "checkout_pincode",
        "checkout_landmark",
        "checkout_instructions",
        "checkout_remember_details",
        "checkout_reuse_saved_details",
    ):
        st.session_state.pop(field, None)


def begin_checkout():
    st.session_state["checkout_step"] = "details"
    st.session_state["checkout_errors"] = {}
    st.session_state.pop("checkout_pending_order", None)
    st.session_state.pop("selected_order_id", None)


def return_to_cart():
    st.session_state["checkout_step"] = "cart"
    st.session_state.pop("checkout_pending_order", None)


def reuse_saved_checkout_details():
    saved_details = st.session_state.get("checkout_saved_details")
    if not saved_details:
        return
    fields = {
        "checkout_customer_name": "name",
        "checkout_contact_number": "mobile",
        "checkout_delivery_address": "address",
        "checkout_city_area": "city_area",
        "checkout_pincode": "pincode",
        "checkout_landmark": "landmark",
        "checkout_instructions": "instructions",
    }
    for field, detail in fields.items():
        st.session_state[field] = saved_details.get(detail, "")


def edit_checkout_details():
    details = st.session_state.get("checkout_details", {})
    fields = {
        "checkout_customer_name": "name",
        "checkout_contact_number": "mobile",
        "checkout_delivery_address": "address",
        "checkout_city_area": "city_area",
        "checkout_pincode": "pincode",
        "checkout_landmark": "landmark",
        "checkout_instructions": "instructions",
    }
    for field, detail in fields.items():
        st.session_state[field] = details.get(detail, "")
    st.session_state["checkout_step"] = "details"
    st.session_state["checkout_errors"] = {}
    st.session_state.pop("checkout_pending_order", None)


def validate_checkout_details():
    fulfillment = st.session_state.get("checkout_fulfillment", "Delivery")
    name = st.session_state.get("checkout_customer_name", "").strip()
    mobile = normalize_mobile_number(st.session_state.get("checkout_contact_number", ""))
    address = st.session_state.get("checkout_delivery_address", "").strip()
    city_area = st.session_state.get("checkout_city_area", "").strip()
    pincode = st.session_state.get("checkout_pincode", "").strip()
    landmark = st.session_state.get("checkout_landmark", "").strip()
    instructions = st.session_state.get("checkout_instructions", "").strip()

    errors = {}
    if len(name.split()) < 2:
        errors["name"] = "Enter your full name (first and last name)."
    if not re.fullmatch(r"[6-9]\d{9}", mobile):
        errors["mobile"] = "Enter a valid 10-digit Indian mobile number."
    if fulfillment == "Delivery":
        if not address:
            errors["address"] = "Enter the delivery address."
        if not city_area:
            errors["city_area"] = "Enter the city or area."
        if not re.fullmatch(r"[1-9]\d{5}", pincode):
            errors["pincode"] = "Enter a valid 6-digit PIN code."

    st.session_state["checkout_errors"] = errors
    if errors:
        return False

    details = {
        "name": name,
        "mobile": mobile,
        "address": address if fulfillment == "Delivery" else "",
        "city_area": city_area if fulfillment == "Delivery" else "",
        "pincode": pincode if fulfillment == "Delivery" else "",
        "landmark": landmark if fulfillment == "Delivery" else "",
        "instructions": instructions if fulfillment == "Delivery" else "",
    }
    st.session_state["checkout_details"] = details
    if st.session_state.get("checkout_remember_details"):
        st.session_state["checkout_saved_details"] = deepcopy(details)
    st.session_state["checkout_step"] = "review"
    return True


def render_checkout_summary(items, fulfillment):
    subtotal = sum(food["price"] * quantity for food, quantity in items)
    delivery_charge = SAMPLE_DELIVERY_CHARGE if fulfillment == "Delivery" else 0
    item_rows = "".join(
        f'<div class="checkout-summary-item"><span>{escape(food["name"])} × {quantity}'
        f'<br><span class="checkout-item-detail">₹{food["price"]} each</span></span>'
        f'<strong>₹{food["price"] * quantity}</strong></div>'
        for food, quantity in items
    )
    charge_label = "Sample delivery charge" if fulfillment == "Delivery" else "Pickup"
    st.markdown(
        f'<div class="checkout-panel"><h3>Order summary</h3>{item_rows}'
        f'<div class="cart-total"><span>Subtotal</span><strong>₹{subtotal}</strong></div>'
        f'<div class="cart-total"><span>{charge_label}</span><strong>₹{delivery_charge}</strong></div>'
        f'<div class="cart-total cart-total-final"><span>Total</span><strong>₹{subtotal + delivery_charge}</strong></div></div>',
        unsafe_allow_html=True,
    )


def place_sample_order():
    if st.session_state.get("order_save_in_progress"):
        errors = st.session_state.get("checkout_errors", {})
        st.session_state["checkout_errors"] = {
            **errors,
            "processing": True,
        }
        return
    errors = st.session_state.get("checkout_errors", {})
    if "processing" in errors:
        errors = {key: value for key, value in errors.items() if key != "processing"}
        st.session_state["checkout_errors"] = errors
    customer_uid = get_verified_customer_uid()
    if not customer_uid:
        st.session_state["checkout_errors"] = {
            **st.session_state.get("checkout_errors", {}),
            "form": "Sign in or create a customer account before placing your order.",
        }
        return
    items = get_cart_items()
    details = st.session_state.get("checkout_details")
    if not items or not details:
        st.session_state["checkout_step"] = "details"
        st.session_state["checkout_errors"] = {
            "form": "Review your details and add at least one item before confirming."
        }
        return

    fulfillment = st.session_state.get("checkout_fulfillment", "Delivery")
    order = st.session_state.get("checkout_pending_order")
    if order and order.get("firestore_data", {}).get("customer_uid") != customer_uid:
        st.session_state.pop("checkout_pending_order", None)
        st.session_state["checkout_details"] = {}
        st.session_state["checkout_step"] = "details"
        st.session_state["checkout_errors"] = {
            "form": "Your signed-in account changed. Please review your checkout details again."
        }
        return
    if not order:
        subtotal = sum(food["price"] * quantity for food, quantity in items)
        delivery_fee = SAMPLE_DELIVERY_CHARGE if fulfillment == "Delivery" else 0
        order_id = f"SAV-{uuid4().hex.upper()}"
        created_at = datetime.now(timezone.utc)
        firestore_data = {
            "order_id": order_id,
            "created_at": created_at,
            "status": "Pending",
            "customer_uid": customer_uid,
            "fulfillment": fulfillment,
            "customer": {
                "name": details["name"],
                "mobile": details["mobile"],
                "address": details["address"],
                "city_area": details["city_area"],
                "pincode": details["pincode"],
                "landmark": details["landmark"],
                "instructions": details["instructions"],
            },
            "seller_statuses": {
                seller_name: "Pending"
                for seller_name in {food["seller"] for food, _ in items}
            },
            "items": [
                {
                    "food_id": food.get("_id"),
                    "name": food["name"],
                    "seller": food["seller"],
                    "sellerId": food["sellerId"],
                    "price": food["price"],
                    "quantity": quantity,
                    "category": food["category"],
                }
                for food, quantity in items
            ],
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "total": subtotal + delivery_fee,
        }
        order = order_from_firestore(order_id, firestore_data)
        order["firestore_data"] = firestore_data
        st.session_state["checkout_pending_order"] = order

    st.session_state["order_save_in_progress"] = True
    try:
        save_order_to_firestore(order)
    except OrderStorageError as error:
        logging.error("Could not save Savora order: %s", error)
        st.session_state["checkout_errors"] = {
            **st.session_state.get("checkout_errors", {}),
            "form": str(error),
        }
        return
    finally:
        st.session_state["order_save_in_progress"] = False

    order.pop("firestore_data", None)
    orders = st.session_state.setdefault("orders", [])
    if not any(existing.get("id") == order["id"] for existing in orders):
        orders.insert(0, order)
    st.session_state["orders"] = orders
    st.session_state["selected_order_id"] = order["id"]
    st.session_state.pop("checkout_pending_order", None)
    st.session_state["cart"] = {}
    st.session_state["checkout_errors"] = {}
    st.session_state["checkout_details"] = {}
    st.session_state["checkout_step"] = "cart"
    st.session_state["checkout_reuse_saved_details"] = False
    st.session_state["cart_notice"] = ""
    st.session_state["active_view"] = "order_confirmation"
    clear_checkout_form()


def render_cart_page():
    if st.button("← Continue exploring", key="cart_continue_explore"):
        st.session_state["active_view"] = "explore"
        st.rerun()

    section_title("Your Savora basket", "Shopping Cart", "Review your cart and place your order.")
    st.markdown(
        '<div class="checkout-privacy"><strong>Order information:</strong> Your checkout details and order '
        'are saved securely to Firestore. No payment is processed and no real delivery is arranged.</div>',
        unsafe_allow_html=True,
    )
    if not render_customer_auth_panel("cart"):
        st.caption("Sign in before checkout so your completed orders can be securely reviewed.")
    items = get_cart_items()
    if not items:
        st.session_state["checkout_step"] = "cart"
        st.session_state["checkout_details"] = {}
        st.session_state["checkout_errors"] = {}
        clear_checkout_form()
        st.markdown(
            '<div class="empty-state">Your cart is empty. Explore homemade meals and add a dish to get started.</div>',
            unsafe_allow_html=True,
        )
        if st.button("Explore homemade food", key="empty_cart_explore", use_container_width=True):
            st.session_state["active_view"] = "explore"
            st.rerun()
        return

    cart_column, summary_column = st.columns([1.5, 1])
    checkout_step = st.session_state.setdefault("checkout_step", "cart")
    with cart_column:
        with st.container(key="cart-items"):
            for food, quantity in items:
                image_column, detail_column, quantity_column = st.columns([1, 2.8, 1.8])
                with image_column:
                    show_image(food["image"], width=80)
                with detail_column:
                    st.markdown(f"**{food['name']}**")
                    st.caption(f"Made by {food['seller']}")
                    st.markdown(f"₹{food['price']} each")
                    st.button(
                        "Remove",
                        key=f"cart_remove_{food['name']}",
                        on_click=remove_cart_item,
                        args=(food["name"],),
                    )
                with quantity_column:
                    st.caption("Quantity")
                    decrease_column, increase_column = st.columns(2)
                    with decrease_column:
                        st.button(
                            "−",
                            key=f"cart_decrease_{food['name']}",
                            help="Decrease quantity",
                            on_click=change_cart_quantity,
                            args=(food["name"], -1),
                        )
                    with increase_column:
                        st.button(
                            "＋",
                            key=f"cart_increase_{food['name']}",
                            help="Increase quantity",
                            on_click=change_cart_quantity,
                            args=(food["name"], 1),
                        )
                    st.caption(str(quantity))
                st.markdown("---")

    with summary_column:
        fulfillment = st.radio(
            "Delivery or pickup",
            ["Delivery", "Pickup"],
            horizontal=True,
            key="checkout_fulfillment",
            disabled=checkout_step == "review",
        )
        render_checkout_summary(items, fulfillment)

    if checkout_step == "cart":
        st.button(
            "Checkout",
            key="begin_checkout",
            type="primary",
            use_container_width=True,
            on_click=begin_checkout,
        )
        return

    if checkout_step == "details":
        section_title("Almost there", "Your details")
        st.caption("Required fields are marked with *. For pickup, only your name and mobile number are needed.")
        if st.session_state.get("checkout_saved_details"):
            st.checkbox(
                "Reuse details saved earlier in this session",
                key="checkout_reuse_saved_details",
                on_change=reuse_saved_checkout_details,
            )

        errors = st.session_state.get("checkout_errors", {})
        if errors.get("form"):
            st.error(errors["form"])
        with st.form("customer_details_form"):
            st.text_input(
                "Customer full name *",
                key="checkout_customer_name",
                placeholder="For example, Asha Patil",
            )
            if errors.get("name"):
                st.error(errors["name"])
            st.text_input(
                "Mobile number *",
                key="checkout_contact_number",
                placeholder="9876543210",
                help="Enter a 10-digit Indian mobile number.",
            )
            if errors.get("mobile"):
                st.error(errors["mobile"])

            if fulfillment == "Delivery":
                st.text_area(
                    "Delivery address *",
                    key="checkout_delivery_address",
                    placeholder="House or flat number, street, and building",
                    height=78,
                )
                if errors.get("address"):
                    st.error(errors["address"])
                city_column, pincode_column = st.columns(2)
                with city_column:
                    st.text_input(
                        "City / area *",
                        key="checkout_city_area",
                        placeholder="Ahilyanagar",
                    )
                    if errors.get("city_area"):
                        st.error(errors["city_area"])
                with pincode_column:
                    st.text_input(
                        "PIN code *",
                        key="checkout_pincode",
                        placeholder="414001",
                        max_chars=6,
                    )
                    if errors.get("pincode"):
                        st.error(errors["pincode"])
                st.text_input(
                    "Landmark (optional)",
                    key="checkout_landmark",
                    placeholder="Near the main market",
                )
                st.text_area(
                    "Delivery instructions (optional)",
                    key="checkout_instructions",
                    placeholder="Any helpful directions for the address",
                    height=72,
                )
            else:
                st.caption("Pickup selected. Delivery address details are not requested.")

            st.checkbox(
                "Remember these details for my next checkout in this session",
                key="checkout_remember_details",
            )
            st.form_submit_button(
                "Review order",
                type="primary",
                use_container_width=True,
                on_click=validate_checkout_details,
            )
        st.button("Back to basket", key="checkout_back_to_cart", on_click=return_to_cart)
        return

    details = st.session_state.get("checkout_details", {})
    section_title("Review before confirming", "Check your details")
    customer_lines = [
        f'<strong>{escape(details.get("name", ""))}</strong>',
        f'Mobile: {escape(details.get("mobile", ""))}',
    ]
    if fulfillment == "Delivery":
        address = ", ".join(
            value for value in (
                details.get("address", ""),
                details.get("city_area", ""),
                details.get("pincode", ""),
            ) if value
        )
        customer_lines.append(f'Delivery address: {escape(address)}')
        if details.get("landmark"):
            customer_lines.append(f'Landmark: {escape(details["landmark"])}')
        if details.get("instructions"):
            customer_lines.append(f'Instructions: {escape(details["instructions"])}')
    st.markdown(
        f'<div class="checkout-review-detail">{"<br>".join(customer_lines)}</div>',
        unsafe_allow_html=True,
    )
    errors = st.session_state.get("checkout_errors", {})
    if errors.get("form"):
        st.error(errors["form"])
    if errors.get("processing"):
        st.warning("An order is already being processed. Please wait for it to finish before trying again.")
    render_checkout_summary(items, fulfillment)

    with st.container(key="checkout-review-actions"):
        edit_column, basket_column, confirm_column = st.columns([1, 1, 1.5])
        with edit_column:
            st.button(
                "Back to Details",
                key="back_to_checkout_details",
                use_container_width=True,
                on_click=edit_checkout_details,
            )
        with basket_column:
            st.button(
                "Edit basket",
                key="review_edit_basket",
                use_container_width=True,
                on_click=return_to_cart,
            )
        with confirm_column:
            st.button(
                "Place Order",
                key="confirm_sample_order",
                type="primary",
                use_container_width=True,
                on_click=place_sample_order,
            )


def render_order_confirmation_page():
    order = next(
        (
            item
            for item in st.session_state.get("orders", [])
            if item["id"] == st.session_state.get("selected_order_id")
        ),
        None,
    )
    if not order:
        st.warning("No saved order is selected.")
        return

    if st.button("← Back to Explore", key="confirmation_back_explore"):
        st.session_state["active_view"] = "explore"
        st.rerun()
    section_title("Thank you", "Order confirmed")
    st.success(f"Your order {order['id']} was saved successfully.")
    st.caption(f"{order['date']} · {get_order_status(order)} · {order['fulfillment']}")
    st.markdown("#### Ordered items")
    for item in order["items"]:
        st.markdown(
            f"**{item['name']}** · {item['seller']} · {item['quantity']} × ₹{item['price']} "
            f"= ₹{item['quantity'] * item['price']}"
        )
    st.markdown(
        f'<div class="cart-summary"><div class="cart-total"><span>Subtotal</span><strong>₹{order["subtotal"]}</strong></div>'
        f'<div class="cart-total"><span>{"Sample delivery charge" if order["fulfillment"] == "Delivery" else "Pickup"}</span>'
        f'<strong>₹{order["delivery_charge"]}</strong></div>'
        f'<div class="cart-total cart-total-final"><span>Total (not paid)</span><strong>₹{order["total"]}</strong></div></div>',
        unsafe_allow_html=True,
    )
    st.caption("No payment was taken and no delivery was arranged.")
    if st.button("View My Orders", key="confirmation_my_orders"):
        st.session_state["active_view"] = "orders"
        st.rerun()


@st.fragment(run_every="2s")
def render_my_orders_page():
    section_title("Your Savora history", "My Orders", "View your saved orders.")
    st.caption("To retrieve an order from another session, enter its order ID and the mobile number used at checkout.")
    if st.button("Refresh saved orders", key="refresh_saved_orders"):
        stop_live_order_listeners()
        orders, errors = refresh_session_orders_from_firestore(
            st.session_state.get("orders", [])
        )
        st.session_state["orders"] = orders
        st.session_state["orders_firestore_errors"] = errors
    for error in st.session_state.get("orders_firestore_errors", []):
        st.warning(error)

    with st.form("order_lookup_form"):
        lookup_order_id = st.text_input("Order ID", placeholder="SAV-...")
        lookup_mobile = st.text_input("Mobile number", placeholder="9876543210", max_chars=13)
        lookup_submitted = st.form_submit_button("Find order")

    if lookup_submitted:
        clean_order_id = lookup_order_id.strip().upper()
        clean_mobile = normalize_mobile_number(lookup_mobile)
        st.session_state.pop("orders_lookup_result", None)
        st.session_state.pop("orders_lookup_error", None)
        if not re.fullmatch(r"SAV-[A-F0-9]{32}", clean_order_id):
            st.session_state["orders_lookup_error"] = "Enter a valid order ID."
        elif not re.fullmatch(r"[6-9]\d{9}", clean_mobile):
            st.session_state["orders_lookup_error"] = "Enter the 10-digit mobile number used at checkout."
        else:
            try:
                order = find_order_for_customer(clean_order_id, clean_mobile)
                if order:
                    upsert_session_order(order)
                    st.session_state["orders_lookup_result"] = order
                else:
                    st.session_state["orders_lookup_error"] = (
                        "No saved order matched that order ID and mobile number."
                    )
            except OrderStorageError as error:
                logging.error("Could not retrieve Savora order: %s", error)
                st.session_state["orders_lookup_error"] = str(error)

    if st.session_state.get("orders_lookup_error"):
        st.error(st.session_state["orders_lookup_error"])

    orders = st.session_state.get("orders", [])
    lookup_order = st.session_state.get("orders_lookup_result")
    if lookup_order and not any(order["id"] == lookup_order["id"] for order in orders):
        orders = [lookup_order, *orders]

    active_order_ids = {
        order["id"]
        for order in orders
        if order.get("id")
        and get_order_status(order)
        not in ("Completed", "Rejected", "Cancelled")
    }
    listener_keys = {f"order:{order_id}" for order_id in active_order_ids}
    for order_id in active_order_ids:
        start_order_document_listener(order_id)
    stop_live_order_listeners(listener_keys)
    for listener_key in listener_keys:
        consume_order_listener_events(listener_key)

    orders = st.session_state.get("orders", [])
    lookup_order = st.session_state.get("orders_lookup_result")
    if lookup_order and not any(order["id"] == lookup_order["id"] for order in orders):
        orders = [lookup_order, *orders]
    if not orders:
        st.markdown(
            '<div class="empty-state"><strong>No orders yet</strong><br>'
            'Your Savora orders will appear here after checkout. You can also find a past order '
            'with its order ID and checkout mobile number.</div>',
            unsafe_allow_html=True,
        )
        if st.button("Explore homemade food", key="orders_explore_food"):
            st.session_state["active_view"] = "explore"
            st.rerun()
        return

    for order in orders:
        with st.container(border=True):
            order_id = str(order["id"])
            status = get_order_status(order)
            status_markup = order_status_markup(status)
            st.markdown(
                f'<div><strong>Order ID: {escape(order_id)}</strong> &nbsp; '
                f'{status_markup}</div>',
                unsafe_allow_html=True,
            )
            st.markdown(
                f'<div class="order-status-message">{escape(order_status_message(status))}</div>',
                unsafe_allow_html=True,
            )
            st.caption(
                f'{escape(str(order.get("date", "Date unavailable")))} · '
                f'{escape(str(order.get("fulfillment", "Delivery")))}'
            )
            listener = st.session_state.get("live_order_listeners", {}).get(
                f"order:{order_id}"
            )
            if status in ("Completed", "Rejected", "Cancelled"):
                st.caption("Order updates are complete.")
            elif listener and listener.get("error"):
                st.warning(listener_status_message(listener))
            else:
                st.caption(listener_status_message(listener))

            seller_names = list(dict.fromkeys(
                item.get("seller", "Seller")
                for item in order.get("items", [])
            ))
            st.markdown(
                f'**Seller{"s" if len(seller_names) != 1 else ""}:** '
                f'{escape(", ".join(str(name) for name in seller_names) or "Seller unavailable")}'
            )
            seller_statuses = order.get("seller_statuses")
            if not isinstance(seller_statuses, dict):
                seller_statuses = {}
            if len(seller_statuses) > 1:
                for seller, seller_status in seller_statuses.items():
                    st.markdown(
                        f'<div class="seller-order-status">{escape(str(seller))}: '
                        f'{order_status_markup(normalize_order_status(seller_status))}</div>',
                        unsafe_allow_html=True,
                    )
                    st.markdown(
                        order_tracker_markup(normalize_order_status(seller_status)),
                        unsafe_allow_html=True,
                    )
            else:
                st.markdown(order_tracker_markup(status), unsafe_allow_html=True)
            st.markdown("**Items**")
            for item in order.get("items", []):
                item_name = escape(str(item.get("name", "Item")))
                seller_name = escape(str(item.get("seller", "Seller")))
                quantity = escape(str(item.get("quantity", 1)))
                price = item.get("price", 0)
                line_total = item.get("quantity", 1) * price
                st.markdown(
                    f'<div class="order-item">{item_name} × {quantity} · '
                    f'{seller_name}<span style="float:right">₹{escape(str(line_total))}</span></div>',
                    unsafe_allow_html=True,
                )
            st.markdown(f'**Total: ₹{escape(str(order.get("total", 0)))}**')
            can_cancel = status == "Pending" and all(
                normalize_order_status(value) == "Pending"
                for value in seller_statuses.values()
            )
            confirmation_id = st.session_state.get("confirm_cancel_order_id")
            if can_cancel and confirmation_id != order_id:
                if st.button("Cancel order", key=f"cancel_order_{order_id}"):
                    st.session_state["confirm_cancel_order_id"] = order_id
                    st.rerun()
            elif can_cancel and confirmation_id == order_id:
                st.warning("Cancel this pending order? This action cannot be undone.")
                confirm_column, keep_column = st.columns(2)
                with confirm_column:
                    if st.button(
                        "Confirm cancellation",
                        key=f"confirm_cancel_order_{order_id}",
                        type="primary",
                    ):
                        try:
                            cancelled_order = cancel_order_in_firestore(order_id)
                            upsert_session_order(cancelled_order)
                            st.session_state.pop("confirm_cancel_order_id", None)
                            st.success("Your order was cancelled.")
                            st.rerun()
                        except OrderStorageError as error:
                            logging.error("Could not cancel Savora order: %s", error)
                            st.error(str(error))
                with keep_column:
                    if st.button("Keep order", key=f"keep_order_{order_id}"):
                        st.session_state.pop("confirm_cancel_order_id", None)
                        st.rerun()
            elif confirmation_id == order_id:
                st.info("This order is no longer eligible for cancellation.")
                st.session_state.pop("confirm_cancel_order_id", None)
            if status == "Completed":
                if st.button("Reorder", key=f"reorder_order_{order_id}", type="primary"):
                    with st.spinner("Checking today's menu and adding available items..."):
                        result = reorder_completed_order_items(order)
                    st.session_state["reorder_result"] = {
                        "order_id": order_id,
                        **result,
                    }
                reorder_result = st.session_state.get("reorder_result")
                if reorder_result and reorder_result.get("order_id") == order_id:
                    render_reorder_result(reorder_result, order_id)
            if st.button("View order details", key=f"view_order_{order_id}"):
                st.session_state["selected_order_id"] = order["id"]
                st.session_state["active_view"] = "order_confirmation"
                st.rerun()


def order_status_message(status):
    return {
        "Pending": "Waiting for the seller to accept your order.",
        "Accepted": "The seller accepted your order.",
        "Preparing": "Your food is being prepared.",
        "Ready": "Your order is ready.",
        "Completed": "Your order is complete.",
        "Rejected": "The seller could not accept this order.",
        "Cancelled": "This order was cancelled before it was accepted.",
        "In progress": "Your order is moving forward with the seller.",
    }.get(status, "Your order status is being updated.")


def render_reorder_result(result, order_id):
    if result["multiple_sellers"]:
        seller_names = ", ".join(
            escape(str(name)) for name in result["seller_names"]
        )
        st.info(
            f"This order included multiple kitchens ({seller_names}). "
            "Available items are kept with their original sellers in your cart."
        )

    if result["added_quantity"]:
        st.success(
            f'Added {result["added_quantity"]} item(s) to your cart using current menu prices.'
        )
        st.caption("Prices shown in your cart are current menu prices, not the prices from the old order.")
        for item in result["added_items"]:
            st.markdown(
                f'- {item["quantity"]} × {escape(item["name"])} · '
                f'{escape(str(item["seller"]))} · ₹{escape(str(item["unit_price"]))} each'
            )
        if st.button("View updated cart", key=f"view_reordered_cart_{order_id}"):
            st.session_state["active_view"] = "cart"
            st.rerun()
    elif result["unavailable"]:
        st.warning("No items were added because none are currently available.")
    else:
        st.info("This order did not contain any items to reorder.")

    if result["unavailable"]:
        st.warning("These items were skipped:")
        for item in result["unavailable"]:
            seller_label = (
                f" · {escape(str(item['seller']))}" if item.get("seller") else ""
            )
            st.markdown(
                f'- {escape(item["name"])}{seller_label}: {escape(item["reason"])}'
            )


def render_customer_feedback():
    feedback = st.session_state.pop("customer_profile_feedback", None)
    if feedback:
        if feedback[0] == "error":
            st.error(feedback[1])
        else:
            st.success(feedback[1])


def render_customer_profile_form():
    profile = get_customer_profile()
    image_column, form_column = st.columns([1, 2.2])
    with image_column:
        if profile["image"]:
            image_source = escape(get_image_source(profile["image"]), quote=True)
            st.markdown(
                f'<div class="profile-avatar"><img src="{image_source}" alt="Demo customer profile picture"></div>',
                unsafe_allow_html=True,
            )
        else:
            initials = "".join(part[0] for part in profile["name"].split()[:2]).upper() or "SD"
            st.markdown(
                f'<div class="profile-avatar">{escape(initials)}</div>',
                unsafe_allow_html=True,
            )
        st.caption("Demo profile picture")
    with form_column:
        with st.form("customer_profile_form"):
            name = st.text_input("Customer name", value=profile["name"], key="customer_profile_name")
            email = st.text_input("Email address", value=profile["email"], key="customer_profile_email")
            contact = st.text_input("Contact number", value=profile["contact"], key="customer_profile_contact")
            profile_image = st.file_uploader(
                "Upload profile picture (optional, up to 5 MB)",
                type=["png", "jpg", "jpeg", "webp"],
                key="customer_profile_image_upload",
            )
            submitted = st.form_submit_button(
                "Save profile",
                type="primary",
                use_container_width=True,
            )
        if submitted:
            clean_name = name.strip()
            clean_email = email.strip()
            clean_contact = contact.strip()
            if not clean_name:
                st.session_state["customer_profile_feedback"] = ("error", "Enter a demo customer name.")
            elif clean_email and ("@" not in clean_email or "." not in clean_email.rsplit("@", 1)[-1]):
                st.session_state["customer_profile_feedback"] = ("error", "Enter a valid demo email address.")
            elif clean_contact and (len(clean_contact) != 10 or not clean_contact.isdigit()):
                st.session_state["customer_profile_feedback"] = ("error", "Use a 10-digit sample contact number.")
            elif profile_image and profile_image.size > 5 * 1024 * 1024:
                st.session_state["customer_profile_feedback"] = ("error", "Choose a profile picture that is 5 MB or smaller.")
            else:
                with st.spinner("Saving profile..."):
                    profile.update({"name": clean_name, "email": clean_email, "contact": clean_contact})
                    if profile_image:
                        profile["image"] = {
                            "data": profile_image.getvalue(),
                            "mime_type": profile_image.type,
                        }
                    st.session_state["customer_profile"] = profile
                    st.session_state["customer_profile_feedback"] = (
                        "success",
                        "Profile saved for this session. It was not written to Firestore.",
                    )
                st.rerun()
    render_customer_feedback()


def render_customer_addresses():
    addresses = get_customer_addresses()
    section_title("Your delivery details", "Saved addresses", "Save multiple demo addresses for future test checkouts.")
    with st.expander("＋ Add a new address", expanded=not addresses):
        with st.form("customer_add_address_form", clear_on_submit=True):
            label = st.text_input("Address label", placeholder="Home, Work, etc.")
            line = st.text_area("Address", placeholder="Use a fictional sample address.")
            city = st.text_input("City or area", value="Ahilyanagar, Maharashtra")
            make_default = st.checkbox("Set as my default address", value=not addresses)
            add_submitted = st.form_submit_button("Save address", use_container_width=True)
        if add_submitted:
            if not label.strip() or not line.strip() or not city.strip():
                st.error("Enter an address label, address, and city or area.")
            else:
                address = {
                    "id": uuid4().hex[:10],
                    "label": label.strip(),
                    "line": line.strip(),
                    "city": city.strip(),
                    "is_default": make_default or not addresses,
                }
                if address["is_default"]:
                    for saved_address in addresses:
                        saved_address["is_default"] = False
                addresses.append(address)
                st.session_state["customer_addresses"] = addresses
                st.success("Demo address saved.")

    addresses = get_customer_addresses()
    if not addresses:
        st.markdown('<div class="empty-state">No saved addresses yet. Add a fictional demo address above.</div>', unsafe_allow_html=True)
        return

    address_ids = [address["id"] for address in addresses]
    if st.session_state.get("customer_edit_address_id") not in address_ids:
        st.session_state["customer_edit_address_id"] = address_ids[0]
    selected_id = st.selectbox(
        "Choose an address to edit",
        address_ids,
        format_func=lambda address_id: next(
            f"{address['label']} · {address['city']}"
            for address in addresses if address["id"] == address_id
        ),
        key="customer_edit_address_id",
    )
    address = next(item for item in addresses if item["id"] == selected_id)
    address_key = address["id"]
    with st.form(f"customer_edit_address_form_{address_key}"):
        edited_label = st.text_input("Address label", value=address["label"], key=f"edit_address_label_{address_key}")
        edited_line = st.text_area("Address", value=address["line"], key=f"edit_address_line_{address_key}")
        edited_city = st.text_input("City or area", value=address["city"], key=f"edit_address_city_{address_key}")
        edited_default = st.checkbox(
            "Set as my default address",
            value=address["is_default"],
            key=f"edit_address_default_{address_key}",
        )
        save_address = st.form_submit_button("Save address changes", use_container_width=True)
    if save_address:
        if not edited_label.strip() or not edited_line.strip() or not edited_city.strip():
            st.error("Enter an address label, address, and city or area.")
        else:
            address.update(
                {
                    "label": edited_label.strip(),
                    "line": edited_line.strip(),
                    "city": edited_city.strip(),
                    "is_default": edited_default,
                }
            )
            if edited_default:
                for saved_address in addresses:
                    if saved_address["id"] != address_key:
                        saved_address["is_default"] = False
            st.session_state["customer_addresses"] = addresses
            st.success("Address updated.")

    st.markdown(
        f'<div class="profile-address-card"><div class="profile-address-default">'
        f'{"Default address" if address["is_default"] else "Saved address"}</div>'
        f'<strong>{escape(address["label"])}</strong><br>{escape(address["line"])}<br>'
        f'<span>{escape(address["city"])}</span></div>',
        unsafe_allow_html=True,
    )
    if st.session_state.get("confirm_delete_address_id") == address_key:
        st.warning("Delete this demo address?")
        confirm_column, cancel_column = st.columns(2)
        with confirm_column:
            if st.button("Confirm delete address", key=f"confirm_address_delete_{address_key}", type="primary"):
                st.session_state["customer_addresses"] = [
                    item for item in addresses if item["id"] != address_key
                ]
                st.session_state["confirm_delete_address_id"] = None
                st.rerun()
        with cancel_column:
            if st.button("Keep address", key=f"cancel_address_delete_{address_key}"):
                st.session_state["confirm_delete_address_id"] = None
                st.rerun()
    elif st.button("Delete address", key=f"delete_address_{address_key}"):
        st.session_state["confirm_delete_address_id"] = address_key
        st.rerun()


def render_customer_favourites():
    section_title("Saved for later", "My favourites", "Keep favourite dishes and home chefs together in one place.")
    favourite_type = st.radio(
        "Show favourites",
        ["Food", "Home chefs"],
        horizontal=True,
        key="customer_favourite_type",
    )
    if favourite_type == "Food":
        favourite_names = st.session_state.get("favourites", [])
        foods = [
            food for food in get_food_catalog()
            if food["name"] in favourite_names
        ]
        render_food_grid(foods, "customer_favourites")
    else:
        seller_names = st.session_state.get("favourite_sellers", [])
        sellers = [
            seller for seller in get_seller_profiles()
            if seller["name"] in seller_names
        ]
        render_seller_grid(sellers)


def render_customer_preferences():
    preferences = get_customer_preferences()
    st.session_state.setdefault("customer_pref_vegetarian", preferences["vegetarian_only"])
    st.session_state.setdefault("customer_pref_categories", preferences["favorite_categories"])
    st.session_state.setdefault("customer_pref_budget", preferences["meal_budget"])
    st.session_state.setdefault("customer_pref_apply", preferences["apply_to_discovery"])
    section_title("Make it yours", "Food preferences", "Optionally use these preferences to filter the Home and Explore listings.")
    category_options = [name for _, name, _ in CATEGORIES]
    with st.form("customer_preferences_form"):
        vegetarian = st.checkbox("Prefer vegetarian meals", key="customer_pref_vegetarian")
        categories = st.multiselect(
            "Favourite food categories",
            category_options,
            key="customer_pref_categories",
        )
        budget = st.selectbox(
            "Preferred meal budget",
            [50, 100, 150, 200, 300],
            format_func=lambda amount: f"Up to ₹{amount}",
            key="customer_pref_budget",
        )
        apply_preferences = st.checkbox(
            "Use these preferences in Home and Explore",
            key="customer_pref_apply",
        )
        submitted = st.form_submit_button("Save preferences", use_container_width=True)
    if submitted:
        st.session_state["customer_preferences"] = {
            **preferences,
            "vegetarian_only": vegetarian,
            "favorite_categories": categories,
            "meal_budget": budget,
            "apply_to_discovery": apply_preferences,
        }
        st.success("Your demo food preferences are saved.")


def render_customer_settings():
    preferences = get_customer_preferences()
    notifications = preferences.setdefault("notifications", {})
    st.session_state.setdefault("customer_notify_order_updates", notifications.get("order_updates", True))
    st.session_state.setdefault("customer_notify_recommendations", notifications.get("food_recommendations", True))
    st.session_state.setdefault("customer_notify_offers", notifications.get("local_offers", False))
    section_title("Your Savora controls", "Settings", "Notification choices are saved only in this demo session.")
    with st.form("customer_notifications_form"):
        order_updates = st.checkbox("Order updates", key="customer_notify_order_updates")
        recommendations = st.checkbox("Food recommendations", key="customer_notify_recommendations")
        local_offers = st.checkbox("Local offers and updates", key="customer_notify_offers")
        notification_submitted = st.form_submit_button("Save notification preferences", use_container_width=True)
    if notification_submitted:
        preferences["notifications"] = {
            "order_updates": order_updates,
            "food_recommendations": recommendations,
            "local_offers": local_offers,
        }
        st.session_state["customer_preferences"] = preferences
        st.success("Notification preferences saved for this session.")

    st.button(
        "Edit profile",
        key="settings_edit_profile",
        on_click=lambda: st.session_state.update(customer_profile_section="My Profile"),
        use_container_width=True,
    )
    with st.expander("Help and support"):
        st.write("Need help with this prototype? Explore the sample pages or reset the session to clear demo changes.")
        st.caption("No live support channel is connected in this demo.")
    with st.expander("About Savora"):
        st.write("Savora is a sample marketplace for discovering homemade meals and neighbourhood home chefs.")
        st.caption("This prototype uses temporary session data only. It has no account system, database, or payment service.")


def render_customer_profile_page():
    if st.button("← Back to Home", key="customer_profile_back_home"):
        st.session_state["active_view"] = None
        st.rerun()
    profile = get_customer_profile()
    st.markdown(
        '<div class="profile-demo-note"><strong>Demo customer profile.</strong> '
        'Use fictional details only. Profile fields, uploaded images, addresses, favourites, and preferences '
        'stay in this Streamlit session and are not sent to a service.</div>',
        unsafe_allow_html=True,
    )
    sidebar_column, content_column = st.columns([1, 3.2], gap="medium")
    with sidebar_column:
        st.markdown(
            f'<div class="customer-profile-sidebar"><div class="section-kicker">SAVORA · DEMO</div>'
            f'<h3>{escape(profile["name"])}</h3><p>Your customer space</p></div>',
            unsafe_allow_html=True,
        )
        section = st.session_state.get("customer_profile_section", "My Profile")
        with st.container(key="customer-profile-sidebar"):
            for label in ("My Profile", "Addresses", "Favourites", "Preferences", "Settings"):
                if st.button(
                    label,
                    key=f"customer_profile_section_{label}",
                    type="primary" if label == section else "secondary",
                    use_container_width=True,
                ):
                    st.session_state["customer_profile_section"] = label
                    st.rerun()
    with content_column:
        with st.container(key="customer-profile-main"):
            if section == "Addresses":
                render_customer_addresses()
            elif section == "Favourites":
                render_customer_favourites()
            elif section == "Preferences":
                render_customer_preferences()
            elif section == "Settings":
                render_customer_settings()
            else:
                section_title("Your Savora space", "My Profile", "Manage demo contact details and profile picture.")
                render_customer_profile_form()
        render_customer_feedback()


def render_customer_favourites_page():
    if st.button("← Back to Profile", key="favourites_back_to_profile"):
        st.session_state["active_view"] = "profile"
        st.session_state["customer_profile_section"] = "Favourites"
        st.rerun()
    render_customer_favourites()


def set_quick_filter(filter_name):
    if filter_name == "Budget":
        st.session_state["budget_selection"] = None
    if st.session_state.get("quick_filter") == filter_name:
        st.session_state["quick_filter"] = None
    else:
        st.session_state["quick_filter"] = filter_name
        if filter_name == "Budget":
            st.session_state["selected_budget"] = 150
            st.session_state["category_choice"] = "All"


def set_category_filter(category):
    st.session_state["category_choice"] = category
    st.session_state["active_view"] = None


def set_budget_limit(limit):
    st.session_state["quick_filter"] = "Budget"
    st.session_state["selected_budget"] = limit
    st.session_state["category_choice"] = "All"


def set_budget_range(price_min, price_max=None):
    if st.session_state.get("quick_filter") == "Budget":
        st.session_state["quick_filter"] = None
    st.session_state["budget_selection"] = {
        "label": f"₹{price_min}–₹{price_max}" if price_max is not None else f"₹{price_min}+",
        "price_min": price_min,
        "price_max": price_max,
        "price_max_exclusive": False,
    }
    st.session_state["budget_error"] = None


def apply_custom_budget():
    amount = st.session_state.get("custom_budget_amount")
    if amount is None or amount <= 0:
        st.session_state["budget_error"] = "Enter a budget greater than ₹0."
        return
    if st.session_state.get("quick_filter") == "Budget":
        st.session_state["quick_filter"] = None
    st.session_state["budget_selection"] = {
        "label": f"Up to ₹{amount}",
        "price_min": None,
        "price_max": amount,
        "price_max_exclusive": False,
    }
    st.session_state["budget_error"] = None


def clear_budget_selection():
    st.session_state["budget_selection"] = None
    st.session_state["budget_error"] = None
    if st.session_state.get("quick_filter") == "Budget":
        st.session_state["quick_filter"] = None


def set_feature(feature):
    if feature in ("group", "budget", "chefs", "gems"):
        st.session_state["active_view"] = "special_features"
        st.session_state["active_feature"] = feature
        st.session_state["feature_notice"] = None
    elif feature == "street":
        st.session_state["active_view"] = None
        st.session_state["category_choice"] = "Street Food"
        st.session_state["quick_filter"] = None
    elif feature == "homemade":
        st.session_state["active_view"] = "special_features"
        st.session_state["active_feature"] = "chefs"
def navigate(view):
    st.session_state["active_view"] = view


def create_group_order(host_name):
    name = host_name.strip()
    if not name:
        st.session_state["group_feedback"] = ("error", "Enter a demo participant name to create a group.")
        return
    groups = st.session_state.setdefault("group_orders", {})
    code = uuid4().hex[:6].upper()
    while code in groups:
        code = uuid4().hex[:6].upper()
    groups[code] = {
        "code": code,
        "created_at": datetime.now().astimezone().strftime("%b %d, %Y · %I:%M %p"),
        "participants": [name],
        "items": [],
    }
    st.session_state["group_orders"] = groups
    st.session_state["active_group_code"] = code
    st.session_state["active_group_participant"] = name
    st.session_state["group_feedback"] = ("success", f"Group created. Share code {code} with your participants.")


def join_group_order(code, participant_name):
    normalized_code = code.strip().upper()
    name = participant_name.strip()
    groups = st.session_state.setdefault("group_orders", {})
    group = groups.get(normalized_code)
    if not group:
        st.session_state["group_feedback"] = ("error", "That group code was not found in this demo session.")
        return
    if not name:
        st.session_state["group_feedback"] = ("error", "Enter a demo participant name to join.")
        return
    existing = next(
        (member for member in group["participants"] if member.casefold() == name.casefold()),
        None,
    )
    if existing is None:
        group["participants"].append(name)
    st.session_state["group_orders"] = groups
    st.session_state["active_group_code"] = normalized_code
    st.session_state["active_group_participant"] = existing or name
    st.session_state["group_feedback"] = ("success", f"You joined group {normalized_code}.")


def add_group_food(code, participant, food_name, quantity):
    groups = st.session_state.get("group_orders", {})
    group = groups.get(code)
    food = next(
        (
            item for item in get_food_catalog()
            if item["name"] == food_name and food_is_available(item)
        ),
        None,
    )
    if not group or not food or participant not in group["participants"]:
        st.session_state["group_feedback"] = ("error", "Select an active group participant and an available dish.")
        return
    group["items"].append(
        {
            "food_name": food["name"],
            "seller": food["seller"],
            "price": food["price"],
            "quantity": int(quantity),
            "participant": participant,
        }
    )
    st.session_state["group_orders"] = groups
    st.session_state["group_feedback"] = ("success", f"Added {food['name']} to the shared group order.")


def render_group_order_feature():
    section_title(
        "A table for everyone",
        "Group ordering",
        "Create a shared demo order, invite others with a short code, and build one combined list.",
    )
    st.markdown(
        '<div class="seller-dashboard-note"><strong>Session-only group demo.</strong> '
        'Group codes and shared items are temporary and work only in this Streamlit session. '
        'This prototype does not place or pay for a group order.</div>',
        unsafe_allow_html=True,
    )
    create_column, join_column = st.columns(2)
    with create_column:
        section_title("Start together", "Create a group")
        with st.form("create_demo_group_form"):
            host_name = st.text_input("Your demo participant name", key="group_host_name")
            create_submitted = st.form_submit_button("Create group order", use_container_width=True)
        if create_submitted:
            create_group_order(host_name)
    with join_column:
        section_title("Already invited?", "Join a group")
        with st.form("join_demo_group_form"):
            join_code = st.text_input("Group code", max_chars=6, key="group_join_code")
            participant_name = st.text_input("Your demo participant name", key="group_join_name")
            join_submitted = st.form_submit_button("Join group", use_container_width=True)
        if join_submitted:
            join_group_order(join_code, participant_name)

    feedback = st.session_state.pop("group_feedback", None)
    if feedback:
        if feedback[0] == "error":
            st.error(feedback[1])
        else:
            st.success(feedback[1])

    code = st.session_state.get("active_group_code")
    group = st.session_state.get("group_orders", {}).get(code)
    if not group:
        st.markdown(
            '<div class="empty-state">Create a group or enter a code from a group created earlier in this session.</div>',
            unsafe_allow_html=True,
        )
        return

    st.markdown(
        f'<div class="group-code-card"><span>SHARE THIS DEMO CODE</span><br>'
        f'<strong>{escape(code)}</strong></div>',
        unsafe_allow_html=True,
    )
    st.markdown(f"**Participants:** {', '.join(escape(name) for name in group['participants'])}")
    participant = st.session_state.get("active_group_participant")
    available_foods = [food for food in get_food_catalog() if food_is_available(food)]
    if available_foods:
        with st.form("add_group_food_form"):
            member_options = group["participants"]
            selected_participant = st.selectbox(
                "Adding as",
                member_options,
                index=member_options.index(participant) if participant in member_options else 0,
            )
            selected_food = st.selectbox(
                "Choose a dish",
                [food["name"] for food in available_foods],
            )
            quantity = st.number_input("Quantity", min_value=1, max_value=20, value=1, step=1)
            add_submitted = st.form_submit_button("Add to shared order", use_container_width=True)
        if add_submitted:
            add_group_food(code, selected_participant, selected_food, quantity)
            st.rerun()

    section_title("Together on the table", "Combined order summary")
    items = group["items"]
    if not items:
        st.markdown('<div class="empty-state">No dishes added yet. Choose a meal above to start the shared list.</div>', unsafe_allow_html=True)
        return
    food_totals = {}
    member_totals = {}
    for item in items:
        key = (item["food_name"], item["seller"], item["price"])
        food_totals[key] = food_totals.get(key, 0) + item["quantity"]
        member_totals[item["participant"]] = member_totals.get(item["participant"], 0) + item["quantity"] * item["price"]
    with st.container(key="group-order-summary"):
        for (food_name, seller_name, price), quantity in food_totals.items():
            st.write(f"**{food_name}** · {seller_name} · {quantity} × ₹{price} = ₹{quantity * price}")
        st.markdown("---")
        for member_name, member_total in member_totals.items():
            st.caption(f"{member_name}'s items: ₹{member_total}")
        total = sum(item["price"] * item["quantity"] for item in items)
        st.markdown(f"### Combined food total: ₹{total}")


def render_smart_budget_feature():
    section_title(
        "A good meal, your way",
        "Smart budget meals",
        "Set a maximum meal price and sort the available neighbourhood dishes.",
    )
    budget_column, sort_column = st.columns(2)
    with budget_column:
        budget_label = st.selectbox(
            "Maximum price",
            ["Under ₹50", "Under ₹100", "Under ₹150", "Under ₹200", "Under ₹300"],
            index=2,
            key="smart_budget_limit",
        )
    with sort_column:
        sort_order = st.selectbox(
            "Sort meals",
            ["Price: low to high", "Price: high to low"],
            key="smart_budget_sort",
        )
    budget_limit = int(budget_label.split("₹")[1])
    foods = [
        food for food in get_food_catalog()
        if food_is_available(food) and food["price"] <= budget_limit
    ]
    foods.sort(key=lambda food: food["price"], reverse=sort_order == "Price: high to low")
    st.caption(f"{len(foods)} available {'meal' if len(foods) == 1 else 'meals'} at or below ₹{budget_limit}")
    render_food_grid(foods, "smart_budget")


def render_homemade_discovery_feature():
    section_title(
        "Meet your neighbourhood cooks",
        "Homemade food discovery",
        "Browse local home chefs, see what they are known for, and open their full sample menus.",
    )
    sellers = get_seller_profiles()
    foods = get_food_catalog()
    seller_columns = st.columns(3)
    for index, seller in enumerate(sellers):
        seller_foods = [
            food for food in foods
            if food["seller"] == seller["name"] and food_is_available(food)
        ]
        with seller_columns[index % 3]:
            seller_card(seller)
            st.markdown(
                f'<div class="gem-location">⌖ {escape(seller["location"])}</div>',
                unsafe_allow_html=True,
            )
            highlights = ", ".join(food["name"] for food in seller_foods[:2]) or "New dishes coming soon"
            st.caption(f"Known for: {highlights}")


def render_local_food_gems_feature():
    section_title(
        "Made close to home",
        "Local food gems",
        "Neighbourhood specialties from small demo kitchens, with their local area and menu details.",
    )
    foods = get_food_catalog()
    sellers = get_seller_profiles()
    featured_names = (
        "Crispy Kanda Bhaji",
        "Mumbai Masala Pav",
        "Kesar Ukadiche Modak",
        "Gharacha Mini Thali",
    )
    gems = [
        next((food for food in foods if food["name"] == name and food_is_available(food)), None)
        for name in featured_names
    ]
    gems = [food for food in gems if food]
    if not gems:
        st.markdown('<div class="empty-state">No demo local specialties are currently available.</div>', unsafe_allow_html=True)
        return
    columns = st.columns(3)
    for index, food in enumerate(gems):
        seller = next((item for item in sellers if item["name"] == food["seller"]), None)
        with columns[index % 3]:
            if seller:
                st.markdown(
                    f'<div class="gem-location">Small local kitchen · {escape(seller["location"])}</div>',
                    unsafe_allow_html=True,
                )
            st.caption(f"Neighbourhood specialty · {food['tag']}")
            food_card(food, "local_gem")


def render_special_feature_page():
    if st.button("← Back to Home", key="special_feature_back_home"):
        st.session_state["active_view"] = None
        st.rerun()
    feature = st.session_state.get("active_feature", "group")
    if feature == "group":
        render_group_order_feature()
    elif feature == "budget":
        render_smart_budget_feature()
    elif feature == "chefs":
        render_homemade_discovery_feature()
    elif feature == "gems":
        render_local_food_gems_feature()
    else:
        st.warning("Choose one of Savora's special features from the homepage.")


def open_listing(view):
    st.session_state["active_view"] = view
    if view in ("foods", "explore"):
        st.session_state["category_choice"] = "All"
        st.session_state["quick_filter"] = None


def show_footer_info(label):
    st.session_state["footer_info"] = label


def render_explore_page():
    if st.button("← Back to Home", key="explore_back_home"):
        st.session_state["active_view"] = None
        st.rerun()

    section_title(
        "From neighbourhood kitchens",
        "Explore Homemade Food",
        "Find something delicious, freshly made by local home chefs.",
    )
    if st.session_state.get("cart_notice"):
        st.success(st.session_state["cart_notice"])
    st.text_input(
        "Search dishes and sellers",
        placeholder="Search dish names or home chefs...",
        key="explore_search",
    )

    query = st.session_state.get("explore_search", "").strip().casefold()
    if query:
        foods = [
            food
            for food in get_food_catalog()
            if food_is_available(food)
            and food_matches_customer_preferences(food)
            and any(
                query in text.casefold()
                for text in (food["name"], food["seller"], food["category"], food["description"])
            )
        ]
        sort_by = st.session_state.get("explore_sort", "Popular")
        if sort_by == "Popular":
            foods.sort(key=lambda food: food["rating_value"], reverse=True)
        elif sort_by == "Price Low to High":
            foods.sort(key=lambda food: food["price"])
        else:
            foods.sort(key=lambda food: food["price"], reverse=True)

        st.caption(f"{len(foods)} matching food {'item' if len(foods) == 1 else 'items'}")
        render_food_grid(
            foods,
            "explore_search_results",
            empty_message="No food items found",
        )
        return

    filter_columns = st.columns([1.3, 1, 1.3, 1.3])
    with filter_columns[0]:
        category = st.selectbox(
            "Category",
            [
                "All categories",
                "Thalis",
                "Breakfast",
                "Lunch",
                "Dinner",
                "Snacks",
                "Sweets",
                "Street Food",
            ],
            key="explore_category",
        )
    with filter_columns[1]:
        vegetarian_only = st.checkbox("Pure Vegetarian", key="explore_vegetarian")
    with filter_columns[2]:
        budget = st.selectbox(
            "Budget",
            ["Any budget", "Under ₹50", "Under ₹100", "Under ₹150", "Under ₹200", "Under ₹300"],
            key="explore_budget",
        )
    with filter_columns[3]:
        sort_by = st.selectbox(
            "Sort by",
            ["Popular", "Price Low to High", "Price High to Low"],
            key="explore_sort",
        )

    foods = []
    for food in get_food_catalog():
        if not food_is_available(food) or not food_matches_customer_preferences(food):
            continue
        if category != "All categories":
            if category == "Thalis":
                if food["category"] != "Thalis" and "thali" not in food["name"].casefold():
                    continue
            elif food["category"] != category:
                continue
        if vegetarian_only and not food["vegetarian"]:
            continue
        if budget != "Any budget" and food["price"] >= int(budget.split("₹")[1]):
            continue
        foods.append(food)

    if sort_by == "Popular":
        foods.sort(key=lambda food: food["rating_value"], reverse=True)
    elif sort_by == "Price Low to High":
        foods.sort(key=lambda food: food["price"])
    else:
        foods.sort(key=lambda food: food["price"], reverse=True)

    st.caption(f"{len(foods)} homemade {'dish' if len(foods) == 1 else 'dishes'} to explore")
    render_food_grid(foods, "explore")

    seller_names = {food["seller"] for food in foods}
    matching_sellers = [seller for seller in get_seller_profiles() if seller["name"] in seller_names]
    section_title("Meet the makers", "Home chefs near you")
    render_seller_grid(matching_sellers)


def review_date_label(created_at):
    if not isinstance(created_at, datetime):
        return "Verified purchase"
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return f"Verified purchase · {created_at.astimezone().strftime('%b %d, %Y')}"


def render_food_reviews_section(food):
    section_title("Verified diners", "Customer reviews", "Only completed orders can be reviewed.")
    try:
        summary = get_cached_food_rating_summary(food["_id"])
    except (FoodReviewError, OrderStorageError) as error:
        logging.error("Could not load Savora food ratings: %s", error)
        summary = None
        st.error(str(error))
    try:
        reviews = get_food_reviews(get_firestore_client(), food["_id"])
    except (FoodReviewError, OrderStorageError) as error:
        logging.error("Could not load Savora customer reviews: %s", error)
        reviews = []
        st.error(str(error))

    if summary is not None:
        average_rating = summary["average_rating"]
        rating_text = f"{average_rating:.1f} / 5" if average_rating is not None else "No ratings yet"
        rating_column, count_column = st.columns(2)
        with rating_column:
            st.metric("Average rating", rating_text)
        with count_column:
            count = summary["review_count"]
            st.metric("Total reviews", count)

    if reviews:
        for review in reviews:
            with st.container(border=True):
                st.markdown(
                    f"**{'★' * review['rating']}{'☆' * (5 - review['rating'])}**"
                )
                st.text(review["text"])
                st.caption(review_date_label(review.get("created_at")))
    elif summary is not None and summary["review_count"] == 0:
        st.info("Be the first to share how this dish tasted.")

    if not FOOD_REVIEW_SUBMISSIONS_ENABLED:
        st.info(
            "Review submissions are temporarily disabled while Google Sign-In "
            "and Firestore review authorization are configured."
        )
        return

    customer_uid = get_verified_customer_uid()
    if not customer_uid:
        st.info("Sign in to review this dish after its order is completed.")
        render_customer_auth_panel("food_detail")
        return

    try:
        existing_review = get_customer_food_review(
            get_firestore_client(),
            customer_uid,
            food["_id"],
        )
        eligible_orders = get_eligible_food_orders(
            get_firestore_client(),
            customer_uid,
            food["_id"],
            food["sellerId"],
        )
    except (FoodReviewError, OrderStorageError) as error:
        logging.error("Could not prepare Savora food review form: %s", error)
        st.error(str(error))
        return

    if not eligible_orders:
        st.info("You can review this dish after your order from this kitchen is completed.")
        render_customer_auth_panel("food_detail")
        return

    order_ids = [order["order_id"] for order in eligible_orders]
    saved_order_id = existing_review.get("order_id") if existing_review else None
    default_order_index = order_ids.index(saved_order_id) if saved_order_id in order_ids else 0
    order_labels = {
        order["order_id"]: (
            f"{order['order_id']} · "
            f"{review_date_label(order.get('created_at')).replace('Verified purchase · ', '')}"
        )
        for order in eligible_orders
    }

    with st.container(border=True):
        st.markdown("#### Edit your review" if existing_review else "#### Share your experience")
        st.caption(
            "Your account name and contact details are never shown. Please do not include "
            "personal or contact information in your review."
        )
        with st.form(f"food_review_form_{food['_id']}"):
            selected_order_id = st.selectbox(
                "Completed order",
                order_ids,
                index=default_order_index,
                format_func=lambda order_id: order_labels[order_id],
            )
            rating = st.select_slider(
                "Your rating",
                options=[1, 2, 3, 4, 5],
                value=existing_review.get("rating", 5) if existing_review else 5,
                format_func=lambda stars: f"{'★' * stars}{'☆' * (5 - stars)}  {stars}/5",
            )
            review_text = st.text_area(
                "Your short review",
                value=existing_review.get("text", "") if existing_review else "",
                max_chars=500,
                height=110,
                placeholder="What did you enjoy about this dish?",
            )
            submitted = st.form_submit_button(
                "Update review" if existing_review else "Submit review",
                type="primary",
                use_container_width=True,
            )

        if submitted:
            try:
                submit_food_review(
                    get_firestore_client(),
                    customer_uid,
                    selected_order_id,
                    food["_id"],
                    food["name"],
                    food["sellerId"],
                    rating,
                    review_text,
                )
                get_cached_food_rating_summary.clear()
                st.success("Your review has been saved.")
                st.rerun()
            except (FoodReviewError, OrderStorageError) as error:
                logging.error("Could not save Savora food review: %s", error)
                st.error(str(error))

        render_customer_auth_panel("food_review_form")


def render_food_detail_page():
    food = next((item for item in get_food_catalog() if item["name"] == st.session_state.get("selected_food")), None)
    if not food:
        st.warning("That dish is no longer available.")
        return

    return_view = st.session_state.get("detail_return_view")
    if return_view == "seller_detail":
        back_label = "← Back to home chef"
    elif return_view == "explore":
        back_label = "← Back to Explore"
    else:
        back_label = "← Back to Home"
    if st.button(back_label, key="detail_back"):
        st.session_state["active_view"] = st.session_state.get("detail_return_view")
        st.rerun()

    seller = next((item for item in get_seller_profiles() if item["name"] == food["seller"]), None)
    section_title("Fresh from a local kitchen", food["name"], f"Made by {food['seller']}")
    image_column, detail_column = st.columns([1.2, 1])
    with image_column:
        show_image(food["image"], width="stretch")
        render_food_photo_credit(food)
    with detail_column:
        st.markdown(
            f"### {escape(food_rating_label(food['_id']))} &nbsp; · &nbsp; {escape(food['time'])}"
        )
        st.markdown(f"**₹{food['price']}** &nbsp; · &nbsp; {food['category']}")
        st.write(food["description"])
        st.caption(f"{food['tag']} · {'Vegetarian' if food['vegetarian'] else 'Made fresh today'}")
        if seller:
            st.markdown("#### Your home chef")
            st.markdown(f"**{seller['name']}** · ★ {seller['rating']}")
            st.write(seller.get("description", seller["specialty"]))
            st.caption(f"{seller['specialty']} · {seller['meals']}")
            if st.button("View home chef details", key="food_detail_seller", use_container_width=True):
                st.session_state["seller_return_view"] = "food_detail"
                st.session_state["active_view"] = "seller_detail"
                st.session_state["selected_seller"] = seller["name"]
                st.rerun()
    render_food_reviews_section(food)


def render_seller_detail_page():
    seller = next((item for item in get_seller_profiles() if item["name"] == st.session_state.get("selected_seller")), None)
    if not seller:
        st.warning("That home chef is no longer available.")
        return

    return_view = st.session_state.get("seller_return_view")
    if return_view == "explore":
        back_label = "← Back to Explore"
    elif return_view == "food_detail":
        back_label = "← Back to dish"
    else:
        back_label = "← Back to Home"
    if st.button(back_label, key="seller_detail_back"):
        st.session_state["active_view"] = st.session_state.get("seller_return_view")
        st.rerun()

    section_title("A local home kitchen", seller["name"], seller["specialty"])
    image_column, details_column = st.columns([1, 1])
    with image_column:
        show_image(seller["image"], width="stretch")
    with details_column:
        seller_foods = [food for food in get_food_catalog() if food["seller"] == seller["name"]]
        with st.container(key="seller-profile-panel"):
            st.markdown(f"### {seller['name']}")
            st.markdown(f"**★ {seller['rating']}** &nbsp; · &nbsp; {seller['reviews']}")
            st.markdown(
                f'<div class="seller-profile-location">⌖ &nbsp;{escape(seller["location"])}</div>',
                unsafe_allow_html=True,
            )
            st.markdown(f"**Speciality:** {seller['specialty']}")
            st.write(seller.get("description", seller["specialty"]))
            st.caption(f"{len(seller_foods)} dishes · Sample profile and reviews")
            saved_seller = seller["name"] in st.session_state.get("favourite_sellers", [])
            st.button(
                "♥ Remove from favourites" if saved_seller else "♡ Save home chef",
                key=f"seller_profile_favourite_{seller['_id']}",
                on_click=toggle_seller_favourite,
                args=(seller["name"],),
                use_container_width=True,
            )

    section_title("A note from the neighbourhood", "What diners are saying")
    review_columns = st.columns(2)
    for index, review in enumerate(seller["review_snippets"]):
        with review_columns[index % 2]:
            st.markdown(f'<div class="seller-review">“{escape(review)}”</div>', unsafe_allow_html=True)

    section_title("Fresh from this kitchen", "Available food")
    if (
        st.session_state.get("cart_notice_seller") == seller["name"]
        and st.session_state.get("cart_notice")
    ):
        st.success(st.session_state["cart_notice"])
    if seller_foods:
        food_columns = st.columns(3)
        for index, food in enumerate(seller_foods):
            with food_columns[index % 3]:
                seller_menu_card(food)
    else:
        st.markdown(
            '<div class="empty-state">This home chef has no sample dishes listed yet.</div>',
            unsafe_allow_html=True,
        )


def get_seller_orders(seller_name):
    return [
        order
        for order in st.session_state.get("orders", [])
        if any(item.get("seller") == seller_name for item in order.get("items", []))
    ]


def save_seller_order_status(order_id, seller_id, selected_status=None, status_key=None):
    seller = next(
        (item for item in get_seller_profiles() if item["_id"] == seller_id),
        None,
    )
    if not seller:
        return
    status = selected_status or st.session_state.get(status_key, "Pending")
    if status_key and selected_status:
        st.session_state[status_key] = status
    try:
        updated_order = update_seller_order_status_in_firestore(
            order_id,
            seller["name"],
            status,
        )
    except OrderStorageError as error:
        logging.error("Could not update Savora seller order: %s", error)
        st.session_state["seller_order_status_message"] = ("error", str(error))
        return
    upsert_session_order(updated_order)
    if status_key:
        st.session_state[status_key] = status
    st.session_state["seller_order_status_message"] = (
        "success",
        "Order status updated and shared with the customer.",
    )


def toggle_food_availability(food_id):
    for food in get_food_catalog():
        if food["_id"] == food_id:
            food["is_available"] = not food_is_available(food)
            food["availability"] = "Available today" if food["is_available"] else "Currently unavailable"
            break


def delete_seller_food(food_id):
    catalog = get_food_catalog()
    food = next((item for item in catalog if item["_id"] == food_id), None)
    if not food:
        return
    food_name = food["name"]
    st.session_state["food_catalog"] = [
        item for item in catalog if item["_id"] != food_id
    ]
    cart = st.session_state.get("cart", {})
    cart.pop(food_name, None)
    st.session_state["cart"] = cart
    favourites = st.session_state.get("favourites", [])
    st.session_state["favourites"] = [name for name in favourites if name != food_name]
    st.session_state["confirm_delete_food_id"] = None


def render_seller_dashboard_overview(seller):
    foods = [food for food in get_food_catalog() if food["seller"] == seller["name"]]
    orders = get_seller_orders(seller["name"])
    pending_count = sum(
        get_seller_order_status(order, seller["name"]) == "Pending"
        for order in orders
    )
    stats = [
        ("Total food items", len(foods)),
        ("Available items", sum(food_is_available(food) for food in foods)),
        ("Total orders", len(orders)),
        ("Pending orders", pending_count),
    ]
    with st.container(key="seller-dashboard-stats"):
        stat_columns = st.columns(4)
        for column, (label, value) in zip(stat_columns, stats):
            with column:
                st.markdown(
                    f'<div class="seller-dashboard-stat"><span>{escape(label)}</span>'
                    f'<strong>{value}</strong></div>',
                    unsafe_allow_html=True,
                )

    section_title("Latest activity", "Recent orders", "Your recent demo orders")
    if not orders:
        st.markdown(
            '<div class="empty-state">No incoming demo orders yet. Place a sample order from the customer pages to see it here.</div>',
            unsafe_allow_html=True,
        )
        return
    for order in orders[:5]:
        seller_items = [item for item in order["items"] if item.get("seller") == seller["name"]]
        item_summary = ", ".join(
            f"{item['name']} × {item['quantity']}" for item in seller_items
        )
        with st.container(border=True):
            st.markdown(f"**{escape(order['id'])}** · {escape(get_seller_order_status(order, seller['name']))}")
            st.caption(f"{escape(order.get('date', 'Demo order'))} · {escape(item_summary)}")
            st.caption(f"Seller item total: ₹{sum(item['price'] * item['quantity'] for item in seller_items)}")
    if st.button("Manage all orders", key="dashboard_recent_orders"):
        st.session_state["seller_dashboard_tab"] = "Orders"
        st.rerun()


def render_seller_menu(seller):
    catalog = get_food_catalog()
    seller_foods = [food for food in catalog if food["seller"] == seller["name"]]
    section_title("Your kitchen", "Food menu", "Add dishes, update availability, edit details, or remove a listing.")

    with st.expander("＋ Add a new food item", expanded=False):
        with st.form("seller_add_food_form", clear_on_submit=True):
            new_name = st.text_input("Food name", max_chars=70)
            new_description = st.text_area("Description", max_chars=400)
            field_columns = st.columns(2)
            with field_columns[0]:
                new_category = st.selectbox("Category", [name for _, name, _ in CATEGORIES])
            with field_columns[1]:
                new_price = st.number_input("Price (₹)", min_value=1, max_value=10000, value=99, step=1)
            new_vegetarian = st.checkbox("Pure vegetarian", value=True)
            new_image_upload = st.file_uploader(
                "Food image (optional, up to 5 MB)",
                type=["png", "jpg", "jpeg", "webp"],
                key="seller_new_food_image",
            )
            add_submitted = st.form_submit_button("Add food item", use_container_width=True)
        if add_submitted:
            if not new_name.strip():
                st.error("Enter a food name.")
            elif any(food["name"].casefold() == new_name.strip().casefold() for food in catalog):
                st.error("A food item with this name already exists. Choose a unique name.")
            elif new_image_upload and new_image_upload.size > 5 * 1024 * 1024:
                st.error("Choose an image smaller than 5 MB.")
            else:
                uploaded_image = (
                    {"data": new_image_upload.getvalue(), "mime_type": new_image_upload.type}
                    if new_image_upload
                    else None
                )
                catalog.append(
                    {
                        "_id": f"seller-food-{uuid4().hex[:10]}",
                        "name": new_name.strip(),
                        "seller": seller["name"],
                        "sellerId": seller["sellerId"],
                        "category": new_category,
                        "price": int(new_price),
                        "rating": "New",
                        "time": "20–30 min",
                        "image": uploaded_image or FOODS[0]["image"],
                        "tag": "New from this kitchen",
                        "description": new_description.strip() or "Freshly prepared by a local home chef.",
                        "vegetarian": new_vegetarian,
                        "rating_value": 4.8,
                        "availability": "Available today",
                        "is_available": True,
                    }
                )
                st.session_state["food_catalog"] = catalog
                st.success("Food item added to your demo menu.")
                st.rerun()

    if not seller_foods:
        st.markdown('<div class="empty-state">No food items are listed for this demo seller yet.</div>', unsafe_allow_html=True)
        return

    selected_food_id = st.selectbox(
        "Choose a dish to edit",
        [food["_id"] for food in seller_foods],
        format_func=lambda food_id: next(food["name"] for food in seller_foods if food["_id"] == food_id),
        key="seller_edit_food_id",
    )
    food = next(item for item in seller_foods if item["_id"] == selected_food_id)
    image_column, summary_column = st.columns([1, 2.4])
    with image_column:
        show_image(food["image"], width="stretch")
        render_food_photo_credit(food)
    with summary_column:
        st.markdown(f"### {escape(food['name'])}")
        st.caption(f"{escape(food['category'])} · ₹{food['price']} · "
                   f"{'Available to customers' if food_is_available(food) else 'Unavailable to customers'}")
        st.button(
            "Mark unavailable" if food_is_available(food) else "Mark available",
            key=f"toggle_food_{food['_id']}",
            on_click=toggle_food_availability,
            args=(food["_id"],),
        )

    item_key = f"{food['_id']}_{food['name']}"
    with st.form(f"seller_edit_food_form_{food['_id']}"):
        edited_name = st.text_input("Food name", value=food["name"], key=f"edit_food_name_{item_key}")
        edited_description = st.text_area(
            "Description",
            value=food["description"],
            max_chars=400,
            key=f"edit_food_description_{item_key}",
        )
        edit_columns = st.columns(2)
        categories = [name for _, name, _ in CATEGORIES]
        with edit_columns[0]:
            edited_category = st.selectbox(
                "Category",
                categories,
                index=categories.index(food["category"]) if food["category"] in categories else 0,
                key=f"edit_food_category_{item_key}",
            )
        with edit_columns[1]:
            edited_price = st.number_input(
                "Price (₹)",
                min_value=1,
                max_value=10000,
                value=int(food["price"]),
                step=1,
                key=f"edit_food_price_{item_key}",
            )
        edited_vegetarian = st.checkbox(
            "Pure vegetarian",
            value=food["vegetarian"],
            key=f"edit_food_vegetarian_{item_key}",
        )
        replacement_image = st.file_uploader(
            "Replace food image (optional, up to 5 MB)",
            type=["png", "jpg", "jpeg", "webp"],
            key=f"edit_food_image_{item_key}",
        )
        save_submitted = st.form_submit_button("Save food changes", use_container_width=True)
    if save_submitted:
        clean_name = edited_name.strip()
        duplicate = any(
            item["_id"] != food["_id"] and item["name"].casefold() == clean_name.casefold()
            for item in catalog
        )
        if not clean_name:
            st.error("Food name cannot be empty.")
        elif duplicate:
            st.error("A food item with this name already exists.")
        elif replacement_image and replacement_image.size > 5 * 1024 * 1024:
            st.error("Choose an image smaller than 5 MB.")
        else:
            old_name = food["name"]
            food.update(
                {
                    "name": clean_name,
                    "description": edited_description.strip(),
                    "category": edited_category,
                    "price": int(edited_price),
                    "vegetarian": edited_vegetarian,
                }
            )
            if replacement_image:
                food["image"] = {
                    "data": replacement_image.getvalue(),
                    "mime_type": replacement_image.type,
                }
                food.pop("photo_credit", None)
            if old_name != clean_name:
                cart = st.session_state.get("cart", {})
                if old_name in cart:
                    cart[clean_name] = cart.pop(old_name)
                    st.session_state["cart"] = cart
                st.session_state["favourites"] = [
                    clean_name if name == old_name else name
                    for name in st.session_state.get("favourites", [])
                ]
            st.session_state["food_catalog"] = catalog
            st.success("Food item updated.")
            st.rerun()

    if st.session_state.get("confirm_delete_food_id") == food["_id"]:
        st.warning(f"Remove {food['name']} from this session's menu? Existing order snapshots will remain.")
        confirm_column, cancel_column = st.columns(2)
        with confirm_column:
            if st.button("Confirm delete", key=f"confirm_delete_{food['_id']}", type="primary"):
                delete_seller_food(food["_id"])
                st.rerun()
        with cancel_column:
            if st.button("Keep food item", key=f"cancel_delete_{food['_id']}"):
                st.session_state["confirm_delete_food_id"] = None
                st.rerun()
    elif st.button("Delete food item", key=f"delete_food_{food['_id']}"):
        st.session_state["confirm_delete_food_id"] = food["_id"]
        st.rerun()


@st.fragment(run_every="2s")
def render_seller_orders(seller):
    section_title("Order desk", "Incoming orders", "Status updates sync with the customer order. Customer contact and address details are private.")
    listener = start_seller_orders_listener(seller["name"])
    listener_key = f"seller:{seller['name']}"
    stop_live_order_listeners({listener_key})
    consume_order_listener_events(listener_key, seller["name"])
    listener = st.session_state.get("live_order_listeners", {}).get(listener_key)
    if listener and listener.get("error"):
        st.warning(listener_status_message(listener))
    else:
        st.caption(listener_status_message(listener))

    status_message = st.session_state.pop("seller_order_status_message", None)
    if status_message:
        if status_message[0] == "error":
            st.error(status_message[1])
        else:
            st.success(status_message[1])

    orders = get_seller_orders(seller["name"])
    if not orders:
        if listener and listener.get("error"):
            st.markdown(
                '<div class="empty-state">Orders could not be loaded. Check the connection and try again.</div>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                '<div class="empty-state">No orders are available for this kitchen yet.</div>',
                unsafe_allow_html=True,
            )
        return

    for order in orders:
        seller_items = [item for item in order["items"] if item.get("seller") == seller["name"]]
        seller_subtotal = sum(item["price"] * item["quantity"] for item in seller_items)
        status = get_seller_order_status(order, seller["name"])
        with st.expander(f"{order['id']} · {status} · ₹{seller_subtotal}", expanded=False):
            st.caption(f"DEMO ORDER · {order.get('date', 'Session test order')} · {order.get('fulfillment', 'Delivery')}")
            st.caption("Customer contact and address details are private and are not shown in this seller workspace.")
            st.markdown("**Items from your kitchen**")
            for item in seller_items:
                st.write(
                    f"{item['name']} · {item['quantity']} × ₹{item['price']} "
                    f"= ₹{item['quantity'] * item['price']}"
                )
            st.markdown(f"**Your item subtotal: ₹{seller_subtotal}**")
            status_key = f"seller_order_status_{order['id']}_{seller['_id']}"
            if status == "Pending":
                accept_column, reject_column = st.columns(2)
                with accept_column:
                    st.button(
                        "Accept order",
                        key=f"accept_order_{order['id']}_{seller['_id']}",
                        on_click=save_seller_order_status,
                        args=(order["id"], seller["_id"], "Accepted", status_key),
                        use_container_width=True,
                    )
                with reject_column:
                    st.button(
                        "Reject order",
                        key=f"reject_order_{order['id']}_{seller['_id']}",
                        on_click=save_seller_order_status,
                        args=(order["id"], seller["_id"], "Rejected", status_key),
                        use_container_width=True,
                    )
            status_options = [
                status,
                *SELLER_STATUS_TRANSITIONS.get(status, ()),
            ]
            if st.session_state.get(status_key) not in status_options:
                st.session_state[status_key] = status
            st.selectbox(
                "Update order status",
                status_options,
                index=status_options.index(st.session_state[status_key]),
                key=status_key,
                disabled=not SELLER_STATUS_TRANSITIONS.get(status, ()),
            )
            st.button(
                "Save status",
                key=f"save_order_status_{order['id']}_{seller['_id']}",
                on_click=save_seller_order_status,
                args=(order["id"], seller["_id"], None, status_key),
                disabled=not SELLER_STATUS_TRANSITIONS.get(status, ()),
            )


def update_seller_profile(seller_id, old_name, new_name, description, location, specialty, contact, image_upload):
    clean_name = new_name.strip()
    if not clean_name:
        st.session_state["seller_profile_message"] = ("error", "Seller name cannot be empty.")
        return
    profiles = get_seller_profiles()
    if any(item["_id"] != seller_id and item["name"].casefold() == clean_name.casefold() for item in profiles):
        st.session_state["seller_profile_message"] = ("error", "That seller name is already in use.")
        return
    if image_upload and image_upload.size > 5 * 1024 * 1024:
        st.session_state["seller_profile_message"] = ("error", "Choose a profile image smaller than 5 MB.")
        return
    seller = next(item for item in profiles if item["_id"] == seller_id)
    seller.update(
        {
            "name": clean_name,
            "description": description.strip(),
            "location": location.strip(),
            "specialty": specialty.strip(),
            "contact": contact.strip(),
        }
    )
    if image_upload:
        seller["image"] = {
            "data": image_upload.getvalue(),
            "mime_type": image_upload.type,
        }
    if old_name != clean_name:
        for food in get_food_catalog():
            if food["seller"] == old_name:
                food["seller"] = clean_name
        favourite_sellers = st.session_state.get("favourite_sellers", [])
        if old_name in favourite_sellers:
            st.session_state["favourite_sellers"] = [
                clean_name if name == old_name else name
                for name in favourite_sellers
            ]
        for order in st.session_state.get("orders", []):
            for item in order.get("items", []):
                if item.get("seller") == old_name:
                    item["seller"] = clean_name
            statuses = order.get("seller_statuses", {})
            if old_name in statuses:
                statuses[clean_name] = statuses.pop(old_name)
        if st.session_state.get("cart_notice_seller") == old_name:
            st.session_state["cart_notice_seller"] = clean_name
    st.session_state["seller_profile_message"] = ("success", "Seller profile updated for this session.")


def render_seller_profile_editor(seller):
    section_title("Your public kitchen", "Seller profile", "Profile details are demo data stored only for this session.")
    image_column, form_column = st.columns([1, 2])
    with image_column:
        show_image(seller["image"], width="stretch")
        st.caption("Demo profile image")
    profile_key = f"{seller['_id']}_{seller['name']}"
    with form_column:
        with st.form(f"seller_profile_form_{seller['_id']}"):
            profile_name = st.text_input("Seller name", value=seller["name"], key=f"seller_name_{profile_key}")
            profile_description = st.text_area(
                "Introduction",
                value=seller.get("description", ""),
                max_chars=500,
                key=f"seller_description_{profile_key}",
            )
            profile_location = st.text_input(
                "Location",
                value=seller.get("location", ""),
                key=f"seller_location_{profile_key}",
            )
            profile_specialty = st.text_input(
                "Food speciality",
                value=seller.get("specialty", ""),
                key=f"seller_specialty_{profile_key}",
            )
            profile_contact = st.text_input(
                "Demo contact information",
                value=seller.get("contact", "Demo contact only"),
                help="Use fictional details only. This is not a real contact channel.",
                key=f"seller_contact_{profile_key}",
            )
            profile_image = st.file_uploader(
                "Replace profile image (optional, up to 5 MB)",
                type=["png", "jpg", "jpeg", "webp"],
                key=f"seller_profile_image_{profile_key}",
            )
            profile_submitted = st.form_submit_button("Save seller profile", use_container_width=True)
        if profile_submitted:
            update_seller_profile(
                seller["_id"],
                seller["name"],
                profile_name,
                profile_description,
                profile_location,
                profile_specialty,
                profile_contact,
                profile_image,
            )
            st.rerun()
    message = st.session_state.pop("seller_profile_message", None)
    if message:
        if message[0] == "error":
            st.error(message[1])
        else:
            st.success(message[1])


def render_seller_dashboard():
    if st.button("← Back to Savora", key="seller_dashboard_back"):
        st.session_state["active_view"] = None
        st.rerun()
    st.markdown(
        '<div class="seller-dashboard-note"><strong>Demo seller dashboard.</strong> '
        'Menu changes, uploaded images, sample orders, and seller details are temporary session data. '
        'Use fictional customer and contact information only.</div>',
        unsafe_allow_html=True,
    )
    profiles = get_seller_profiles()
    seller_ids = [seller["_id"] for seller in profiles]
    seller_id = st.selectbox(
        "Demo seller",
        seller_ids,
        format_func=lambda selected_id: next(item["name"] for item in profiles if item["_id"] == selected_id),
        key="seller_dashboard_seller_id",
    )
    seller = next(item for item in profiles if item["_id"] == seller_id)

    sidebar_column, content_column = st.columns([1, 3.2], gap="medium")
    with sidebar_column:
        st.markdown(
            f'<div class="seller-dashboard-sidebar"><div class="section-kicker">SAVORA · DEMO</div>'
            f'<h3>{escape(seller["name"])}</h3><p>Home chef workspace</p></div>',
            unsafe_allow_html=True,
        )
        tab = st.session_state.get("seller_dashboard_tab", "Overview")
        with st.container(key="seller-dashboard-sidebar"):
            for label in ("Overview", "Food menu", "Orders", "Seller profile"):
                if st.button(
                    label,
                    key=f"seller_dashboard_tab_{label}",
                    type="primary" if label == tab else "secondary",
                    use_container_width=True,
                ):
                    st.session_state["seller_dashboard_tab"] = label
                    st.rerun()
    with content_column:
        with st.container(key="seller-dashboard-main"):
            if tab == "Food menu":
                render_seller_menu(seller)
            elif tab == "Orders":
                render_seller_orders(seller)
            elif tab == "Seller profile":
                render_seller_profile_editor(seller)
            else:
                section_title("Seller workspace", "Dashboard overview", "A live view of this session's demo menu and orders.")
                render_seller_dashboard_overview(seller)


st.session_state.setdefault("cart", {})
st.session_state.setdefault("orders", [])
st.session_state.setdefault("order_save_in_progress", False)
if not isinstance(st.session_state.get("checkout_errors"), dict):
    st.session_state["checkout_errors"] = {}

location = st.session_state.get("location", "Ahilyanagar, Maharashtra")
logo_data = base64.b64encode(
    Path(__file__).with_name("savora_logo.png").read_bytes()
).decode("ascii")
st.markdown(
    f'<header class="site-header"><div class="brand">'
    f'<img class="brand-logo" src="data:image/png;base64,{logo_data}" alt="Savora — Your Cravings, Our Delivery">'
    f'</div>'
    f'<div class="header-note">DELIVERING TO<strong>⌖ {location}</strong></div></header>',
    unsafe_allow_html=True,
)

with st.container(key="header-actions"):
    location_column, profile_column = st.columns([5, 1])
    with location_column:
        st.selectbox(
            "Choose delivery location",
            ["Ahilyanagar, Maharashtra", "Pune, Maharashtra", "Nashik, Maharashtra"],
            label_visibility="collapsed",
            key="location",
        )
    with profile_column:
        if st.button("♙", key="profile_shortcut", help="Open your profile", use_container_width=True):
            st.session_state["active_view"] = "profile"
            st.rerun()

cart_quantity = sum(st.session_state.get("cart", {}).values())
active_view = st.session_state.get("active_view")
seller_tab = st.session_state.get("seller_dashboard_tab", "Overview")
if active_view != "orders":
    st.session_state.pop("reorder_result", None)
if active_view != "orders" and not (
    active_view == "seller_dashboard" and seller_tab == "Orders"
):
    stop_live_order_listeners()
with st.container(key="bottom-nav"):
    nav_columns = st.columns(5)
    nav_items = [
        ("⌂  Home", None, "nav_home"),
        ("⌕  Explore", "explore", "nav_explore"),
        ("▣  Orders", "orders", "nav_orders"),
        ("♡  Favourites", "favourites", "nav_favourites"),
        (f"🛒  Cart {cart_quantity}", "cart", "nav_cart"),
    ]
    for column, (label, destination, button_key) in zip(nav_columns, nav_items):
        is_current = active_view == destination or (destination is None and active_view is None)
        with column:
            st.button(
                label,
                key=button_key,
                type="primary" if is_current else "secondary",
                use_container_width=True,
                on_click=navigate,
                args=(destination,),
            )

if active_view == "seller_dashboard":
    render_seller_dashboard()
    st.stop()
elif active_view == "profile":
    render_customer_profile_page()
    st.stop()
elif active_view == "favourites":
    render_customer_favourites_page()
    st.stop()
elif active_view == "special_features":
    render_special_feature_page()
    st.stop()
elif active_view == "cart":
    render_cart_page()
    st.stop()
elif active_view == "orders":
    render_my_orders_page()
    st.stop()
elif active_view == "order_confirmation":
    render_order_confirmation_page()
    st.stop()
elif active_view == "explore":
    render_explore_page()
    st.stop()
elif active_view == "food_detail":
    render_food_detail_page()
    st.stop()
elif active_view == "seller_detail":
    render_seller_detail_page()
    st.stop()

st.markdown(
    """
    <section class="hero">
      <div class="hero-content">
        <span class="eyebrow">✦ &nbsp;Local Flavours. Delivered Faster.</span>
        <h1>Your Cravings,<br>Our Delivery.</h1>
        <div class="hero-tagline">Your Food, Your Mood, Your Savora.</div>
        <p class="hero-copy">Discover fresh Indian favourites from the home kitchens around you.</p>
      </div>
    </section>
    """,
    unsafe_allow_html=True,
)

with st.container(key="home-search"):
    st.text_input(
        "Search dishes and home chefs",
        placeholder="Search dishes, local kitchens or cravings...",
        label_visibility="collapsed",
        key="food_search",
    )

query = st.session_state.get("food_search", "").strip()
if query:
    foods = matching_foods(
        st.session_state.get("category_choice", "All"),
        st.session_state.get("quick_filter"),
        st.session_state.get("selected_budget", 150),
    )
    st.caption(f"{len(foods)} matching food {'item' if len(foods) == 1 else 'items'}")
    render_food_grid(
        foods,
        "home_search_results",
        empty_message="No food items found",
    )
    st.stop()

section_title("Make it your mood", "Find your kind of good")
quick_filters = ["Pure Veg", "Budget", "Popular", "Homemade", "Categories"]
active_filter = st.session_state.get("quick_filter")
with st.container(key="quick-filter-grid"):
    quick_columns = st.columns(len(quick_filters))
    for column, filter_name in zip(quick_columns, quick_filters):
        with column:
            if filter_name == "Categories":
                st.button(
                    "☷  Categories",
                    key="quick_Categories",
                    type="primary" if st.session_state.get("show_category_picker") else "secondary",
                    use_container_width=True,
                    on_click=lambda: st.session_state.update(
                        show_category_picker=not st.session_state.get("show_category_picker", False)
                    ),
                )
            else:
                button_labels = {
                    "Pure Veg": "●  Pure Veg",
                    "Budget": "₹  Budget",
                    "Popular": "★  Popular",
                    "Homemade": "⌂  Homemade",
                }
                st.button(
                    button_labels[filter_name],
                    key=f"quick_{filter_name}",
                    type="primary" if active_filter == filter_name else "secondary",
                    use_container_width=True,
                    on_click=set_quick_filter,
                    args=(filter_name,),
                )

if st.session_state.get("show_category_picker"):
    st.selectbox(
        "Choose a food category",
        ["All"] + [name for _, name, _ in CATEGORIES],
        key="category_choice",
    )

selected_category = st.session_state.get("category_choice", "All")
selected_quick_filter = st.session_state.get("quick_filter")
selected_budget = st.session_state.get("selected_budget", 150)

if active_view in ("orders", "become_seller"):
    if st.button("← Back to explore", key="back_to_explore"):
        st.session_state["active_view"] = None
        st.rerun()

if active_view in ("foods", "sellers"):
    if st.button("← Back to homepage", key="back_to_home"):
        st.session_state["active_view"] = None
        st.rerun()

if active_view == "foods":
    section_title("Made fresh nearby", "All homemade meals", "Search or use a filter to narrow the list.")
    render_food_grid(
        matching_foods(selected_category, selected_quick_filter, selected_budget),
        "all_foods",
    )
elif active_view == "sellers":
    query = st.session_state.get("food_search", "").strip().casefold()
    sellers = [
        seller
        for seller in get_seller_profiles()
        if not query
        or query in seller["name"].casefold()
        or query in seller["specialty"].casefold()
        or query in seller.get("description", "").casefold()
    ]
    section_title("The people behind the plates", "Meet all our home chefs")
    render_seller_grid(sellers)
elif active_view == "become_seller":
    section_title("Cook close to home", "Become a Savora home chef")
    st.info("Seller sign-up is a demo preview. No account or seller data is collected yet.")
elif active_view is None:
    section_title("A little inspiration", "Explore by category")
    foods_by_name = {food["name"]: food for food in get_food_catalog()}
    sample_foods_by_name = {food["name"]: food for food in FOODS}
    home_categories = [
        ("🍛", "Thali", "Sunday Chicken Thali", "category", "Thalis"),
        ("⌂", "Homemade", "Paneer Tikka Bowl", "quick", "Homemade"),
        ("🥟", "Snacks", "Crispy Kanda Bhaji", "category", "Snacks"),
        ("🍔", "Fast Food", "Mumbai Masala Pav", "category", "Street Food"),
        ("🍮", "Sweets", "Kesar Ukadiche Modak", "category", "Sweets"),
    ]
    with st.container(key="category-grid"):
        category_columns = st.columns(len(home_categories))
        for index, (icon, name, example_dish, filter_type, filter_value) in enumerate(home_categories):
            example_food = foods_by_name.get(example_dish) or sample_foods_by_name[example_dish]
            image = example_food["image"]
            with category_columns[index % len(category_columns)]:
                st.markdown(
                    f'<div class="category-card"><img src="{escape(get_image_source(image), quote=True)}" alt="{escape(name, quote=True)}">'
                    f'<span class="category-name">{icon} &nbsp;{name}</span></div>',
                    unsafe_allow_html=True,
                )
                st.button(
                    "Explore",
                    key=f"category_{name}",
                    use_container_width=True,
                    on_click=set_quick_filter if filter_type == "quick" else set_category_filter,
                    args=(filter_value,),
                )

    if st.session_state.get("feature_notice"):
        st.info(st.session_state["feature_notice"])

    section_title("Your mood, your menu", "What sounds good right now?")
    moods = [
        ("☕", "A cosy classic", "Comforting, much-loved dishes for a slower moment.", "Popular", None),
        ("🌿", "Fresh & feel-good", "Bright vegetarian favourites made in local kitchens.", "Pure Veg", None),
        ("🍮", "A little sweetness", "Small-batch treats for your something-sweet mood.", None, "Sweets"),
    ]
    with st.container(key="mood-grid"):
        mood_columns = st.columns(3)
        for column, (icon, title, copy, quick_filter, category) in zip(mood_columns, moods):
            is_selected = (
                selected_quick_filter == quick_filter if quick_filter else selected_category == category
            )
            mood_class = "mood-card is-active" if is_selected else "mood-card"
            with column:
                st.markdown(
                    f'<div class="{mood_class}"><div><strong><span class="mood-icon">{icon}</span>'
                    f'{escape(title)}</strong><span class="mood-copy">{escape(copy)}</span></div></div>',
                    unsafe_allow_html=True,
                )
                if category:
                    st.button(
                        "Find my sweet treat →",
                        key="mood_sweets",
                        type="primary" if selected_category == category else "secondary",
                        use_container_width=True,
                        on_click=set_category_filter,
                        args=(category,),
                    )
                else:
                    st.button(
                        "Show me →",
                        key=f"mood_{quick_filter}",
                        type="primary" if selected_quick_filter == quick_filter else "secondary",
                        use_container_width=True,
                        on_click=set_quick_filter,
                        args=(quick_filter,),
                    )

    # Savora's lightweight, catalogue-based food recommendation assistant.
    section_title("Your personal food finder", "Ask Savora ✦", "Tell us what you feel like eating and your budget. We'll find matching dishes from the current Savora menu.")
    with st.container(key="ask-savora-panel"):
        with st.form("ask_savora_form"):
            assistant_mood = st.selectbox(
                "What are you craving?",
                ["Comfort food", "Fresh & vegetarian", "Something spicy", "A sweet treat", "A quick bite", "Surprise me"],
                key="ask_savora_mood",
            )
            assistant_diet = st.selectbox(
                "Food preference",
                ["Anything", "Vegetarian only"],
                key="ask_savora_diet",
            )
            assistant_budget = st.number_input(
                "Your maximum budget (₹)", min_value=1, max_value=5000, value=150, step=25,
                key="ask_savora_budget",
            )
            assistant_submit = st.form_submit_button("Find my meal →", type="primary", use_container_width=True)
        if assistant_submit:
            st.session_state["ask_savora_requested"] = True
            st.session_state["ask_savora_saved_mood"] = assistant_mood
            st.session_state["ask_savora_saved_diet"] = assistant_diet
            st.session_state["ask_savora_saved_budget"] = assistant_budget

    if st.session_state.get("ask_savora_requested"):
        mood = st.session_state.get("ask_savora_saved_mood", "Surprise me")
        diet = st.session_state.get("ask_savora_saved_diet", "Anything")
        budget = st.session_state.get("ask_savora_saved_budget", 150)
        mood_terms = {
            "Comfort food": ("thali", "pulao", "curry", "idli", "comfort"),
            "Fresh & vegetarian": ("paneer", "poha", "idli", "vegetarian", "veg"),
            "Something spicy": ("spice", "masala", "curry", "bhaji", "tikka"),
            "A sweet treat": ("sweet", "modak", "sweets", "jaggery", "kesar"),
            "A quick bite": ("snack", "poha", "bhaji", "pav", "idli"),
            "Surprise me": (),
        }
        candidates = [
            food for food in get_food_catalog()
            if food_is_available(food)
            and food.get("price", 0) <= budget
            and (diet != "Vegetarian only" or food.get("vegetarian", False))
        ]
        terms = mood_terms.get(mood, ())
        if terms:
            mood_matches = [
                food for food in candidates
                if any(term in (food.get("name", "") + " " + food.get("category", "") + " " + food.get("description", "")).casefold() for term in terms)
            ]
            if mood_matches:
                candidates = mood_matches
        candidates.sort(key=lambda food: (-food.get("rating_value", 0), food.get("price", 0)))
        st.markdown(f"**Savora found {len(candidates)} matching {'dish' if len(candidates) == 1 else 'dishes'}** for {mood.lower()} under ₹{budget}.")
        if candidates:
            render_food_grid(candidates[:3], "ask_savora_results", show_availability=True)
        else:
            st.info("No matching dishes found in this menu. Try a higher budget or another food preference.")
        st.caption("Smart menu matching from Savora's current catalogue — not a live AI service. Menu availability and sample listings may change.")

    section_title("Find your perfect price", "What's your food budget?")
    st.markdown(
        '<p class="budget-intro">Discover delicious meals that fit your pocket.</p>',
        unsafe_allow_html=True,
    )
    budget_options = [
        ("🍲", "₹50–₹100", "Easy bites & little treats", 50, 100),
        ("🍛", "₹100–₹150", "Everyday favourites", 100, 150),
        ("🥘", "₹150–₹250", "A hearty meal to savour", 150, 250),
        ("✨", "₹250+", "Make it a special one", 250, None),
    ]
    budget_selection = st.session_state.get("budget_selection")
    with st.container(key="budget-options"):
        budget_columns = st.columns(4)
        for column, (icon, label, description, price_min, price_max) in zip(budget_columns, budget_options):
            with column:
                st.markdown(
                    f'<div class="budget-choice"><div class="budget-choice-icon">{icon}</div>'
                    f'<div><strong>{label}</strong><span>{description}</span></div></div>',
                    unsafe_allow_html=True,
                )
                st.button(
                    "See meals",
                    key=f"budget_range_{price_min}",
                    type="primary" if budget_selection and budget_selection["label"] == label else "secondary",
                    use_container_width=True,
                    on_click=set_budget_range,
                    args=(price_min, price_max),
                )

    st.markdown(
        '<div class="budget-custom"><div class="budget-custom-title">Have a different amount in mind?</div>'
        '<div class="budget-custom-copy">Set your maximum and we’ll find dishes priced at or below it.</div></div>',
        unsafe_allow_html=True,
    )
    with st.container(key="budget-custom-controls"):
        custom_budget_column, apply_budget_column, clear_budget_column = st.columns([2, 1, 1])
        with custom_budget_column:
            st.number_input(
                "Your maximum budget (₹)",
                min_value=1,
                value=150,
                step=50,
                key="custom_budget_amount",
            )
        with apply_budget_column:
            st.button(
                "Apply budget",
                key="apply_custom_budget",
                type="primary",
                use_container_width=True,
                on_click=apply_custom_budget,
            )
        with clear_budget_column:
            st.button(
                "Clear filter",
                key="clear_budget",
                use_container_width=True,
                on_click=clear_budget_selection,
                disabled=budget_selection is None and selected_quick_filter != "Budget",
            )
    if st.session_state.get("budget_error"):
        st.markdown(
            f'<p class="budget-custom-error">{escape(st.session_state["budget_error"])}</p>',
            unsafe_allow_html=True,
        )

    budget_selection = st.session_state.get("budget_selection")
    if budget_selection:
        section_title("Made for your budget", f"Meals {budget_selection['label']}")
        budget_foods = matching_foods(
            selected_category,
            selected_quick_filter,
            selected_budget,
            price_min=budget_selection["price_min"],
            price_max=budget_selection["price_max"],
            price_max_exclusive=budget_selection["price_max_exclusive"],
        )
        render_food_grid(
            budget_foods,
            "homepage_budget",
            show_availability=True,
            empty_message="No dishes match this budget and your current search or filters. Try another amount or clear a filter.",
        )
    else:
        st.info("Choose a budget above to see matching dishes from local kitchens.")


    recommendation_heading, recommendation_action = st.columns([5, 2], vertical_alignment="bottom")
    with recommendation_heading:
        section_title(
            "Picked for your cravings",
            "Find Something Delicious",
            "Discover something tasty for every craving.",
        )
    with recommendation_action:
        st.button(
            "Explore more →",
            key="home_recommendations_explore",
            use_container_width=True,
            on_click=open_listing,
            args=("explore",),
        )
    recommended_foods, recommendations_are_sample = home_recommendations(
        selected_category,
        selected_quick_filter,
        selected_budget,
    )
    if recommendations_are_sample:
        st.markdown(
            '<div class="test-data-note">Sample food recommendations</div>',
            unsafe_allow_html=True,
        )
    render_food_grid(recommended_foods, "home_recommendations")

    section_heading("Loved in your neighbourhood", "Local favourites", "Browse all", "explore")
    st.caption("Fresh picks from independent home kitchens nearby.")
    favourite_foods = matching_foods("All", "Popular", selected_budget)
    render_food_grid(favourite_foods, "home_favourites", show_availability=True)

    section_title(
        "The people behind the plates",
        "Nearby home kitchens",
        "Local Flavours. Delivered Faster.",
    )
    query = st.session_state.get("food_search", "").strip().casefold()
    visible_sellers = [
        seller
        for seller in get_seller_profiles()
        if not query
        or query in seller["name"].casefold()
        or query in seller["specialty"].casefold()
    ]
    render_seller_grid(visible_sellers[:3])
    st.button(
        "See all home chefs →",
        key="open_sellers",
        use_container_width=True,
        on_click=navigate,
        args=("sellers",),
    )

    section_title("More than a meal", "The Savora neighbourhood")
    features = [
        ("🍲", "Group ordering", "Create a group code and build one shared meal list together.", "group", "Start a group order"),
        ("₹", "Smart budget meals", "Choose a price cap, sort nearby meals, and add favourites to your cart.", "budget", "Find meals in budget"),
        ("⌂", "Homemade food discovery", "Meet local home chefs and open their full sample menus.", "chefs", "Explore home chefs"),
        ("✦", "Local food gems", "Find neighbourhood specialties from small local kitchens.", "gems", "Discover food gems"),
    ]
    with st.container(key="feature-grid"):
        feature_columns = st.columns(4)
        for index, (icon, title, copy, action, button_label) in enumerate(features):
            with feature_columns[index % 4]:
                st.markdown(
                    f'<div class="feature-card"><div class="feature-icon">{icon}</div>'
                    f'<h3>{title}</h3><p>{copy}</p></div>',
                    unsafe_allow_html=True,
                )
                st.button(
                    button_label,
                    key=f"feature_{action}",
                    use_container_width=True,
                    on_click=set_feature,
                    args=(action,),
                )

section_title("A little something extra", "Made with care, close to home")
st.markdown(
    '<div class="trust-row"><span>♡ &nbsp;Made with care</span>'
    '<span>⌂ &nbsp;Real home kitchens</span><span>✦ &nbsp;Freshly prepared</span>'
    '<span>☼ &nbsp;Supporting local cooks</span></div>',
    unsafe_allow_html=True,
)

footer_columns = st.columns([2, 1, 1, 1, 1])
with footer_columns[0]:
    st.markdown('<div class="footer-brand">Savora</div><div>Good food, close to home.</div>', unsafe_allow_html=True)
footer_links = ["About Savora", "Contact", "Help", "Become a Seller"]
for column, label in zip(footer_columns[1:], footer_links):
    with column:
        if label == "Become a Seller":
            st.button("Seller Dashboard (Demo)", key="footer_seller", use_container_width=True, on_click=navigate, args=("seller_dashboard",))
        else:
            st.button(label, key=f"footer_{label}", use_container_width=True, on_click=show_footer_info, args=(label,))
if st.session_state.get("footer_info"):
    st.info(f"{st.session_state['footer_info']} · Savora is a local-food sample experience. Contact and support options will appear here.")
st.caption("Made for Ahilyanagar and nearby areas · © 2025 Savora · Sample data only")
