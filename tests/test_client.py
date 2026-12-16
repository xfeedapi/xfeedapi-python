from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import httpx
import pytest

from xfeedapi import (
    AsyncXFeedClient,
    AuthenticationError,
    InsufficientCreditsError,
    PaymentRequiredError,
    RateLimitError,
    ServiceUnavailableError,
    XFeedClient,
)


def _mock_response(
    status_code: int,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(status_code, json=payload, headers=headers)


def test_requires_api_key_unless_unauthenticated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XFEEDAPI_API_KEY", raising=False)
    with pytest.raises(AuthenticationError):
        XFeedClient()
    client = XFeedClient(allow_unauthenticated=True)
    client.close()


def test_sync_core_endpoints_and_meta() -> None:
    seen: list[tuple[str, dict[str, str], dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.url.path,
                dict(request.url.params),
                {k.lower(): v for k, v in request.headers.items()},
            )
        )
        if request.url.path == "/twitter/user/info":
            return _mock_response(
                200,
                {"status": "success", "msg": "success", "data": {"userName": "elonmusk"}},
                headers={
                    "X-Request-Id": "req-1",
                    "X-Cache": "HIT",
                    "X-Cache-Age": "12",
                    "X-Credits-Used": "5",
                    "X-Credits-Remaining": "9995",
                },
            )
        if request.url.path == "/twitter/user/last_tweets":
            return _mock_response(
                200,
                {
                    "status": "success",
                    "msg": "success",
                    "data": {"pin_tweet": None, "tweets": [{"id": "1", "text": "hello"}]},
                    "has_more": True,
                    "next_cursor": "xfc2.abc",
                },
            )
        if request.url.path == "/twitter/tweet/advanced_search":
            return _mock_response(
                200,
                {"status": "success", "msg": "success", "tweets": [{"id": "2", "text": "search"}]},
            )
        if request.url.path == "/twitter/tweets":
            return _mock_response(
                200,
                {"status": "success", "msg": "success", "tweets": [{"id": "1"}, {"id": "2"}]},
            )
        if request.url.path == "/twitter/tweet/replies":
            return _mock_response(200, {"status": "success", "msg": "success", "tweets": []})
        if request.url.path == "/twitter/user/followers":
            return _mock_response(
                200, {"status": "success", "msg": "success", "followers": [{"id": "9"}]}
            )
        if request.url.path == "/twitter/trends":
            return _mock_response(
                200, {"status": "success", "msg": "success", "trends": [{"name": "#AI"}]}
            )
        if request.url.path == "/twitter/list/tweets":
            return _mock_response(
                200, {"status": "success", "msg": "success", "tweets": [{"id": "3"}]}
            )
        return _mock_response(404, {"status": "error", "code": "not_found", "msg": "not found"})

    transport = httpx.MockTransport(handler)
    with XFeedClient("xf_test_123", transport=transport) as client:
        profile = client.get_user_info("@elonmusk")
        assert profile["data"]["userName"] == "elonmusk"
        assert client.last_response_meta is not None
        assert client.last_response_meta.cache_status == "HIT"
        assert client.last_response_meta.credits_used == 5
        assert client.last_response_meta.credits_remaining == 9995

        last = client.get_user_last_tweets("elonmusk", include_replies=False, fresh=True)
        assert last["next_cursor"] == "xfc2.abc"

        search = client.advanced_search("from:openai", query_type="Latest", page_size=20)
        assert len(search["tweets"]) == 1

        batch = client.get_tweets_by_ids(["1", "2"])
        assert len(batch["tweets"]) == 2

        replies = client.get_tweet_replies("1", query_type="Recency")
        assert replies["tweets"] == []

        followers = client.get_user_followers("elonmusk", page_size=50)
        assert len(followers["followers"]) == 1

        trends = client.get_trends("news")
        assert trends["trends"][0]["name"] == "#AI"

        list_tweets = client.get_list_tweets("12345")
        assert len(list_tweets["tweets"]) == 1

    assert seen[0][2]["authorization"] == "Bearer xf_test_123"
    assert seen[1][1]["includeReplies"] == "false"
    assert seen[1][1]["fresh"] == "true"


def test_api_key_header_and_error_types() -> None:
    challenge = base64.b64encode(
        json.dumps({"x402Version": 2, "network": "eip155:8453", "amount": "3000"}).encode("utf-8")
    ).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/twitter/trends":
            if request.headers.get("payment-signature") == "sig_paid":
                return _mock_response(
                    200,
                    {"status": "success", "msg": "success", "trends": []},
                    headers={"X-X402-Settled": "true", "X-X402-Charged-Usd": "0.0030"},
                )
            return _mock_response(
                402,
                {"status": "error", "code": "payment_required", "msg": "Payment required"},
                headers={"PAYMENT-REQUIRED": challenge},
            )
        if request.url.path == "/twitter/user/info":
            return _mock_response(
                402,
                {"status": "error", "code": "insufficient_credits", "msg": "Out of credits"},
            )
        if request.url.path == "/twitter/tweet/advanced_search":
            return _mock_response(
                429,
                {"status": "error", "code": "rate_limit_exceeded", "msg": "Slow down"},
                headers={"Retry-After": "9"},
            )
        return _mock_response(
            503, {"status": "error", "code": "service_unavailable", "msg": "Upstream busy"}
        )

    with XFeedClient(
        "xf_key", auth_header="x-api-key", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(InsufficientCreditsError):
            client.get_user_info("elonmusk")
        with pytest.raises(RateLimitError) as rate_exc:
            client.advanced_search("ai")
        assert rate_exc.value.retry_after == 9
        with pytest.raises(ServiceUnavailableError):
            client.get_tweet_detail("123")

    with XFeedClient(
        allow_unauthenticated=True, transport=httpx.MockTransport(handler)
    ) as x402_client:
        with pytest.raises(PaymentRequiredError) as x402_exc:
            x402_client.get_trends()
        assert x402_exc.value.payment_required is not None
        assert x402_exc.value.payment_required["network"] == "eip155:8453"

        ok = x402_client.get_trends(payment_signature="sig_paid")
        assert ok["status"] == "success"
        assert x402_client.last_response_meta is not None
        assert x402_client.last_response_meta.x402_settled is True


def test_async_client() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/twitter/user/info":
            return _mock_response(
                200, {"status": "success", "msg": "success", "data": {"userName": "openai"}}
            )
        return _mock_response(
            200, {"status": "success", "msg": "success", "tweets": [{"id": "99"}]}
        )

    async def run() -> None:
        async with AsyncXFeedClient(
            "xf_async", transport=httpx.MockTransport(handler)
        ) as client:
            user = await client.get_user_info("openai")
            assert user["data"]["userName"] == "openai"
            search = await client.advanced_search("gpt")
            assert search["tweets"][0]["id"] == "99"

    asyncio.run(run())
