"""The smallest Django settings that serve the webhook handler in views.py."""

import os

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "example-only-not-a-secret")
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
ROOT_URLCONF = "urls"
MIDDLEWARE = ["django.middleware.csrf.CsrfViewMiddleware"]
INSTALLED_APPS: list[str] = []
# Django refuses request.body above 2,621,440 bytes by default. A depth-3 search body can be
# tens of megabytes, so raise it to the SDK's 32 MiB webhook body cap.
DATA_UPLOAD_MAX_MEMORY_SIZE = 32 * 1024 * 1024
