"""Collector registry: source name -> callable(conn, keywords) -> n_items."""


class Skip(Exception):
    """Raised by a collector that has nothing to do this run (e.g. already done for the quota day)."""


from . import google_trends, instagram, news, wikipedia, youtube

COLLECTORS = {
    "google_trending": google_trends.collect_trending,
    "news": news.collect,
    "youtube_popular": youtube.collect_popular,
    "wikipedia": wikipedia.collect,
    "youtube_search": youtube.collect_search,
    "google_trends": google_trends.collect,
    "instagram": instagram.collect,
}

# errors that mean "not configured" rather than "failed"
SKIP_ERRORS = (youtube.MissingKey,)
