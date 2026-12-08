# snippet:start rate_limits op.getAccount
"""Let the client wait out a short 429, then read the budget from the response headers."""

import alsoasked
from alsoasked import AlsoAskedClient

with AlsoAskedClient.from_env(max_retry_wait=60) as client:
    try:
        account = client.get_account()
    except alsoasked.RateLimitError as error:
        print(f"Rate limited; retry after {error.retry_after} seconds")
        raise
    if account.meta.rate_limit is not None:
        rate = account.meta.rate_limit
        print(f"{rate.remaining} of {rate.limit} requests left")
    print(f"Credits: {account.credits}")
# snippet:end
