"""The Jetson profile, request limits, model budget and the `raza` launcher."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ProfileTests(unittest.TestCase):
    def run_raza(self, *args, **overrides):
        env = {k: v for k, v in os.environ.items() if not k.startswith('RAZAAI_')}
        env.update(overrides)
        return subprocess.run([str(ROOT / 'raza'), *args], cwd='/tmp', env=env,
                              capture_output=True, text=True)

    def test_single_jetson_profile(self):
        from app.profiles import JETSON, PROFILES, get_profile

        self.assertEqual(list(PROFILES), ['jetson'])
        self.assertIs(get_profile('8g'), JETSON)  # older service files still say 8g
        self.assertIs(get_profile(''), JETSON)
        with self.assertRaises(ValueError):
            get_profile('standard')
        data = json.loads(self.run_raza('config').stdout)
        self.assertEqual((data['context'], data['batch']), (JETSON.context, JETSON.batch))
        self.assertEqual(data['model'], data['code_model'])

    def test_subcommands_and_session_routing(self):
        import types
        from unittest.mock import Mock, patch
        from app.launcher import main

        session = Mock(return_value=0)
        with patch.dict(sys.modules, {'app.main': types.SimpleNamespace(main=session)}):
            main([])
            session.assert_called_once_with([])
            session.reset_mock()
            main(['-p', 'what is DHCP option 43'])
            session.assert_called_once_with(['-p', 'what is DHCP option 43'])
            session.reset_mock()
            main(['why', 'is', 'dns', 'slow'])
            session.assert_called_once_with(['why', 'is', 'dns', 'slow'])
        for removed in ('web', 'token', 'code'):
            result = self.run_raza(removed, '--help')
            self.assertNotIn('browser', result.stdout.lower())

    def test_rejects_unsafe_context(self):
        for value in ('-1', '0', 'bad', '32768'):
            result = self.run_raza('config', RAZAAI_OLLAMA_NUM_CTX=value)
            self.assertNotEqual(result.returncode, 0)
        result = self.run_raza('config', RAZAAI_OLLAMA_NUM_BATCH='1024')
        self.assertNotEqual(result.returncode, 0)

    def test_explicit_model_override(self):
        data = json.loads(self.run_raza('config', RAZAAI_CODE_MODEL='my-coder:q4',
                                        RAZAAI_OLLAMA_MODEL='my-chat:q4').stdout)
        self.assertEqual(data['code_model'], 'my-coder:q4')
        self.assertEqual(data['model'], 'my-chat:q4')

    def test_model_setup_builds_one_tag_without_a_template(self):
        from unittest.mock import patch
        from app.launcher import setup_models
        from app.profiles import JETSON

        definitions = {}

        def run(command, **kwargs):
            if command[1] == 'create':
                definitions[command[2]] = Path(command[-1]).read_text()
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'local model.gguf'
            source.write_bytes(b'GGUF-test')
            setup_models(JETSON, str(source), runner=run)
        self.assertEqual(list(definitions), [JETSON.model])
        text = definitions[JETSON.model]
        self.assertIn(f'FROM {json.dumps(str(source))}', text)
        self.assertIn(f'num_ctx {JETSON.context}', text)
        self.assertIn(f'num_batch {JETSON.batch}', text)
        self.assertIn('created by Brad Heffernan', text)
        # The model's own chat template must survive, or native tool calls break.
        self.assertNotIn('TEMPLATE', text)
        with self.assertRaises(ValueError):
            JETSON.modelfile('example\nPARAMETER num_ctx 99999')

    def test_install_does_not_reuse_foreign_lock(self):
        text = (ROOT / 'install.sh').read_text()
        self.assertIn('pip install -q -r requirements.txt', text)
        self.assertNotIn('requirements.lock', text)
        self.assertNotIn('source .env', text)
        override = (ROOT / 'deploy/ollama-override.conf').read_text()
        self.assertIn('OLLAMA_CONTEXT_LENGTH=8192', override)
        self.assertIn('OLLAMA_HOST=127.0.0.1', override)


class ModelBudgetTests(unittest.TestCase):
    def test_models_must_fit_the_jetson(self):
        from unittest.mock import patch
        from app.ollama_client import OllamaClient, OllamaError

        for count, quant, accepted in (
            (4_000_000_000, 'Q4_K_M', True),    # Qwen3 4B
            (2_500_000_000, 'Q8_0', True),      # MiniCPM5 2B
            (5_100_000_000, 'Q4_0', True),      # Gemma 4 E2B QAT
            (9_650_000_000, 'Q4_K_M', False),   # Qwen3.5 9B
            (3_100_000_000, 'F16', False),      # unquantized 3B
            (None, '', True),                   # no metadata: nothing to judge
        ):
            client = OllamaClient(model=f'budget-test-{count}-{quant}')
            info = {'model_info': {'general.parameter_count': count},
                    'details': {'quantization_level': quant}}
            with self.subTest(count=count, quant=quant), patch.object(client, 'model_info', return_value=info), \
                    patch('urllib.request.urlopen') as generate:
                if accepted:
                    client.validate_memory_budget()
                else:
                    with self.assertRaises(OllamaError):
                        client.chat([{'role': 'user', 'content': 'hi'}])
                    generate.assert_not_called()

    def test_budget_verdict_is_cached(self):
        from unittest.mock import patch
        from app.ollama_client import OllamaClient

        client = OllamaClient(model='budget-cache-test')
        info = {'model_info': {'general.parameter_count': 4e9}, 'details': {'quantization_level': 'Q4_K_M'}}
        with patch.object(client, 'model_info', return_value=info) as show:
            client.validate_memory_budget()
            client.validate_memory_budget()
        self.assertEqual(show.call_count, 1)

    def test_missing_model_is_explained(self):
        from unittest.mock import patch
        from app.ollama_client import OllamaClient, OllamaError

        client = OllamaClient(model='not-installed-test')
        with patch.object(client, 'model_info', side_effect=OllamaError('404', http_code=404)):
            with self.assertRaisesRegex(OllamaError, 'raza models'):
                client.validate_memory_budget()


class DoctorTests(unittest.TestCase):
    def test_ollama_exposure_is_read_from_the_effective_host(self):
        from app.doctor import ollama_listens_publicly

        for host, public in (("", False), ("127.0.0.1:11434", False), ("localhost:11434", False),
                             ("0.0.0.0:11434", True), ("0.0.0.0", True), ("[::]:11434", True),
                             (":11434", True), ("http://0.0.0.0:11434", True), ("192.168.55.1:11434", True)):
            with self.subTest(host=host):
                self.assertEqual(ollama_listens_publicly({"OLLAMA_HOST": host}), public)

    def test_environment_parsing_handles_drop_ins_and_systemctl_show(self):
        from app.doctor import OLLAMA_TUNING, _environment_from_text

        shown = _environment_from_text('OLLAMA_HOST=0.0.0.0:11434 "OLLAMA_KV_CACHE_TYPE=q8_0" OLLAMA_NUM_PARALLEL=1')
        self.assertEqual(shown["OLLAMA_HOST"], "0.0.0.0:11434")
        self.assertEqual(shown["OLLAMA_KV_CACHE_TYPE"], "q8_0")
        ours = _environment_from_text((ROOT / 'deploy/ollama-override.conf').read_text())
        self.assertEqual({k: ours.get(k) for k in OLLAMA_TUNING}, OLLAMA_TUNING)
        self.assertEqual(ours["OLLAMA_HOST"], "127.0.0.1:11434")


if __name__ == '__main__':
    unittest.main()
