# snippet:start custom_http_client option.httpClient
"""Inject an httpx2 client; the SDK still sets the URL, timeouts and no redirects."""

import httpx2
from alsoasked import AlsoAskedClient

with httpx2.Client() as http_client, AlsoAskedClient.from_env(http_client=http_client) as client:
    account = client.get_account()
    print(f"Credits: {account.credits}")
# snippet:end
