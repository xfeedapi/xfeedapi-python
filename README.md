# xfeedapi

[![PyPI version](https://img.shields.io/pypi/v/xfeedapi.svg)](https://pypi.org/project/xfeedapi/)
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/xfeedapi/xfeedapi-python/blob/main/notebooks/x_feed_analysis_and_monitoring.ipynb)
[![Context7](https://img.shields.io/badge/Context7-Indexed-0ea5e9)](https://context7.com/xfeedapi/xfeedapi-python)
[![Python CI](https://github.com/xfeedapi/xfeedapi-python/actions/workflows/ci.yml/badge.svg)](https://github.com/xfeedapi/xfeedapi-python/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Official Python SDK for **[XFeedAPI](https://xfeedapi.com)** — Public X (Twitter) Data API with sync & async `httpx` clients, 1-line `twitterapi.io` drop-in compatibility, non-expiring PAYG credits ($0.120/1K timelines, $0.100/1K batch IDs, $0.250/1K search, $0.180/1K single profiles, $0.030/1K batch profiles & followers), 50% cache-hit discounts, Fair Empty `$0` protection, and accountless x402 Base USDC pay-per-request support.

- **Website & Dashboard:** https://xfeedapi.com
- **API Reference & OpenAPI 3.1:** https://xfeedapi.com/docs
- **Pricing & Credit Packs:** https://xfeedapi.com/pricing
- **x402 Base USDC Docs:** https://xfeedapi.com/docs/x402
- **Google Colab Notebook:** [notebooks/x_feed_analysis_and_monitoring.ipynb](https://colab.research.google.com/github/xfeedapi/xfeedapi-python/blob/main/notebooks/x_feed_analysis_and_monitoring.ipynb)

## Installation

```bash
pip install xfeedapi
```

Requires Python 3.9+.

## Quickstart

Create an API key (`xf_...`) at https://xfeedapi.com (includes **5,000 free trial credits**, no credit card required) and set `XFEEDAPI_API_KEY`:

```python
from xfeedapi import XFeedClient

with XFeedClient() as client:
    # 1. Public profile lookup
    profile = client.get_user_info("elonmusk")
    print(profile["data"]["name"], profile["data"]["followers"])
    print("Cache:", client.last_response_meta.cache_status, "Credits used:", client.last_response_meta.credits_used)

    # 2. Recent user tweets
    timeline = client.get_user_last_tweets("elonmusk", include_replies=False)
    for tweet in timeline["data"]["tweets"][:5]:
        print(tweet["id"], tweet["text"][:80])

    # 3. Advanced search
    search = client.advanced_search('from:openai OR "gpt-5" lang:en', query_type="Latest")
    print("Found tweets:", len(search["tweets"]), "Next cursor:", search.get("next_cursor"))
```

## Migrating from twitterapi.io (HTTP 410)

Effective December 19, 2026, `https://api.twitterapi.io` permanently returns `HTTP 410 Gone` (`service_discontinued`).

**Option A — 1-line base URL swap with existing `httpx` / `requests` code:**

```python
import os
import httpx

BASE_URL = os.getenv("TWITTER_API_BASE_URL", "https://api.xfeedapi.com")
resp = httpx.get(
    f"{BASE_URL}/twitter/user/last_tweets",
    params={"userName": "openai"},
    headers={"X-API-Key": os.environ["XFEEDAPI_API_KEY"]},
    timeout=30,
)
resp.raise_for_status()
data = resp.json()
```

**Option B — Sync / Async `xfeedapi` client:**

```python
from xfeedapi import XFeedClient

with XFeedClient() as client:  # reads XFEEDAPI_API_KEY
    timeline = client.get_user_last_tweets("openai", include_replies=False)
```

- **Scope:** 37 compatible public read-only `/twitter/*` routes across 24 actions. Posting/writes, account login/cookies, DMs, `/oapi/my/info`, `/twitter/article`, and WebSocket/Webhook streams fall outside XFeedAPI scope (use Official X API v2 for write/DM workloads).
- **Billing & Trial:** `5,000` free trial credits (14 days, no card, `0.2 QPS`, `5` search calls/day); paid `4–20 QPS` (`Starter` `$10` to `Volume` `$250`, `+20%` / `30M` credits); `+10%` first top-up bonus on `$25+` packs (cap `250,000 cr`); Whop (Card/Apple Pay), direct Alipay (CNY), NOWPayments Crypto (`+5%`), and accountless x402 Base Mainnet USDC.
- **Guides:** [n8n, Dify & MCP Migration](https://xfeedapi.com/docs/n8n-dify-twitter-api-migration) · [Agent Playbook (`/migrate.md`)](https://xfeedapi.com/migrate.md) · [Compare Alternatives (`/vs`)](https://xfeedapi.com/vs) · [Full Migration Guide](https://xfeedapi.com/docs/twitterapi-io-migration)

## Async Client & Batch Hydration

```python
import asyncio
from xfeedapi import AsyncXFeedClient


async def main() -> None:
    async with AsyncXFeedClient() as client:
        tweets, trends = await asyncio.gather(
            client.get_tweets_by_ids(["1891234567890123456"]),
            client.get_trends("trending"),
        )
        print("Hydrated:", len(tweets["tweets"]), "Trends:", len(trends["trends"]))


asyncio.run(main())
```

## Supported Methods

Every method is available on both `XFeedClient` (sync) and `AsyncXFeedClient` (async):

| Method | Endpoint | Description |
| --- | --- | --- |
| `get_user_info(user_name)` / `get_user_info_by_id(user_id)` | `/twitter/user/info`, `/twitter/user/info_by_id` | Public profile by handle or numeric ID |
| `get_users_by_ids(user_ids)` | `/twitter/user/batch_info_by_ids` | Batch up to 100 profiles per call |
| `get_user_about(user_name)` | `/twitter/user_about` | Country region, username history, verification date |
| `get_user_last_tweets(...)` / `get_user_timeline(...)` / `get_user_tweets(...)` | `/twitter/user/*` | User timelines with sticky cursor pagination |
| `get_user_tweets_and_replies(...)` / `get_user_media(...)` / `get_user_highlights(...)` | `/twitter/user/*` | Replies, media posts, and curated highlights |
| `get_user_followers(...)` / `get_user_followings(...)` / `get_verified_followers(...)` | `/twitter/user/*` | Paginated followers, followings, verified followers |
| `get_user_mentions(...)` / `search_users(...)` | `/twitter/user/mentions`, `/twitter/user/search` | Mentions and People search |
| `get_tweets_by_ids(tweet_ids)` / `get_tweet_detail(tweet_id)` | `/twitter/tweets`, `/twitter/tweet/detail` | Batch up to 50 tweets or single tweet detail |
| `advanced_search(query, ...)` | `/twitter/tweet/advanced_search` | Full X search syntax (`Latest` / `Top`) |
| `get_tweet_replies(...)` / `get_tweet_thread_context(...)` / `get_tweet_quotes(...)` / `get_tweet_retweeters(...)` | `/twitter/tweet/*` | Direct replies, conversation threads, quotes, retweeters |
| `get_list_info(...)` / `get_list_tweets(...)` / `get_list_members(...)` / `get_list_followers(...)` | `/twitter/list/*` | X List metadata, timeline, members, subscribers |
| `get_community_info(...)` / `get_community_tweets(...)` / `get_community_members(...)` | `/twitter/community/*` | X Community metadata, posts, members |
| `get_trends(tab=None)` | `/twitter/trends` | Trending topics (`trending`, `news`, `sports`, `entertainment`) |
| `get_space_detail(space_id)` | `/twitter/spaces/detail` | Audio Space metadata and participants |
| `request(path, ...)` | Any `/twitter/*` or `/v1/*` path | Low-level GET helper |

## Error Handling & x402 Base USDC

```python
from xfeedapi import (
    APIError,
    AuthenticationError,
    InsufficientCreditsError,
    PaymentRequiredError,
    RateLimitError,
    XFeedClient,
)

with XFeedClient(allow_unauthenticated=True) as client:
    try:
        client.get_trends()
    except PaymentRequiredError as exc:
        print("x402 PAYMENT-REQUIRED:", exc.payment_required)
    except AuthenticationError as exc:
        print("Invalid API key:", exc.message)
    except InsufficientCreditsError as exc:
        print("Top up credits:", exc.message)
    except RateLimitError as exc:
        print(f"Rate limited; retry after {exc.retry_after}s")
    except APIError as exc:
        print(f"API error {exc.status_code} ({exc.code}): {exc.message}")
```

## License

[MIT](LICENSE)
