"""Official Python SDK for XFeedAPI."""

from .client import (
    DEFAULT_BASE_URL,
    DEFAULT_TIMEOUT,
    AsyncXFeedClient,
    ResponseMeta,
    XFeedClient,
    decode_payment_required,
)
from .exceptions import (
    APIError,
    AuthenticationError,
    ForbiddenError,
    InsufficientCreditsError,
    NotFoundError,
    PaymentRequiredError,
    RateLimitError,
    ServiceUnavailableError,
    XFeedError,
)

__version__ = "0.1.0"

__all__ = [
    "APIError",
    "AsyncXFeedClient",
    "AuthenticationError",
    "DEFAULT_BASE_URL",
    "DEFAULT_TIMEOUT",
    "ForbiddenError",
    "InsufficientCreditsError",
    "NotFoundError",
    "PaymentRequiredError",
    "RateLimitError",
    "ResponseMeta",
    "ServiceUnavailableError",
    "XFeedClient",
    "XFeedError",
    "__version__",
    "decode_payment_required",
]
