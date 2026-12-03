"""Shared secret and URL validation; errors never interpolate supplied values."""

import ipaddress
import math
import re
from http.cookiejar import CookieJar, CookiePolicy
from urllib.parse import unquote, urlsplit


class RejectAllCookiePolicy(CookiePolicy):
    netscape = True
    rfc2965 = False
    hide_cookie2 = True

    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


def no_cookie_jar():
    # Pass the jar directly to HTTPX: copying httpx.Cookies discards its policy.
    return CookieJar(policy=RejectAllCookiePolicy())


class SecretValue:
    __slots__ = ("value",)

    def __init__(self, value=""):
        if not isinstance(value, str):
            raise ValueError("invalid secret configuration")
        self.value = value

    def __bool__(self):
        return bool(self.value)

    def __repr__(self):
        return "<redacted>"

    __str__ = __repr__


def positive_seconds(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid interval") from None
    if isinstance(value, bool) or not math.isfinite(result) or not 0 < result <= 86400:
        raise ValueError("invalid interval")
    return result


def bounded_integer(value, minimum, maximum):
    try:
        if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
            raise ValueError
        result = int(value)
        if not minimum <= result <= maximum:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError("integer outside supported range") from None
    return result


def flag(value):
    if value not in ("0", "1"):
        raise ValueError("configuration flag must be 0 or 1")
    return value == "1"


def split_url(value):
    try:
        if not isinstance(value, str) or not value or len(value) > 2048:
            raise ValueError
        if any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in unquote(value)):
            raise ValueError
        url = urlsplit(value)
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or not re.fullmatch(r"[A-Za-z0-9.:-]+", url.hostname)
            or url.port is not None
            and not 1 <= url.port <= 65535
        ):
            raise ValueError
        return url
    except (TypeError, ValueError):
        raise ValueError("invalid endpoint configuration") from None


def validate_proxy(value):
    if value is None:
        return None
    url = split_url(value)
    if url.scheme not in {"http", "https"} or url.path not in {"", "/"}:
        raise ValueError("invalid proxy configuration")
    return value


def public_host(host):
    host = host.lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address.is_global and not (
            address.is_multicast
            or address.is_reserved
            or address.is_unspecified
            or address.is_loopback
            or address.is_link_local
            or address.is_private
        )
    except ValueError:
        return (
            "." in host
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) for p in host.split(".")
            )
            and not host.endswith((".localhost", ".local", ".internal", ".home", ".lan"))
            and not all(p.isdigit() or p.startswith("0x") for p in host.split("."))
            and host not in {"localhost", "localhost.localdomain", "metadata.google.internal"}
        )


def validate_endpoint(value, *, allow_private_http=False):
    url = split_url(value)
    loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if not (url.scheme == "https" and public_host(url.hostname)) and not (
        allow_private_http and loopback and url.scheme in {"http", "https"}
    ):
        raise ValueError("endpoint requires public HTTPS or explicit loopback testing")
    return value.rstrip("/")
