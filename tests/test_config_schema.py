import copy
import unittest

from wb.core.config_loader import load_config
from wb.core.config_schema import ConfigValidationError, validate_config


class ConfigSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config("config.example.json")

    def test_example_config_validates(self) -> None:
        self.assertIs(validate_config(self.config), self.config)

    def test_current_config_validates(self) -> None:
        current = load_config("config.json")
        self.assertIs(validate_config(current), current)

    def test_rejects_secret_like_keys(self) -> None:
        config = copy.deepcopy(self.config)
        config["wb_token"] = "secret"

        with self.assertRaises(ConfigValidationError):
            validate_config(config)

    def test_rejects_duplicate_campaign_ids(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {"id": 1, "name": "one", "auto_start_zero_budget": False},
            {"id": 1, "name": "duplicate", "auto_start_zero_budget": False},
        ]

        with self.assertRaises(ConfigValidationError):
            validate_config(config)

    def test_accepts_campaign_spend_share_override(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {
                "id": 1,
                "name": "one",
                "auto_start_zero_budget": True,
                "spend_share_lt_pct": 20,
            }
        ]

        self.assertIs(validate_config(config), config)

    def test_rejects_invalid_campaign_spend_share_override(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {
                "id": 1,
                "name": "one",
                "auto_start_zero_budget": True,
                "spend_share_lt_pct": 0,
            }
        ]

        with self.assertRaises(ConfigValidationError):
            validate_config(config)


if __name__ == "__main__":
    unittest.main()
