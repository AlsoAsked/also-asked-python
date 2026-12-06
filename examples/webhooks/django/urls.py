"""Route POST /webhooks/alsoasked to the handler."""

from django.urls import path

from views import alsoasked_webhook

urlpatterns = [path("webhooks/alsoasked", alsoasked_webhook)]
