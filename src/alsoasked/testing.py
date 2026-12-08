"""Test helpers: sign a webhook body so your handler's tests can deliver it (plan section 2.11).

This is the only test helper in v1. Fake HTTP in your own tests with an httpx2 client on an
``httpx2.MockTransport``, passed as ``http_client``.
"""

import hashlib as _hashlib
import hmac as _hmac
from typing import Final as _Final

__all__ = ["SAMPLE_WEBHOOK_BODY", "sign_webhook_for_testing"]

SAMPLE_WEBHOOK_BODY: _Final[bytes] = (
    b'{"event_id":"k3N8y7xBDvJMlXgy19pzKr14jGZamoQg","event_type":"search_succeeded","envi'
    b'ronment":"live","id":"k3N8y7xBDvJMlXgY6JpzKr14jGZamoQg","language":"en","region":"gb'
    b'","latitude":51.5072,"longitude":-0.1276,"status":"success","deleted":false,"depth":'
    b'3,"cached":false,"created_at":"2026-12-01T12:00:00+00:00","updated_at":"2026-12-01T1'
    b'2:00:21+00:00","cached_at":null,"queries":[{"term":"When to plant out broad beans?",'
    b'"status":"success","language_fallback":false,"region_fallback":false,"results":[{"qu'
    b'estion":"When to plant out broad beans?","position":[1],"answer_excerpt":"An answer '
    b'to the question When to plant out broad beans?","answer_href":"https:\\/\\/example.com'
    b'\\/broad-beans\\/r1","answer_page_title":"When to plant out broad beans? - Example Gar'
    b'dening","ai_overview":true,"ai_overview_hrefs":["https:\\/\\/example.com\\/broad-beans\\'
    b'/r1","https:\\/\\/example.org\\/beans"],"ai_overview_page_titles":["When to plant out b'
    b'road beans? - Example Gardening","Beans - Example Org"],"results":[{"question":"When'
    b' can I transplant broad beans?","position":[1,1],"answer_excerpt":"An answer to the '
    b'question When can I transplant broad beans?","answer_href":"https:\\/\\/example.com\\/b'
    b'road-beans\\/r1-1","answer_page_title":"When can I transplant broad beans? - Example '
    b'Gardening","ai_overview":false,"ai_overview_hrefs":null,"ai_overview_page_titles":nu'
    b'll,"results":[{"question":"Do you get a second crop of broad beans?","position":[1,1'
    b',1],"answer_excerpt":"An answer to the question Do you get a second crop of broad be'
    b'ans?","answer_href":"https:\\/\\/example.com\\/broad-beans\\/r1-1-1","answer_page_title"'
    b':"Do you get a second crop of broad beans? - Example Gardening","ai_overview":false,'
    b'"ai_overview_hrefs":null,"ai_overview_page_titles":null,"results":[]},{"question":"W'
    b'hat not to plant with broad beans?","position":[1,1,2],"answer_excerpt":"An answer t'
    b'o the question What not to plant with broad beans?","answer_href":"https:\\/\\/example'
    b'.com\\/broad-beans\\/r1-1-2","answer_page_title":"What not to plant with broad beans? '
    b'- Example Gardening","ai_overview":false,"ai_overview_hrefs":null,"ai_overview_page_'
    b'titles":null,"results":[]}]},{"question":"Do broad beans need to be dried before pla'
    b'nting?","position":[1,2],"answer_excerpt":"An answer to the question Do broad beans '
    b'need to be dried before planting?","answer_href":"https:\\/\\/example.com\\/broad-beans'
    b'\\/r1-2","answer_page_title":"Do broad beans need to be dried before planting? - Exam'
    b'ple Gardening","ai_overview":false,"ai_overview_hrefs":null,"ai_overview_page_titles'
    b'":null,"results":[]}]},{"question":"How deep do you plant broad beans?","position":['
    b'2],"answer_excerpt":"An answer to the question How deep do you plant broad beans?","'
    b'answer_href":"https:\\/\\/example.com\\/broad-beans\\/r2","answer_page_title":"How deep '
    b'do you plant broad beans? - Example Gardening","ai_overview":false,"ai_overview_href'
    b's":null,"ai_overview_page_titles":null,"results":[{"question":"Can you plant broad b'
    b'eans too deep?","position":[2,1],"answer_excerpt":"An answer to the question Can you'
    b' plant broad beans too deep?","answer_href":"https:\\/\\/example.com\\/broad-beans\\/r2-'
    b'1","answer_page_title":"Can you plant broad beans too deep? - Example Gardening","ai'
    b'_overview":false,"ai_overview_hrefs":null,"ai_overview_page_titles":null,"results":['
    b"]}]}]}]}"
)
"""A recorded v1.1 ``search_succeeded`` body, as the web app's webhook payload produces it."""


def sign_webhook_for_testing(raw_body: bytes, signing_key: str, timestamp: int) -> dict[str, str]:
    """Return the headers AlsoAsked would send with a body, signed with a key at a time.

    Deliver the body with these headers to test a handler: a valid event, a tampered body, a
    stale timestamp and an event from the other environment.

    Args:
        raw_body: The body to sign, for example ``SAMPLE_WEBHOOK_BODY``.
        signing_key: The signing key your handler is set up with.
        timestamp: The Unix time in seconds to sign at. ``int(time.time())`` gives a current
            event; 301 seconds earlier gives a stale one.

    Returns:
        The ``x-alsoasked-signature`` and ``x-alsoasked-timestamp`` headers, with lowercase names.

    Examples:
        >>> import time
        >>> headers = sign_webhook_for_testing(SAMPLE_WEBHOOK_BODY, signing_key, int(time.time()))
        >>> sorted(headers)
        ['x-alsoasked-signature', 'x-alsoasked-timestamp']
    """
    message = raw_body + b"." + str(timestamp).encode("ascii")
    signature = _hmac.new(signing_key.encode("utf-8"), message, _hashlib.sha384).hexdigest()
    return {
        "x-alsoasked-signature": signature,
        "x-alsoasked-timestamp": str(timestamp),
    }
