"""Reader of public product pages of store.softline.ru. See README.md in this folder."""
from app.pages.compare import compare_with_feed
from app.pages.models import Fact, ProductPage, Snippet
from app.pages.reader import ProductPages, check_url, is_allowed_url

__all__ = ["ProductPages", "ProductPage", "Fact", "Snippet", "compare_with_feed", "check_url", "is_allowed_url"]
