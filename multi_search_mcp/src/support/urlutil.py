"""URL normalization shared by result deduplication and scraper planning."""
import urllib.parse

from .url_security import http_target


def is_valid_result_url(url: object) -> bool:
    """Check one untrusted provider URL, without a network or DNS lookup.

    The stricter public-destination policy is still enforced before fetching.
    """
    if not isinstance(url, str) or not url:
        return False
    try:
        url.encode("utf-8")  # Reject unpaired surrogates before hashing/source registration.
        http_target(url)
    except ValueError:
        return False
    return True


# Exact tracking-parameter names to drop during URL normalization. Prefix
# matching applies only to utm_*. Even exact ref and source can select
# different documents (e.g. GitHub Contents API version selectors).
TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "yclid",
    "ref_src",
    # Display-only or referral markers observed on one page returned several
    # times: Sphinx search highlighting, a click id, a newsletter referral.
    "highlight", "abrmid", "featured_on",
}


def _is_tracking_param(key: str) -> bool:
    k = key.lower()
    return k.startswith("utm_") or k in TRACKING_PARAMS


def _norm_url(url: str) -> str:
    """Normalize URL for dedup: force https, lowercase host, strip trailing slash, remove UTM/tracking params."""
    try:
        parts = urllib.parse.urlparse(url.strip())
        scheme = "https" if parts.scheme in ("http", "https") else parts.scheme
        qs = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        qs = {k: v for k, v in qs.items() if not _is_tracking_param(k)}
        new_query = urllib.parse.urlencode(qs, doseq=True)
        path = parts.path.rstrip("/") or "/"
        return urllib.parse.urlunparse((scheme, parts.netloc.lower(), path, parts.params, new_query, ""))
    except Exception:
        return url
