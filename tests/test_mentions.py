import unittest

from orchestration_interface.mentions import addressed_manager


class AddressedManagerTests(unittest.TestCase):
    def test_routes_configured_alias_case_insensitively(self):
        self.assertEqual(
            addressed_manager("  @Lead:  please help  ", ["Lead"]),
            ("Lead", "please help"),
        )

    def test_routes_multiline_chat(self):
        self.assertEqual(addressed_manager("@Lead : first\nsecond", ["Lead"]), ("Lead", "first\nsecond"))

    def test_address_without_body_returns_empty_body(self):
        self.assertEqual(addressed_manager("@lead", ["Lead"]), ("Lead", ""))
        self.assertEqual(addressed_manager("@lead:   ", ["Lead"]), ("Lead", ""))

    def test_unknown_and_non_manager_aliases_are_unchanged(self):
        for text in ("@unknown hello", "@worker hello"):
            with self.subTest(text=text):
                self.assertEqual(addressed_manager(text, ["Lead"]), (None, text))

    def test_embedded_mentions_and_email_addresses_are_unchanged(self):
        for text in ("hello @lead", "name@lead hello"):
            with self.subTest(text=text):
                self.assertEqual(addressed_manager(text, ["Lead"]), (None, text))

    def test_prefix_and_malformed_delimiter_do_not_route(self):
        for text in ("@leadership hello", "@lead, hello", "@lead/hello"):
            with self.subTest(text=text):
                self.assertEqual(addressed_manager(text, ["Lead"]), (None, text))

    def test_ordinary_conversation_is_unchanged(self):
        for text in ("hello", "  hello @lead  ", ""):
            with self.subTest(text=text):
                self.assertEqual(addressed_manager(text, ["Lead"]), (None, text))


if __name__ == "__main__":
    unittest.main()
