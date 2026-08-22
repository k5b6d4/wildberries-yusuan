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

    def test_accepts_campaign_no_order_spend_limit(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {
                "id": 1,
                "name": "one",
                "auto_start_zero_budget": True,
                "no_order_spend_limit": 1000,
            }
        ]

        self.assertIs(validate_config(config), config)

    def test_rejects_invalid_campaign_no_order_spend_limit(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {
                "id": 1,
                "name": "one",
                "auto_start_zero_budget": True,
                "no_order_spend_limit": 0,
            }
        ]

        with self.assertRaises(ConfigValidationError):
            validate_config(config)

    def test_accepts_campaign_stock_threshold_override(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {
                "id": 1,
                "name": "one",
                "auto_start_zero_budget": True,
                "stock_min": 4,
            }
        ]

        self.assertIs(validate_config(config), config)

    def test_rejects_invalid_campaign_stock_threshold_override(self) -> None:
        config = copy.deepcopy(self.config)
        config["campaigns"] = [
            {
                "id": 1,
                "name": "one",
                "auto_start_zero_budget": True,
                "stock_min": 3.5,
            }
        ]

        with self.assertRaises(ConfigValidationError):
            validate_config(config)

    def test_split_keyword_limits_must_be_configured_together(self) -> None:
        config = copy.deepcopy(self.config)
        del config["bid_automation"]["keyword_daily_safety_change_limit"]

        with self.assertRaisesRegex(ConfigValidationError, "configured together"):
            validate_config(config)

    def test_legacy_keyword_daily_limit_remains_valid_without_split_keys(self) -> None:
        config = copy.deepcopy(self.config)
        for key in (
            "keyword_daily_normal_change_limit",
            "keyword_daily_safety_change_limit",
            "keyword_daily_hard_write_limit",
        ):
            del config["bid_automation"][key]

        self.assertIs(validate_config(config), config)


if __name__ == "__main__":
    unittest.main()
