# snippet:start get_account op.getAccount
"""Print the account's credits and plan."""

import alsoasked

with alsoasked.AlsoAskedClient.from_env() as client:
    account = client.get_account()
print(f"Plan: {account.plan_type}")
print(
    f"Credits: {account.credits} (plan {account.plan_credits}, pay as you go {account.pay_as_you_go_credits})"
)
if account.meta.rate_limit is not None:
    print(
        f"Rate limit: {account.meta.rate_limit.remaining} of {account.meta.rate_limit.limit} left"
    )
# snippet:end
