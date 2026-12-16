"""Exceptions for the XFeedAPI Python SDK."""

from __future__ import annotations

from typing import Any


class XFeedError(Exception):
    """Base exception for all errors raised by the XFeedAPI SDK."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
        retry_after: int | None = None,
        credits_used: int | None = None,
        credits_remaining: int | None = None,
        payment_required: dict[str, Any] | None = None,
        payment_required_header: str | None = None,
        response_body: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
        self.retry_after = retry_after
        self.credits_used = credits_used
        self.credits_remaining = credits_remaining
        self.payment_required = payment_required
        self.payment_required_header = payment_required_header
        self.response_body = response_body


class APIError(XFeedError):
    """Raised when XFeedAPI returns an HTTP error status."""


class AuthenticationError(APIError):
    """Raised when the API key is missing or invalid (HTTP 401)."""


class PaymentRequiredError(APIError):
    """Raised on HTTP 402 (insufficient credits or x402 PAYMENT-REQUIRED challenge)."""


class InsufficientCreditsError(PaymentRequiredError):
    """Raised when account credits are insufficient for the requested call."""


class ForbiddenError(APIError):
    """Raised when account or trial access is restricted (HTTP 403)."""


class NotFoundError(APIError):
    """Raised when an endpoint or resource is not found (HTTP 404)."""


class RateLimitError(APIError):
    """Raised when QPS or concurrency limits are exceeded (HTTP 429)."""


class ServiceUnavailableError(APIError):
    """Raised when upstream data service is temporarily unavailable (HTTP 503)."""
