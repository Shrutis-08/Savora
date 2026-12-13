import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

from firebase_auth import refresh_id_token, sign_in_with_email_password


class FirebaseAuthTests(unittest.TestCase):
    @patch("firebase_auth.urlopen")
    def test_sign_in_sends_credentials_over_json_request(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"idToken":"verified-token"}'
        urlopen.return_value = response

        result = sign_in_with_email_password(
            "public-api-key",
            " diner@example.test ",
            "example-password",
        )

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(
            json.loads(request.data),
            {
                "email": "diner@example.test",
                "password": "example-password",
                "returnSecureToken": True,
            },
        )
        self.assertEqual(result["idToken"], "verified-token")

    @patch("firebase_auth.urlopen")
    def test_refresh_uses_firebase_form_encoded_token_request(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"id_token":"renewed-token"}'
        urlopen.return_value = response

        result = refresh_id_token("public-api-key", "refresh-token")

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.get_header("Content-type"),
            "application/x-www-form-urlencoded",
        )
        self.assertEqual(
            parse_qs(request.data.decode("ascii")),
            {"grant_type": ["refresh_token"], "refresh_token": ["refresh-token"]},
        )
        self.assertEqual(result["id_token"], "renewed-token")


if __name__ == "__main__":
    unittest.main()
