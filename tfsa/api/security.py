"""Keeps other websites away from the API.

There is no sign-in, so any page open in the same browser could try to call the API. Every
request must therefore be addressed to this computer and come from the app's own pages.
"""

from urllib.parse import urlsplit

from starlette.requests import Request

LOCAL_NAMES = frozenset({"127.0.0.1", "localhost"})


def refusal(request: Request) -> str | None:
    """Explain why a request must be refused, or return None if it is fine."""
    host = request.headers.get("host", "")
    try:
        name = urlsplit(f"//{host}").hostname
    except ValueError:
        name = None
    # A hostile site can point its own domain name at 127.0.0.1, so check the name used.
    if name not in LOCAL_NAMES:
        return "This app can only be opened as localhost or 127.0.0.1."

    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{host}":
        return "Requests from other websites are not allowed."
    # Browsers add this header themselves, and pages cannot change it.
    if request.headers.get("sec-fetch-site", "none") not in ("none", "same-origin"):
        return "Requests from other websites are not allowed."
    return None


HEADERS = {
    # Pages can only load and contact this app, so nothing can send the user's data away.
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-store",  # Do not leave financial data in the browser's cache.
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
