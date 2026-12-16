"""Sync and async HTTP clients for XFeedAPI."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

import httpx

from .exceptions import (
    APIError,
    AuthenticationError,
    ForbiddenError,
    InsufficientCreditsError,
    NotFoundError,
    PaymentRequiredError,
    RateLimitError,
    ServiceUnavailableError,
)

DEFAULT_BASE_URL = "https://api.xfeedapi.com"
DEFAULT_TIMEOUT = 30.0
SDK_USER_AGENT = "xfeedapi-python/0.1.0"

AuthHeaderMode = Literal["bearer", "x-api-key"]


@dataclass(frozen=True)
class ResponseMeta:
    """Gateway response headers parsed from an XFeedAPI HTTP response."""

    request_id: str | None = None
    cache_status: str | None = None
    cache_age_seconds: int | None = None
    credits_used: int | None = None
    credits_remaining: int | None = None
    retry_after: int | None = None
    rate_limit_limit: int | None = None
    rate_limit_remaining: int | None = None
    rate_limit_reset: int | None = None
    x402_settled: bool = False
    x402_charged_usd: str | None = None
    x402_tx_hash: str | None = None
    payment_response: str | None = None


def _parse_int_header(headers: httpx.Headers, name: str) -> int | None:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def _parse_response_meta(headers: httpx.Headers) -> ResponseMeta:
    retry_after = _parse_int_header(headers, "retry-after")
    if retry_after is not None and retry_after < 0:
        retry_after = None
    settled_raw = (headers.get("x-x402-settled") or "").strip().lower()
    return ResponseMeta(
        request_id=headers.get("x-request-id"),
        cache_status=headers.get("x-cache"),
        cache_age_seconds=_parse_int_header(headers, "x-cache-age"),
        credits_used=_parse_int_header(headers, "x-credits-used"),
        credits_remaining=_parse_int_header(headers, "x-credits-remaining"),
        retry_after=retry_after,
        rate_limit_limit=_parse_int_header(headers, "x-ratelimit-limit"),
        rate_limit_remaining=_parse_int_header(headers, "x-ratelimit-remaining"),
        rate_limit_reset=_parse_int_header(headers, "x-ratelimit-reset"),
        x402_settled=settled_raw == "true",
        x402_charged_usd=headers.get("x-x402-charged-usd"),
        x402_tx_hash=headers.get("x-x402-tx-hash"),
        payment_response=headers.get("payment-response") or headers.get("x-payment-response"),
    )


def decode_payment_required(header_value: str | None) -> dict[str, Any] | None:
    """Decode a base64 JSON x402 PAYMENT-REQUIRED header."""
    if not header_value or not header_value.strip():
        return None
    raw = header_value.strip()
    padding = "=" * (-len(raw) % 4)
    try:
        decoded = base64.b64decode(raw + padding)
        parsed = json.loads(decoded.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def _build_api_exception(response: httpx.Response, meta: ResponseMeta) -> APIError:
    status_code = response.status_code
    parsed_body: dict[str, Any] | None = None
    try:
        payload = response.json()
        if isinstance(payload, dict):
            parsed_body = payload
    except ValueError:
        parsed_body = None

    code: str | None = None
    message = f"XFeedAPI returned HTTP {status_code}."
    if parsed_body is not None:
        raw_code = parsed_body.get("code")
        if isinstance(raw_code, str) and raw_code.strip():
            code = raw_code.strip()
        raw_msg = parsed_body.get("msg") or parsed_body.get("message")
        if isinstance(raw_msg, str) and raw_msg.strip():
            message = raw_msg.strip()
        elif isinstance(parsed_body.get("error"), dict):
            err = parsed_body["error"]
            if isinstance(err.get("code"), str):
                code = err["code"]
            if isinstance(err.get("message"), str) and err["message"].strip():
                message = err["message"].strip()
    else:
        text = response.text.strip()
        if text:
            message = f"XFeedAPI returned HTTP {status_code}: {text[:200]}"

    pr_header = response.headers.get("payment-required")
    pr_decoded = decode_payment_required(pr_header)

    kwargs: dict[str, Any] = {
        "status_code": status_code,
        "code": code,
        "request_id": meta.request_id,
        "retry_after": meta.retry_after,
        "credits_used": meta.credits_used,
        "credits_remaining": meta.credits_remaining,
        "payment_required": pr_decoded,
        "payment_required_header": pr_header,
        "response_body": parsed_body,
    }

    if status_code == 401:
        return AuthenticationError(message, **kwargs)
    if status_code == 402:
        if code in {"insufficient_credits", "credits_exhausted"}:
            return InsufficientCreditsError(message, **kwargs)
        return PaymentRequiredError(message, **kwargs)
    if status_code == 403:
        return ForbiddenError(message, **kwargs)
    if status_code == 404:
        return NotFoundError(message, **kwargs)
    if status_code == 429:
        return RateLimitError(message, **kwargs)
    if status_code == 503:
        return ServiceUnavailableError(message, **kwargs)
    return APIError(message, **kwargs)


def _decode_json_response(
    response: httpx.Response,
) -> tuple[dict[str, Any], ResponseMeta]:
    meta = _parse_response_meta(response.headers)
    if response.status_code >= 400:
        raise _build_api_exception(response, meta)
    try:
        data = response.json()
    except ValueError as exc:
        raise APIError(
            f"XFeedAPI returned invalid JSON (HTTP {response.status_code}).",
            status_code=response.status_code,
            request_id=meta.request_id,
        ) from exc
    if not isinstance(data, dict):
        raise APIError(
            f"Unexpected response type from XFeedAPI: expected JSON object, got {type(data).__name__}.",
            status_code=response.status_code,
            request_id=meta.request_id,
        )
    return data, meta


def _require_non_empty(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    return cleaned


def _clean_handle(value: str, field_name: str = "user_name") -> str:
    return _require_non_empty(value, field_name).lstrip("@")


def _normalize_id_list(values: str | Sequence[str], field_name: str) -> str:
    if isinstance(values, str):
        return _require_non_empty(values, field_name)
    cleaned = [str(item).strip() for item in values if str(item).strip()]
    if not cleaned:
        raise ValueError(f"{field_name} must contain at least one ID.")
    return ",".join(cleaned)


def _add_user_identity(
    params: dict[str, str],
    user_name: str | None,
    user_id: str | None,
) -> None:
    if not user_name and not user_id:
        raise ValueError("Provide either user_name or user_id.")
    if user_name:
        params["userName"] = _clean_handle(user_name, "user_name")
    if user_id:
        params["userId"] = _require_non_empty(user_id, "user_id")


def _apply_common_params(
    params: dict[str, str],
    *,
    include_replies: bool | None = None,
    since_time: int | None = None,
    until_time: int | None = None,
    page_size: int | None = None,
    cursor: str | None = None,
    fresh: bool | None = None,
) -> dict[str, str]:
    if include_replies is not None:
        params["includeReplies"] = "true" if include_replies else "false"
    if since_time is not None:
        params["sinceTime"] = str(since_time)
    if until_time is not None:
        params["untilTime"] = str(until_time)
    if page_size is not None:
        params["pageSize"] = str(page_size)
    if cursor is not None and cursor.strip():
        params["cursor"] = cursor.strip()
    if fresh:
        params["fresh"] = "true"
    return params


class _BaseXFeedClient:
    """Shared configuration and request builders for sync and async XFeedAPI clients."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float | httpx.Timeout | None = DEFAULT_TIMEOUT,
        auth_header: AuthHeaderMode = "bearer",
        payment_signature: str | None = None,
        allow_unauthenticated: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        resolved_key = (
            api_key if api_key is not None else os.environ.get("XFEEDAPI_API_KEY", "")
        ).strip()
        resolved_sig = payment_signature.strip() if payment_signature else None

        if not resolved_key and not resolved_sig and not allow_unauthenticated:
            raise AuthenticationError(
                "Missing XFeedAPI key. Pass api_key=... or set XFEEDAPI_API_KEY "
                "(or set allow_unauthenticated=True for x402 pay-per-request probes)."
            )

        cleaned_base = base_url.strip().rstrip("/")
        if not cleaned_base:
            raise ValueError("base_url must not be empty.")
        if auth_header not in ("bearer", "x-api-key"):
            raise ValueError("auth_header must be 'bearer' or 'x-api-key'.")

        self._api_key = resolved_key or None
        self._base_url = cleaned_base
        self._timeout = timeout
        self._last_meta: ResponseMeta | None = None

        merged_headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": SDK_USER_AGENT,
        }
        if self._api_key:
            if auth_header == "x-api-key":
                merged_headers["X-API-Key"] = self._api_key
            else:
                merged_headers["Authorization"] = f"Bearer {self._api_key}"
        if resolved_sig:
            merged_headers["PAYMENT-SIGNATURE"] = resolved_sig
        if headers:
            merged_headers.update(headers)
        self._headers = merged_headers

    @property
    def base_url(self) -> str:
        """Configured XFeedAPI gateway base URL without trailing slash."""
        return self._base_url

    @property
    def last_response_meta(self) -> ResponseMeta | None:
        """Header metadata from the most recent successful or failed HTTP response."""
        return self._last_meta

    @staticmethod
    def _build_extra_headers(
        payment_signature: str | None,
        headers: Mapping[str, str] | None,
    ) -> dict[str, str] | None:
        extra: dict[str, str] = {}
        if payment_signature and payment_signature.strip():
            extra["PAYMENT-SIGNATURE"] = payment_signature.strip()
        if headers:
            extra.update(headers)
        return extra or None


class XFeedClient(_BaseXFeedClient):
    """Synchronous client for XFeedAPI."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float | httpx.Timeout | None = DEFAULT_TIMEOUT,
        auth_header: AuthHeaderMode = "bearer",
        payment_signature: str | None = None,
        allow_unauthenticated: bool = False,
        headers: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            api_key,
            base_url=base_url,
            timeout=timeout,
            auth_header=auth_header,
            payment_signature=payment_signature,
            allow_unauthenticated=allow_unauthenticated,
            headers=headers,
        )
        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            self._client = httpx.Client(
                base_url=self._base_url,
                headers=self._headers,
                timeout=self._timeout,
                transport=transport,
            )
            self._owns_client = True

    def __enter__(self) -> XFeedClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def request(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Execute a GET request against any /twitter/* or /v1/* XFeedAPI path."""
        clean_path = "/" + path.strip().lstrip("/")
        extra = self._build_extra_headers(payment_signature, headers)
        req_headers = (
            {**self._headers, **extra}
            if not self._owns_client and extra
            else self._headers
            if not self._owns_client
            else extra
        )
        url = clean_path if self._owns_client else f"{self._base_url}{clean_path}"
        response = self._client.request(
            "GET",
            url,
            params=params,
            headers=req_headers,
        )
        self._last_meta = _parse_response_meta(response.headers)
        data, meta = _decode_json_response(response)
        self._last_meta = meta
        return data

    # --- Users ---

    def get_user_info(
        self, user_name: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        """Fetch public X profile metadata by handle (/twitter/user/info)."""
        params = _apply_common_params({"userName": _clean_handle(user_name)}, fresh=fresh)
        return self.request("/twitter/user/info", params=params, payment_signature=payment_signature)

    def get_user_info_by_id(
        self, user_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        """Fetch public X profile metadata by numeric user ID (/twitter/user/info_by_id)."""
        params = _apply_common_params(
            {"userId": _require_non_empty(user_id, "user_id")}, fresh=fresh
        )
        return self.request(
            "/twitter/user/info_by_id", params=params, payment_signature=payment_signature
        )

    def get_users_by_ids(
        self,
        user_ids: str | Sequence[str],
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Batch fetch up to 100 user profiles by ID (/twitter/user/batch_info_by_ids)."""
        params = _apply_common_params(
            {"userIds": _normalize_id_list(user_ids, "user_ids")}, fresh=fresh
        )
        return self.request(
            "/twitter/user/batch_info_by_ids", params=params, payment_signature=payment_signature
        )

    def get_user_about(
        self, user_name: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        """Retrieve extended account provenance metadata (/twitter/user_about)."""
        params = _apply_common_params({"userName": _clean_handle(user_name)}, fresh=fresh)
        return self.request("/twitter/user_about", params=params, payment_signature=payment_signature)

    def get_user_last_tweets(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Return pinned tweet and recent posts for a user (/twitter/user/last_tweets)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params,
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/user/last_tweets", params=params, payment_signature=payment_signature
        )

    def get_user_timeline(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Return a flat tweets array for a user timeline (/twitter/user/tweet_timeline)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params,
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/user/tweet_timeline", params=params, payment_signature=payment_signature
        )

    def get_user_tweets(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch chronological posts excluding replies (/twitter/user/tweets)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/user/tweets", params=params, payment_signature=payment_signature
        )

    def get_user_tweets_and_replies(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch posts and replies authored by a user (/twitter/user/tweets_and_replies)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/user/tweets_and_replies", params=params, payment_signature=payment_signature
        )

    def get_user_media(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch media posts from a user timeline (/twitter/user/media)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/user/media", params=params, payment_signature=payment_signature
        )

    def get_user_highlights(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch highlighted posts from a user profile (/twitter/user/highlights)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/user/highlights", params=params, payment_signature=payment_signature
        )

    def get_user_followers(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List accounts following the target user (/twitter/user/followers)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(params, page_size=page_size, cursor=cursor, fresh=fresh)
        return self.request(
            "/twitter/user/followers", params=params, payment_signature=payment_signature
        )

    def get_user_followings(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List accounts followed by the target user (/twitter/user/followings)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(params, page_size=page_size, cursor=cursor, fresh=fresh)
        return self.request(
            "/twitter/user/followings", params=params, payment_signature=payment_signature
        )

    def get_verified_followers(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List Blue-verified followers of the target user (/twitter/user/verifiedFollowers)."""
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(params, page_size=page_size, cursor=cursor, fresh=fresh)
        return self.request(
            "/twitter/user/verifiedFollowers", params=params, payment_signature=payment_signature
        )

    def get_user_mentions(
        self,
        user_name: str,
        *,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Search recent posts mentioning a handle (/twitter/user/mentions)."""
        params = _apply_common_params(
            {"userName": _clean_handle(user_name)},
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/user/mentions", params=params, payment_signature=payment_signature
        )

    def search_users(
        self,
        query: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Search public X accounts by keyword (/twitter/user/search)."""
        params = _apply_common_params(
            {"query": _require_non_empty(query, "query")}, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/user/search", params=params, payment_signature=payment_signature
        )

    # --- Tweets & Search ---

    def get_tweets_by_ids(
        self,
        tweet_ids: str | Sequence[str],
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Batch hydrate up to 50 tweet objects by ID (/twitter/tweets)."""
        params = _apply_common_params(
            {"tweet_ids": _normalize_id_list(tweet_ids, "tweet_ids")}, fresh=fresh
        )
        return self.request("/twitter/tweets", params=params, payment_signature=payment_signature)

    def get_tweet_detail(
        self, tweet_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        """Fetch full engagement metrics and author object for a single tweet (/twitter/tweet/detail)."""
        params = _apply_common_params(
            {"id": _require_non_empty(tweet_id, "tweet_id")}, fresh=fresh
        )
        return self.request(
            "/twitter/tweet/detail", params=params, payment_signature=payment_signature
        )

    def advanced_search(
        self,
        query: str,
        *,
        query_type: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Execute X advanced search syntax queries (/twitter/tweet/advanced_search)."""
        params: dict[str, str] = {"query": _require_non_empty(query, "query")}
        if query_type is not None and query_type.strip():
            params["queryType"] = query_type.strip()
        _apply_common_params(
            params,
            since_time=since_time,
            until_time=until_time,
            page_size=page_size,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/tweet/advanced_search", params=params, payment_signature=payment_signature
        )

    def get_tweet_replies(
        self,
        tweet_id: str,
        *,
        query_type: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch direct replies to a focal tweet (/twitter/tweet/replies)."""
        params: dict[str, str] = {"tweetId": _require_non_empty(tweet_id, "tweet_id")}
        if query_type is not None and query_type.strip():
            params["queryType"] = query_type.strip()
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/tweet/replies", params=params, payment_signature=payment_signature
        )

    def get_tweet_thread_context(
        self,
        tweet_id: str,
        *,
        ranking_mode: str | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch surrounding conversation thread context (/twitter/tweet/thread_context)."""
        params: dict[str, str] = {"tweetId": _require_non_empty(tweet_id, "tweet_id")}
        if ranking_mode is not None and ranking_mode.strip():
            params["rankingMode"] = ranking_mode.strip()
        _apply_common_params(params, cursor=cursor, fresh=fresh)
        return self.request(
            "/twitter/tweet/thread_context", params=params, payment_signature=payment_signature
        )

    def get_tweet_quotes(
        self,
        tweet_id: str,
        *,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Search quote tweets referencing a tweet ID (/twitter/tweet/quotes)."""
        params: dict[str, str] = {"tweetId": _require_non_empty(tweet_id, "tweet_id")}
        _apply_common_params(
            params,
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/tweet/quotes", params=params, payment_signature=payment_signature
        )

    def get_tweet_retweeters(
        self,
        tweet_id: str,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List public accounts that reposted a tweet (/twitter/tweet/retweeters)."""
        params = _apply_common_params(
            {"tweetId": _require_non_empty(tweet_id, "tweet_id")},
            page_size=page_size,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/tweet/retweeters", params=params, payment_signature=payment_signature
        )

    # --- Lists, Communities, Trends, Spaces ---

    def get_list_info(
        self, list_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        """Fetch X List metadata (/twitter/list/info)."""
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")}, fresh=fresh
        )
        return self.request("/twitter/list/info", params=params, payment_signature=payment_signature)

    def get_list_tweets(
        self,
        list_id: str,
        *,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch recent posts from members of an X List (/twitter/list/tweets)."""
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")},
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/list/tweets", params=params, payment_signature=payment_signature
        )

    def get_list_members(
        self,
        list_id: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List accounts in an X List (/twitter/list/members)."""
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")}, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/list/members", params=params, payment_signature=payment_signature
        )

    def get_list_followers(
        self,
        list_id: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List subscribers of an X List (/twitter/list/followers)."""
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")}, cursor=cursor, fresh=fresh
        )
        return self.request(
            "/twitter/list/followers", params=params, payment_signature=payment_signature
        )

    def get_community_info(
        self,
        community_id: str,
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch public X Community metadata (/twitter/community/info)."""
        params = _apply_common_params(
            {"community_id": _require_non_empty(community_id, "community_id")}, fresh=fresh
        )
        return self.request(
            "/twitter/community/info", params=params, payment_signature=payment_signature
        )

    def get_community_tweets(
        self,
        community_id: str,
        *,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch recent posts in an X Community (/twitter/community/tweets)."""
        params = _apply_common_params(
            {"community_id": _require_non_empty(community_id, "community_id")},
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/community/tweets", params=params, payment_signature=payment_signature
        )

    def get_community_members(
        self,
        community_id: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """List public members of an X Community (/twitter/community/members)."""
        params = _apply_common_params(
            {"community_id": _require_non_empty(community_id, "community_id")},
            cursor=cursor,
            fresh=fresh,
        )
        return self.request(
            "/twitter/community/members", params=params, payment_signature=payment_signature
        )

    def get_trends(
        self,
        tab: str | None = None,
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Fetch current trending topics (/twitter/trends)."""
        params: dict[str, str] = {}
        if tab is not None and tab.strip():
            params["tab"] = tab.strip()
        _apply_common_params(params, fresh=fresh)
        return self.request("/twitter/trends", params=params, payment_signature=payment_signature)

    def get_space_detail(
        self, space_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        """Retrieve X audio Space metadata (/twitter/spaces/detail)."""
        params = _apply_common_params(
            {"space_id": _require_non_empty(space_id, "space_id")}, fresh=fresh
        )
        return self.request(
            "/twitter/spaces/detail", params=params, payment_signature=payment_signature
        )


class AsyncXFeedClient(_BaseXFeedClient):
    """Asynchronous client for XFeedAPI."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float | httpx.Timeout | None = DEFAULT_TIMEOUT,
        auth_header: AuthHeaderMode = "bearer",
        payment_signature: str | None = None,
        allow_unauthenticated: bool = False,
        headers: Mapping[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            api_key,
            base_url=base_url,
            timeout=timeout,
            auth_header=auth_header,
            payment_signature=payment_signature,
            allow_unauthenticated=allow_unauthenticated,
            headers=headers,
        )
        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers=self._headers,
                timeout=self._timeout,
                transport=transport,
            )
            self._owns_client = True

    async def __aenter__(self) -> AsyncXFeedClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying async HTTP client if owned by this instance."""
        if self._owns_client:
            await self._client.aclose()

    async def request(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        """Execute an async GET request against any /twitter/* or /v1/* XFeedAPI path."""
        clean_path = "/" + path.strip().lstrip("/")
        extra = self._build_extra_headers(payment_signature, headers)
        req_headers = (
            {**self._headers, **extra}
            if not self._owns_client and extra
            else self._headers
            if not self._owns_client
            else extra
        )
        url = clean_path if self._owns_client else f"{self._base_url}{clean_path}"
        response = await self._client.request(
            "GET",
            url,
            params=params,
            headers=req_headers,
        )
        self._last_meta = _parse_response_meta(response.headers)
        data, meta = _decode_json_response(response)
        self._last_meta = meta
        return data

    async def get_user_info(
        self, user_name: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        params = _apply_common_params({"userName": _clean_handle(user_name)}, fresh=fresh)
        return await self.request(
            "/twitter/user/info", params=params, payment_signature=payment_signature
        )

    async def get_user_info_by_id(
        self, user_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"userId": _require_non_empty(user_id, "user_id")}, fresh=fresh
        )
        return await self.request(
            "/twitter/user/info_by_id", params=params, payment_signature=payment_signature
        )

    async def get_users_by_ids(
        self,
        user_ids: str | Sequence[str],
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"userIds": _normalize_id_list(user_ids, "user_ids")}, fresh=fresh
        )
        return await self.request(
            "/twitter/user/batch_info_by_ids", params=params, payment_signature=payment_signature
        )

    async def get_user_about(
        self, user_name: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        params = _apply_common_params({"userName": _clean_handle(user_name)}, fresh=fresh)
        return await self.request(
            "/twitter/user_about", params=params, payment_signature=payment_signature
        )

    async def get_user_last_tweets(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params,
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/user/last_tweets", params=params, payment_signature=payment_signature
        )

    async def get_user_timeline(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params,
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/user/tweet_timeline", params=params, payment_signature=payment_signature
        )

    async def get_user_tweets(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/user/tweets", params=params, payment_signature=payment_signature
        )

    async def get_user_tweets_and_replies(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/user/tweets_and_replies", params=params, payment_signature=payment_signature
        )

    async def get_user_media(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/user/media", params=params, payment_signature=payment_signature
        )

    async def get_user_highlights(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/user/highlights", params=params, payment_signature=payment_signature
        )

    async def get_user_followers(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(params, page_size=page_size, cursor=cursor, fresh=fresh)
        return await self.request(
            "/twitter/user/followers", params=params, payment_signature=payment_signature
        )

    async def get_user_followings(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(params, page_size=page_size, cursor=cursor, fresh=fresh)
        return await self.request(
            "/twitter/user/followings", params=params, payment_signature=payment_signature
        )

    async def get_verified_followers(
        self,
        user_name: str | None = None,
        *,
        user_id: str | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        _add_user_identity(params, user_name, user_id)
        _apply_common_params(params, page_size=page_size, cursor=cursor, fresh=fresh)
        return await self.request(
            "/twitter/user/verifiedFollowers", params=params, payment_signature=payment_signature
        )

    async def get_user_mentions(
        self,
        user_name: str,
        *,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"userName": _clean_handle(user_name)},
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/user/mentions", params=params, payment_signature=payment_signature
        )

    async def search_users(
        self,
        query: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"query": _require_non_empty(query, "query")}, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/user/search", params=params, payment_signature=payment_signature
        )

    async def get_tweets_by_ids(
        self,
        tweet_ids: str | Sequence[str],
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"tweet_ids": _normalize_id_list(tweet_ids, "tweet_ids")}, fresh=fresh
        )
        return await self.request(
            "/twitter/tweets", params=params, payment_signature=payment_signature
        )

    async def get_tweet_detail(
        self, tweet_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"id": _require_non_empty(tweet_id, "tweet_id")}, fresh=fresh
        )
        return await self.request(
            "/twitter/tweet/detail", params=params, payment_signature=payment_signature
        )

    async def advanced_search(
        self,
        query: str,
        *,
        query_type: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"query": _require_non_empty(query, "query")}
        if query_type is not None and query_type.strip():
            params["queryType"] = query_type.strip()
        _apply_common_params(
            params,
            since_time=since_time,
            until_time=until_time,
            page_size=page_size,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/tweet/advanced_search", params=params, payment_signature=payment_signature
        )

    async def get_tweet_replies(
        self,
        tweet_id: str,
        *,
        query_type: str | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"tweetId": _require_non_empty(tweet_id, "tweet_id")}
        if query_type is not None and query_type.strip():
            params["queryType"] = query_type.strip()
        _apply_common_params(
            params, since_time=since_time, until_time=until_time, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/tweet/replies", params=params, payment_signature=payment_signature
        )

    async def get_tweet_thread_context(
        self,
        tweet_id: str,
        *,
        ranking_mode: str | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"tweetId": _require_non_empty(tweet_id, "tweet_id")}
        if ranking_mode is not None and ranking_mode.strip():
            params["rankingMode"] = ranking_mode.strip()
        _apply_common_params(params, cursor=cursor, fresh=fresh)
        return await self.request(
            "/twitter/tweet/thread_context", params=params, payment_signature=payment_signature
        )

    async def get_tweet_quotes(
        self,
        tweet_id: str,
        *,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"tweetId": _require_non_empty(tweet_id, "tweet_id")}
        _apply_common_params(
            params,
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/tweet/quotes", params=params, payment_signature=payment_signature
        )

    async def get_tweet_retweeters(
        self,
        tweet_id: str,
        *,
        page_size: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"tweetId": _require_non_empty(tweet_id, "tweet_id")},
            page_size=page_size,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/tweet/retweeters", params=params, payment_signature=payment_signature
        )

    async def get_list_info(
        self, list_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")}, fresh=fresh
        )
        return await self.request(
            "/twitter/list/info", params=params, payment_signature=payment_signature
        )

    async def get_list_tweets(
        self,
        list_id: str,
        *,
        include_replies: bool | None = None,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")},
            include_replies=include_replies,
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/list/tweets", params=params, payment_signature=payment_signature
        )

    async def get_list_members(
        self,
        list_id: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")}, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/list/members", params=params, payment_signature=payment_signature
        )

    async def get_list_followers(
        self,
        list_id: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"listId": _require_non_empty(list_id, "list_id")}, cursor=cursor, fresh=fresh
        )
        return await self.request(
            "/twitter/list/followers", params=params, payment_signature=payment_signature
        )

    async def get_community_info(
        self,
        community_id: str,
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"community_id": _require_non_empty(community_id, "community_id")}, fresh=fresh
        )
        return await self.request(
            "/twitter/community/info", params=params, payment_signature=payment_signature
        )

    async def get_community_tweets(
        self,
        community_id: str,
        *,
        since_time: int | None = None,
        until_time: int | None = None,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"community_id": _require_non_empty(community_id, "community_id")},
            since_time=since_time,
            until_time=until_time,
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/community/tweets", params=params, payment_signature=payment_signature
        )

    async def get_community_members(
        self,
        community_id: str,
        *,
        cursor: str | None = None,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"community_id": _require_non_empty(community_id, "community_id")},
            cursor=cursor,
            fresh=fresh,
        )
        return await self.request(
            "/twitter/community/members", params=params, payment_signature=payment_signature
        )

    async def get_trends(
        self,
        tab: str | None = None,
        *,
        fresh: bool | None = None,
        payment_signature: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if tab is not None and tab.strip():
            params["tab"] = tab.strip()
        _apply_common_params(params, fresh=fresh)
        return await self.request(
            "/twitter/trends", params=params, payment_signature=payment_signature
        )

    async def get_space_detail(
        self, space_id: str, *, fresh: bool | None = None, payment_signature: str | None = None
    ) -> dict[str, Any]:
        params = _apply_common_params(
            {"space_id": _require_non_empty(space_id, "space_id")}, fresh=fresh
        )
        return await self.request(
            "/twitter/spaces/detail", params=params, payment_signature=payment_signature
        )
