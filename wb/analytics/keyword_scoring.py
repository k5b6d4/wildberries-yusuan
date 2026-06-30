"""Phase 1 compatibility export for legacy keyword scoring."""

from wb.bids.search_keyword_bid_rules import score_keywords

legacy_score_keywords = score_keywords

__all__ = ["score_keywords", "legacy_score_keywords"]
