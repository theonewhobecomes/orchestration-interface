import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestration_interface.providers import Featherless, LocalModels, NoRedirect
from orchestration_interface.provider_workers import ProviderWorkers
from orchestration_interface.runtime import Director
from orchestration_interface.ledger import Ledger


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_key_never_appears_in_public_settings_or_ledger(self):
        ledger = Ledger(self.root)
        director = Director(ledger, self.root)
        director.configure_chat('featherless', 'example/model', 'private-key-canary')
        public = json.dumps([director.snapshot(), director.featherless.snapshot(), ledger.snapshot()])
        self.assertNotIn('private-key-canary', public)
        self.assertEqual(director.featherless.path.stat().st_mode & 0o777, 0o600)
        director.configure_chat('codex')
        self.assertEqual(director.provider, 'codex')
        self.assertEqual(director.featherless.key(), 'private-key-canary')

    def test_request_reads_one_consistent_endpoint_and_key(self):
        from orchestration_interface.providers import Compatible

        client = Compatible(self.root)
        first = {"endpoint": "https://first.example.invalid/v1", "key": "first-test-only"}
        other = {"endpoint": "https://other.example.invalid/v1", "key": "other-test-only"}
        with patch.object(client, "settings", side_effect=[first, other]) as read, \
                patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"{}"
            client.request("/models")
            read.assert_called_once()
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, first["endpoint"] + "/models")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + first["key"])

    def test_fresh_runtime_requires_explicit_route_even_with_environment_credentials(self):
        ledger = Ledger(self.root)
        with patch.dict(os.environ, FEATHERLESS_API_KEY="ambient-key", FEATHERLESS_MODEL="ambient-model"), \
                patch("orchestration_interface.runtime.CodexRPC") as native, \
                patch.object(Featherless, "request") as http:
            director = Director(ledger, self.root)
            self.assertEqual(director.snapshot()["provider"], "unconfigured")
            self.assertEqual(director.snapshot()["model"], "")
            with self.assertRaises(ValueError):
                director.chat("This draft must stay local")
            with self.assertRaises(ValueError):
                director.check()
            self.assertFalse(ledger.snapshot()["messages"])
            self.assertIsNone(director.worker)
            native.assert_not_called()
            http.assert_not_called()
            director.close()

    def test_saved_selection_wins_over_old_thread_and_unknown_settings_fail_closed(self):
        ledger = Ledger(self.root)
        ledger.set("director_thread", "existing-session")
        director = Director(ledger, self.root)
        self.assertEqual(director.provider, "codex")
        director.configure_chat("local", "chosen", endpoint="http://localhost:11777/v1")
        director.close()
        reopened = Director(ledger, self.root)
        self.assertEqual(reopened.provider, "local")
        self.assertEqual(reopened.snapshot()["model"], "chosen")
        reopened.close()
        ledger.set("chat_provider", "unrecognized")
        self.assertEqual(Director(ledger, self.root).provider, "unconfigured")

    def test_credentials_are_bound_to_one_endpoint_for_both_chat_and_workers(self):
        ledger = Ledger(self.root)
        director = Director(ledger, self.root)
        workers = ProviderWorkers(ledger)
        for provider, base in [("local", "http://127.0.0.1:"), ("compatible", "https://provider.example:")]:
            for port, key, retained in [(9001, "private", True), (9001, "", True), (9002, "", False)]:
                endpoint = f"{base}{port}/v1"
                director.configure_chat(provider, "test-model", key, endpoint)
                config = workers.configure([{"id": "default", "provider": provider,
                                             "model": "test-model", "key": key, "endpoint": endpoint}])
                self.assertEqual(director.chat_adapter().key(), "private" if retained else "")
                self.assertEqual(config["routes"][0]["key_available"], retained)
        director.close()

    def test_public_model_listing_is_not_authentication(self):
        client = Featherless(self.root)
        client.configure('example/model', 'secret')
        with patch.object(client, 'request', side_effect=ValueError('bad account')) as request:
            with self.assertRaises(ValueError):
                client.check()
            request.assert_called_once_with('/plan')

    def test_local_url_and_model_are_checked(self):
        client = LocalModels(self.root)
        for endpoint in ['http://example.org/v1', 'https://127.0.0.1:1234/v1',
                         'http://user@127.0.0.1:1234/v1', 'http://127.0.0.1:1234/v1?x=1']:
            with self.assertRaises(ValueError):
                client.configure_local(endpoint, 'model')
        client.configure_local('http://127.0.0.1:1234/v1', 'model')
        with patch.object(client, 'request', return_value={'data': [{'id': 'different'}]}):
            with self.assertRaises(ValueError):
                client.check()
        with patch.object(client, 'request', return_value={'data': [{'id': 'model'}]}):
            self.assertFalse(client.check()['inference_verified'])

    def test_http_reply_retains_private_identity_but_does_not_claim_codex(self):
        ledger = Ledger(self.root)
        ledger.set('identity_context', 'I am an existing identity with an original history elsewhere.')
        director = Director(ledger, self.root)
        director.configure_chat('featherless', 'example/model', 'secret')
        with patch.object(director.featherless, 'complete', return_value={
            'choices': [{'message': {'content': json.dumps({'reply': 'Hello there.', 'proposal': None})}, 'finish_reason': 'stop'}],
            'usage': {'total_tokens': 20}}) as complete:
            director.chat('Hello')
            director.worker.join(3)
            self.assertEqual(director.state, 'ready')
            self.assertEqual(ledger.snapshot()['messages'][-1]['text'], 'Hello there.')
            messages = complete.call_args.args[0]
            self.assertIn('existing identity', messages[0]['content'])
            self.assertIn('uses featherless', messages[0]['content'])
            self.assertNotIn('secret', json.dumps(messages))
        director.close()

    def test_redirects_never_receive_credentials(self):
        with self.assertRaises(ValueError):
            NoRedirect().redirect_request(None, None, 302, '', {}, 'https://elsewhere.test')

    def test_symlinked_private_settings_are_not_read(self):
        target = self.root/'other.json'
        target.write_text('{"key":"do-not-read"}')
        (self.root/'providers.private.json').symlink_to(target)
        with self.assertRaises(OSError):
            Featherless(self.root).settings()


if __name__ == '__main__':
    unittest.main()
