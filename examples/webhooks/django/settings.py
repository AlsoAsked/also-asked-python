"""The smallest Django settings that serve the webhook handler in views.py."""

import os

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "example-only-not-a-secret")
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
ROOT_URLCONF = "urls"
MIDDLEWARE = ["django.middleware.csrf.CsrfViewMiddleware"]
INSTALLED_APPS: list[str] = []
# Django refuses request.body above 2,621,440 bytes by default. A search's webhook body can be
# about 250 MB (1,000 terms at depth 3), and verify_webhook() has no body cap, so allow 1 GiB.
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024 * 1024
