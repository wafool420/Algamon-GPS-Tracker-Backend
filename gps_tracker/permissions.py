from functools import wraps

from django.http import JsonResponse
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed

from .models import UserProfile


def approved_user_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        try:
            result = TokenAuthentication().authenticate(request)
        except AuthenticationFailed:
            result = None

        if result is None:
            return JsonResponse({
                "success": False,
                "error": "Valid authentication token required",
            }, status=401)

        user, token = result

        if not user.is_active:
            return JsonResponse({
                "success": False,
                "error": "Account disabled",
            }, status=403)

        if not user.is_superuser:
            approved = UserProfile.objects.filter(
                user=user,
                approval_status="approved",
            ).exists()

            if not approved:
                return JsonResponse({
                    "success": False,
                    "error": "Account is not approved",
                }, status=403)

        request.api_user = user
        return view_func(request, *args, **kwargs)

    return wrapper