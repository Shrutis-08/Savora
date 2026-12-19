import json
import logging

from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class FirebaseAuthError(Exception):
    pass


_FIREBASE_AUTH_MESSAGES = {
    "EMAIL_EXISTS": "An account already exists for that email address.",
    "INVALID_EMAIL": "Enter a valid email address.",
    "INVALID_LOGIN_CREDENTIALS": "The email address or password is incorrect.",
    "EMAIL_NOT_FOUND": "The email address or password is incorrect.",
    "INVALID_PASSWORD": "The email address or password is incorrect.",
    "USER_DISABLED": "This account is disabled. Contact support.",
    "WEAK_PASSWORD": "Choose a password with at least 6 characters.",
    "TOO_MANY_ATTEMPTS_TRY_LATER": "Too many attempts. Wait a little and try again.",
}


def _identity_tool_request(url, payload, form_encoded=False):

    headers = {"Content-Type": "application/json"}

    request_data = json.dumps(payload).encode("utf-8")

    if form_encoded:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        request_data = urlencode(payload).encode("ascii")

    request = Request(
        url,
        data=request_data,
        headers=headers,
        method="POST",
    )

    try:
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    except HTTPError as error:

        try:
            response_body = json.loads(
                error.read(16384).decode("utf-8")
            )

        except (UnicodeDecodeError, json.JSONDecodeError):
            response_body = {}

        finally:
            error.close()

        firebase_message = (
            response_body.get("error", {}).get("message", "")
            if isinstance(response_body, dict)
            else ""
        )

        # Diagnostic logging: record Firebase error code only.
        error_code = firebase_message.split(":", 1)[0]

        logging.error(
            "Firebase Authentication error code: %s",
            error_code or "UNKNOWN_ERROR",
        )

        raise FirebaseAuthError(
            _FIREBASE_AUTH_MESSAGES.get(
                error_code,
                "Firebase Authentication could not complete the request.",
            )
        ) from error

    except (URLError, TimeoutError) as error:

        logging.error(
            "Could not reach Firebase Authentication: %s",
            type(error).__name__,
        )

        raise FirebaseAuthError(
            "Could not reach Firebase Authentication. "
            "Check your connection and try again."
        ) from error

    except (UnicodeDecodeError, json.JSONDecodeError) as error:

        logging.error(
            "Firebase returned an invalid response: %s",
            type(error).__name__,
        )

        raise FirebaseAuthError(
            "Firebase Authentication returned an invalid response."
        ) from error


def sign_in_with_email_password(
    api_key,
    email,
    password,
    create_account=False,
):

    if not api_key:
        raise FirebaseAuthError(
            "Firebase email/password authentication is not configured. "
            "Add firebase_web_api_key to Streamlit secrets."
        )

    operation = (
        "signUp"
        if create_account
        else "signInWithPassword"
    )
    logging.error("Firebase auth operation: %s", operation)
    url = (
        "https://identitytoolkit.googleapis.com/v1/"
        f"accounts:{operation}?key={api_key}"
    )

    return _identity_tool_request(
        url,
        {
            "email": email.strip(),
            "password": password,
            "returnSecureToken": True,
        },
    )


def refresh_id_token(api_key, refresh_token):

    if not api_key or not refresh_token:
        raise FirebaseAuthError(
            "Your sign-in has expired. Sign in again to continue."
        )

    url = (
        "https://securetoken.googleapis.com/v1/token"
        f"?key={api_key}"
    )

    return _identity_tool_request(
        url,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        form_encoded=True,
    )