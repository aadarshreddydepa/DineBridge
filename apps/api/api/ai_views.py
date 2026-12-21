"""Optional, staff-only description drafting via Groq Chat Completions."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from rest_framework import serializers
from rest_framework.response import Response

from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, staff_route


class DescriptionDraftInput(serializers.Serializer):
    title = serializers.CharField(max_length=160)
    draft = serializers.CharField(max_length=800, allow_blank=True, required=False, default="")


def _response_text(payload):
    choices = payload.get("choices") or []
    return (choices[0].get("message", {}).get("content") or "").strip() if choices else ""


@staff_route(["POST"], entity="outlet", roles=MANAGERS, scope="tenant", limit=limits.AI_DRAFT)
def description_draft(request, principal, target, outlet_id):
    serializer = DescriptionDraftInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    if not settings.GROQ_API_KEY:
        raise DomainError("AI_NOT_CONFIGURED", "AI suggestions are not configured for this server.", 503)
    data = serializer.validated_data
    body = {
        "model": settings.GROQ_MODEL,
        "max_completion_tokens": 160,
        "reasoning_effort": "none",
        "messages": [
            {"role": "system", "content": (
                "Write one polished restaurant-menu description, 15 to 35 words. "
                "Use only facts provided by the staff member. Do not invent ingredients, "
                "allergens, health claims, cooking methods, or dietary claims. "
                "If details are sparse, stay concise. Return only the description."
            )},
            {"role": "user", "content": f"Dish title: {data['title']}\nStaff draft: {data['draft']}"},
        ],
    }
    api_request = Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {settings.GROQ_API_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(api_request, timeout=20) as response:
            result = json.load(response)
    except (HTTPError, URLError, TimeoutError, ValueError):
        raise DomainError("AI_UNAVAILABLE", "The AI suggestion could not be generated. Try again shortly.", 502)
    description = _response_text(result)
    if not description:
        raise DomainError("AI_EMPTY_RESPONSE", "The AI returned no description. Try again.", 502)
    return Response({"description": description[:800]})
