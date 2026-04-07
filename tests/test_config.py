"""
Testes de configuração: defaults, validação, falha em live sem confirmação.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


class TestConfigDefaults(unittest.TestCase):
    def setUp(self):
        # Limpa variáveis relevantes antes de cada teste
        for key in ["LIVE_MODE", "LIVE_MODE_CONFIRMED", "SYMBOL", "TRADE_SIZE_USD",
                    "HL_PRIVATE_KEY", "HL_ACCOUNT_ADDRESS"]:
            os.environ.pop(key, None)

    def test_paper_mode_default(self):
        os.environ["LIVE_MODE"] = "false"
        # Reimporta Config para pegar o estado limpo
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        from src.config import Config
        self.assertFalse(Config.LIVE_MODE)

    def test_symbol_default(self):
        os.environ.pop("SYMBOL", None)
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        from src.config import Config
        self.assertEqual(Config.SYMBOL, "ETH")

    def test_validate_paper_ok(self):
        os.environ["LIVE_MODE"] = "false"
        os.environ["SYMBOL"] = "ETH"
        os.environ["TRADE_SIZE_USD"] = "50"
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        from src.config import Config
        # Não deve lançar exceção
        Config.validate()

    def test_validate_live_fails_without_confirmation(self):
        os.environ["LIVE_MODE"] = "true"
        os.environ["HL_PRIVATE_KEY"] = "0xabc"
        os.environ["HL_ACCOUNT_ADDRESS"] = "0xdef"
        os.environ.pop("LIVE_MODE_CONFIRMED", None)
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        from src.config import Config
        with self.assertRaises(EnvironmentError):
            Config.validate()

    def test_validate_live_fails_without_private_key(self):
        os.environ["LIVE_MODE"] = "true"
        os.environ["LIVE_MODE_CONFIRMED"] = "yes_i_know"
        os.environ.pop("HL_PRIVATE_KEY", None)
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        from src.config import Config
        with self.assertRaises(EnvironmentError):
            Config.validate()

    def test_validate_live_ok_with_all_fields(self):
        os.environ["LIVE_MODE"] = "true"
        os.environ["LIVE_MODE_CONFIRMED"] = "yes_i_know"
        os.environ["HL_PRIVATE_KEY"] = "0xabc123"
        os.environ["HL_ACCOUNT_ADDRESS"] = "0xdef456"
        os.environ["TRADE_SIZE_USD"] = "50"
        os.environ["MAX_DAILY_LOSS_USD"] = "20"
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        from src.config import Config
        # Não deve lançar
        Config.validate()

    def tearDown(self):
        # Reset para paper mode após cada teste
        os.environ["LIVE_MODE"] = "false"
        os.environ.pop("LIVE_MODE_CONFIRMED", None)
        if "src.config" in sys.modules:
            del sys.modules["src.config"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
