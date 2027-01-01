"""The monthly Claude API credit's status comes from the owner-verified
setting alone: the amount and currency, 'none' or 'unverified'."""

import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib.apicredit import CreditSettingError, status  # noqa: E402

VERIFIED = {"verified_by": "owner", "verified_on": "2026-12-16"}


class Unverified(unittest.TestCase):
    def test_unverified_when_no_setting_is_set(self):
        for setting in (None, {}):
            with self.subTest(setting=setting):
                got = status(setting)
                self.assertEqual(got.state, "unverified")
                self.assertIsNone(got.amount)
                self.assertEqual(got.words(), "unverified")

    def test_unverified_when_an_amount_has_no_confirmation(self):
        # An estimate with nobody's confirmation is never shown as the allowance.
        for setting in (
            {"amount": 100, "currency": "USD"},
            {"amount": 100, "currency": "USD", "verified_by": "owner"},
            {"amount": 100, "currency": "USD", "verified_on": "2026-12-16"},
            {"amount": 100, "currency": "USD", "verified_by": "  ", "verified_on": "2026-12-16"},
            {"amount": 0, "verified_by": "", "verified_on": "2026-12-16"},
        ):
            with self.subTest(setting=setting):
                got = status(setting)
                self.assertEqual(got.state, "unverified")
                self.assertEqual(got.words(), "unverified")
                self.assertNotIn("100", got.words())


class Configured(unittest.TestCase):
    def test_configured_amount_and_currency_when_owner_verified(self):
        got = status({"amount": 100, "currency": "USD", **VERIFIED})
        self.assertEqual(got.state, "configured")
        self.assertEqual(got.amount, Decimal("100"))
        self.assertEqual(got.currency, "USD")
        self.assertEqual(got.words(), "100 USD")

    def test_configured_decimal_string_and_date_object(self):
        got = status({"amount": "12.50", "currency": "EUR", "verified_by": "owner", "verified_on": date(2026, 12, 1)})
        self.assertEqual(got.state, "configured")
        self.assertEqual(got.words(), "12.50 EUR")


class NoneAllowance(unittest.TestCase):
    def test_none_for_a_verified_zero_allowance(self):
        for setting in ({"amount": 0, **VERIFIED}, {"amount": "0", "currency": "USD", **VERIFIED},
                        {"amount": "0.00", **VERIFIED}):
            with self.subTest(setting=setting):
                got = status(setting)
                self.assertEqual(got.state, "none")
                self.assertIsNone(got.amount)
                self.assertEqual(got.words(), "none")


class Refused(unittest.TestCase):
    def test_refused_malformed_settings(self):
        for setting in (
            "100 USD",
            ["amount", 100],
            {"amount": 100, "currency": "USD", "estimate": 100, **VERIFIED},
            {"currency": "USD", **VERIFIED},
            {"amount": -5, "currency": "USD", **VERIFIED},
            {"amount": "1.005", "currency": "USD", **VERIFIED},
            {"amount": 10.5, "currency": "USD", **VERIFIED},
            {"amount": True, "currency": "USD", **VERIFIED},
            {"amount": "ten", "currency": "USD", **VERIFIED},
            {"amount": 100, **VERIFIED},
            {"amount": 100, "currency": "usd", **VERIFIED},
            {"amount": 100, "currency": "$", **VERIFIED},
            {"amount": 0, "currency": "dollars", **VERIFIED},
            {"amount": 100, "currency": "USD", "verified_by": "owner", "verified_on": "last week"},
        ):
            with self.subTest(setting=setting):
                with self.assertRaises(CreditSettingError):
                    status(setting)

    def test_refused_even_without_confirmation_and_names_the_key(self):
        # A malformed setting is surfaced, never hidden as 'unverified'.
        with self.assertRaises(CreditSettingError) as caught:
            status({"amount": 100, "currency": "USD", "estimate": 100})
        self.assertIn("estimate", str(caught.exception))
        with self.assertRaises(CreditSettingError):
            status({"amount": -1, "currency": "USD"})


class OwnerAttestation(unittest.TestCase):
    def test_unverified_when_someone_other_than_the_owner_confirms(self):
        # Only `verified_by: owner` confirms; another name never verifies a positive or a zero allowance.
        for who in ("vector", "a ghost", "Owner?", "estimate"):
            for amount in (100, 0):
                with self.subTest(who=who, amount=amount):
                    got = status({"amount": amount, "currency": "USD", "verified_by": who, "verified_on": "2026-12-16"})
                    self.assertEqual(got.state, "unverified")
                    self.assertIsNone(got.amount)

    def test_refused_when_verified_by_is_not_text(self):
        for who in (True, 1, ["owner"]):
            for amount in (100, 0):
                with self.subTest(who=who, amount=amount):
                    with self.assertRaises(CreditSettingError):
                        status({"amount": amount, "currency": "USD", "verified_by": who, "verified_on": "2026-12-16"})


class SuppliedValuesChecked(unittest.TestCase):
    def test_refused_bad_date_even_without_a_verifier(self):
        for setting in ({"amount": 100, "currency": "USD", "verified_on": "last week"},
                        {"amount": 0, "verified_by": "", "verified_on": "2026-13-45"},
                        {"amount": 0, "verified_on": True}):
            with self.subTest(setting=setting):
                with self.assertRaises(CreditSettingError):
                    status(setting)

    def test_refused_supplied_falsy_currency_for_a_zero_allowance(self):
        for currency in (False, 0, "", None):
            with self.subTest(currency=currency):
                with self.assertRaises(CreditSettingError):
                    status({"amount": 0, "currency": currency, **VERIFIED})
        # Omitting the currency for a verified zero is still 'none'.
        self.assertEqual(status({"amount": 0, **VERIFIED}).state, "none")


class Shapes(unittest.TestCase):
    def test_configured_large_amount_has_no_digit_cap(self):
        got = status({"amount": "12345678901.25", "currency": "USD", **VERIFIED})
        self.assertEqual(got.state, "configured")
        self.assertEqual(got.words(), "12345678901.25 USD")

    def test_configured_from_a_read_only_mapping(self):
        from types import MappingProxyType
        got = status(MappingProxyType({"amount": 100, "currency": "USD", **VERIFIED}))
        self.assertEqual(got.words(), "100 USD")
        self.assertEqual(status(MappingProxyType({})).state, "unverified")


class ExactValues(unittest.TestCase):
    def test_padded_owner_marker_never_confirms(self):
        # Only the exact text `owner` confirms; padding is not the owner's word.
        for who in (" owner", "owner ", "owner\n", "\towner"):
            for amount in (100, 0):
                with self.subTest(who=who, amount=amount):
                    got = status({"amount": amount, "currency": "USD", "verified_by": who, "verified_on": "2026-12-16"})
                    self.assertEqual(got.state, "unverified")
                    self.assertIsNone(got.amount)

    def test_refused_supplied_null_or_empty_date_without_a_verifier(self):
        for when in (None, "", "  "):
            for setting in ({"amount": 100, "currency": "USD", "verified_on": when},
                            {"amount": 0, "verified_on": when},
                            {"amount": 100, "currency": "USD", "verified_by": "owner", "verified_on": when}):
                with self.subTest(setting=setting):
                    with self.assertRaises(CreditSettingError):
                        status(setting)
        # An omitted date is still allowed: it is simply unconfirmed.
        self.assertEqual(status({"amount": 100, "currency": "USD"}).state, "unverified")
        self.assertEqual(status({"amount": 0}).state, "unverified")

    def test_refused_padded_date(self):
        for when in (" 2026-12-16", "2026-12-16\n"):
            with self.subTest(when=when):
                with self.assertRaises(CreditSettingError):
                    status({"amount": 100, "currency": "USD", "verified_by": "owner", "verified_on": when})

    def test_refused_supplied_null_verifier(self):
        for setting in ({"amount": 100, "currency": "USD", "verified_by": None, "verified_on": "2026-12-16"},
                        {"amount": 0, "verified_by": None},
                        {"amount": 100, "currency": "USD", "verified_by": None}):
            with self.subTest(setting=setting):
                with self.assertRaises(CreditSettingError):
                    status(setting)

    def test_refused_supplied_currency_with_trailing_whitespace(self):
        for currency in ("USD\n", "USD ", " USD", "USD\r\n"):
            for amount in (100, 0):
                with self.subTest(currency=currency, amount=amount):
                    with self.assertRaises(CreditSettingError):
                        status({"amount": amount, "currency": currency, **VERIFIED})

    def test_refused_padded_amount_text(self):
        for amount in ("100\n", " 100", "100 "):
            with self.subTest(amount=amount):
                with self.assertRaises(CreditSettingError):
                    status({"amount": amount, "currency": "USD", **VERIFIED})

    def test_amount_past_the_digit_limit_is_reported(self):
        # Python refuses str() of an int past sys.get_int_max_str_digits() (4300 by default).
        huge = 10 ** 5000
        got = status({"amount": huge, "currency": "USD", **VERIFIED})
        self.assertEqual(got.state, "configured")
        # The expected text is built by hand, not from the code's own formatting:
        # a 1 followed by 5000 zeros, then the currency.
        digits = "1" + "0" * 5000
        self.assertEqual(got.amount, Decimal(digits))
        self.assertEqual(got.words(), digits + " USD")
        with self.assertRaises(CreditSettingError):
            status({"amount": -huge, "currency": "USD", **VERIFIED})

    def test_amount_past_the_digit_limit_keeps_every_digit_in_order(self):
        # A uniform 1-and-zeros number would also come out right from a
        # formatter that drops or reorders digits, or writes an exponent only
        # sometimes. So: 5000 digits that repeat "1234567890", made by
        # arithmetic (int("...") of this length is itself refused), checked
        # against a literal block and its exact count, never against the
        # code's own formatting.
        block = "1234567890"
        huge = 0
        for _ in range(500):
            huge = huge * 10 ** 10 + 1234567890
        got = status({"amount": huge, "currency": "EUR", **VERIFIED}).words()
        self.assertEqual(len(got), 5000 + len(" EUR"))
        self.assertTrue(got.endswith(" EUR"))
        text = got[:-len(" EUR")]
        self.assertNotIn("E", text)
        self.assertNotIn(".", text)
        for start in range(0, 5000, 10):
            self.assertEqual(text[start:start + 10], block, f"digits {start} to {start + 10}")


if __name__ == "__main__":
    unittest.main()
