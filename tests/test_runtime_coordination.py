import os
import unittest
from unittest.mock import patch

from wb.core.runtime_coordination import bid_initial_phase_delay_seconds


class RuntimeCoordinationTests(unittest.TestCase):
    def test_bid_phase_delay_is_off_until_read_dispatcher_is_explicitly_enabled(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bid_initial_phase_delay_seconds(), 0)

    def test_bid_phase_delay_defaults_to_ninety_seconds_when_enabled(self) -> None:
        with patch.dict(os.environ, {"WB_API_DISPATCHER_READS": "1"}, clear=True):
            self.assertEqual(bid_initial_phase_delay_seconds(), 90)

    def test_bid_phase_delay_accepts_bounded_override_and_rejects_invalid_value(self) -> None:
        with patch.dict(
            os.environ,
            {"WB_API_DISPATCHER_READS": "true", "WB_API_DISPATCHER_BID_INITIAL_DELAY_SECONDS": "120"},
            clear=True,
        ):
            self.assertEqual(bid_initial_phase_delay_seconds(), 120)
        with patch.dict(
            os.environ,
            {"WB_API_DISPATCHER_READS": "true", "WB_API_DISPATCHER_BID_INITIAL_DELAY_SECONDS": "bad"},
            clear=True,
        ):
            self.assertEqual(bid_initial_phase_delay_seconds(), 90)


if __name__ == "__main__":
    unittest.main()
