"""Isolate each account's HTTP session. Never log third-party responses or tickets."""

import logging

import httpx


class _HideCommunityQueries(logging.Filter):
    """HTTPX logs full URLs at INFO, including some one-use login tickets."""

    role_sign_filter = True

    def filter(self, record):
        if isinstance(record.args, tuple):
            for item in record.args:
                if (
                    isinstance(item, httpx.URL)
                    and item.query
                    and item.host.endswith(
                        (
                            ".mihoyo.com",
                            ".miyoushe.com",
                            ".hypergryph.com",
                            ".skland.com",
                            ".kurobbs.com",
                            ".tajiduo.com",
                        )
                    )
                ):
                    return False
        return True


_http_logger = logging.getLogger("httpx")
if not any(getattr(f, "role_sign_filter", False) for f in _http_logger.filters):
    _http_logger.addFilter(_HideCommunityQueries())


def create_community_client(proxy=None, **kwargs):
    return httpx.AsyncClient(
        proxy=proxy, trust_env=False, follow_redirects=False, timeout=20, **kwargs
    )


def get_logger(name):
    # Upstream helpers may include raw fields in diagnostic strings.
    log = logging.getLogger("astrbot_plugin_role_sign.protocol." + name)
    log.disabled = True
    return log


def format_exception_reason(exc, *args, **kwargs):
    return type(exc).__name__
