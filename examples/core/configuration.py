"""Create a client from the environment with client options."""

# snippet:start configuration ctor.fromEnv op.getAccount
from alsoasked import AlsoAskedClient, Environment

# max_retries=0 turns the automatic retries off, for example in a test; the default is 2.
with AlsoAskedClient.from_env(environment=Environment.SANDBOX, max_retries=0) as client:
    print(f"Credits: {client.get_account().credits}")
# snippet:end
