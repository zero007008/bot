import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon.errors import SessionPasswordNeededError

import termux_scan


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_login_without_2fa_uses_phone_code_hash(self):
        client = SimpleNamespace(
            connect=AsyncMock(),
            is_user_authorized=AsyncMock(return_value=False),
            send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash-123")),
            sign_in=AsyncMock(),
        )
        with patch("builtins.input", side_effect=["+959000000000", "12345"]):
            await termux_scan.login(client)

        client.sign_in.assert_awaited_once_with(
            phone="+959000000000",
            code="12345",
            phone_code_hash="hash-123",
        )

    async def test_empty_2fa_password_stops_with_clear_message(self):
        client = SimpleNamespace(
            connect=AsyncMock(),
            is_user_authorized=AsyncMock(return_value=False),
            send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash-123")),
            sign_in=AsyncMock(side_effect=SessionPasswordNeededError(request=None)),
        )
        with patch("builtins.input", side_effect=["+959000000000", "12345"]), patch(
            "termux_scan.getpass.getpass", return_value=""
        ):
            with self.assertRaisesRegex(RuntimeError, "Two-Step Verification password"):
                await termux_scan.login(client)

        self.assertEqual(client.sign_in.await_count, 1)

    async def test_2fa_password_is_submitted_only_when_telegram_requires_it(self):
        client = SimpleNamespace(
            connect=AsyncMock(),
            is_user_authorized=AsyncMock(return_value=False),
            send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash-123")),
            sign_in=AsyncMock(side_effect=[SessionPasswordNeededError(request=None), None]),
        )
        with patch("builtins.input", side_effect=["+959000000000", "12345"]), patch(
            "termux_scan.getpass.getpass", return_value="example-password"
        ):
            await termux_scan.login(client)

        self.assertEqual(client.sign_in.await_count, 2)
        client.sign_in.assert_awaited_with(password="example-password")


if __name__ == "__main__":
    unittest.main()
