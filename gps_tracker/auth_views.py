
import json

from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET
from rest_framework.authentication import TokenAuthentication
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed

import secrets

from django.conf import settings
from django.core import signing
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from .models import GoogleAccount

from .models import UserProfile

from django.db import IntegrityError, transaction


User = get_user_model()

REJECTED_DELETE_SALT = "algamon-rejected-delete-v1"

def rejected_delete_token(user):
    """Short-lived signed proof of a successful rejected-account login."""
    return signing.dumps(
        {"user_id": user.pk, "password_hash": user.password},
        salt=REJECTED_DELETE_SALT,
    )



def authenticated_user(request):
    """Authenticate a user through their API token."""
    try:
        result = TokenAuthentication().authenticate(request)
    except AuthenticationFailed:
        return None

    if result is None:
        return None

    user, token = result
    return user if user.is_active else None


def approved_user(request):
    user = authenticated_user(request)

    if user is None:
        return None

    if user.is_superuser:
        return user

    profile = UserProfile.objects.filter(user=user).first()
    if profile and profile.approval_status == "approved":
        return user

    return None


def is_manager(user):
    if user.is_superuser:
        return True

    return UserProfile.objects.filter(
        user=user,
        role="manager",
        approval_status="approved",
    ).exists()


@csrf_exempt
@require_POST
def register(request):
    try:
        data = json.loads(request.body)
        username = str(data["username"]).strip()
        email = str(data.get("email", "")).strip()
        password = data["password"]

        if not username or len(username) > 150:
            raise ValueError("Invalid username")

        if not isinstance(password, str):
            raise ValueError("Invalid password")

        validate_password(password)

        if User.objects.filter(username__iexact=username).exists():
            return JsonResponse({
                "success": False,
                "error": "Username already exists",
            }, status=400)

        with transaction.atomic():
            user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                is_active=True,
                is_staff=False,
                is_superuser=False,
            )

            UserProfile.objects.create(
                user=user,
                role="user",
                approval_status="pending",
            )

        return JsonResponse({
            "success": True,
            "message": "Registration submitted for approval",
            "status": "pending",
        }, status=201)

    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        return JsonResponse({
            "success": False,
            "error": str(error),
        }, status=400)
    except ValidationError as error:
        return JsonResponse({
            "success": False,
            "error": error.messages,
        }, status=400)


@csrf_exempt
@require_POST
def login(request):
    try:
        data = json.loads(request.body)
        username = data.get("username", "")
        password = data.get("password", "")

        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError("Invalid credentials")

    except (ValueError, TypeError, json.JSONDecodeError) as error:
        return JsonResponse({
            "success": False,
            "error": str(error),
        }, status=400)

    user = authenticate(
        request,
        username=username,
        password=password,
    )

    if user is None:
        return JsonResponse({
            "success": False,
            "error": "Invalid username or password",
        }, status=401)

    if not user.is_superuser:
        profile = UserProfile.objects.filter(user=user).first()

        if profile is None or profile.approval_status != "approved":
            status = profile.approval_status if profile else "pending"
            payload = {
                "success": False,
                "error": "Account is not approved",
                "approval_status": status,
            }
            if status == "rejected":
                payload["deletion_token"] = rejected_delete_token(user)
            return JsonResponse(payload, status=403)

    token, _ = Token.objects.get_or_create(user=user)

    profile = UserProfile.objects.filter(user=user).first()

    return JsonResponse({
        "success": True,
        "token": token.key,
        "username": user.username,
        "role": (
            "admin" if user.is_superuser
            else profile.role if profile else "user"
        ),
    })


@csrf_exempt
@require_POST
def logout(request):
    user = authenticated_user(request)

    if user is None:
        return JsonResponse({
            "success": False,
            "error": "Unauthorized",
        }, status=401)

    Token.objects.filter(user=user).delete()

    return JsonResponse({
        "success": True,
        "message": "Logged out",
    })


@require_GET
def pending_accounts(request):
    user = approved_user(request)

    if user is None:
        return JsonResponse({
            "success": False,
            "error": "Unauthorized",
        }, status=401)

    if not is_manager(user):
        return JsonResponse({
            "success": False,
            "error": "Manager access required",
        }, status=403)

    profiles = UserProfile.objects.filter(
        approval_status="pending",
        role="user",
    ).select_related("user")

    return JsonResponse({
        "success": True,
        "accounts": [
            {
                "id": profile.user.id,
                "username": profile.user.username,
                "email": profile.user.email,
            }
            for profile in profiles
        ],
    })


@csrf_exempt
@require_POST
def review_account(request, user_id):
    reviewer = approved_user(request)

    if reviewer is None:
        return JsonResponse({
            "success": False,
            "error": "Unauthorized",
        }, status=401)

    if not is_manager(reviewer):
        return JsonResponse({
            "success": False,
            "error": "Manager access required",
        }, status=403)

    try:
        data = json.loads(request.body)
        decision = data.get("decision")

        if decision not in ("approved", "rejected"):
            raise ValueError("Invalid decision")

    except (ValueError, TypeError, json.JSONDecodeError) as error:
        return JsonResponse({
            "success": False,
            "error": str(error),
        }, status=400)

    with transaction.atomic():
        profile = (
            UserProfile.objects
            .select_for_update()
            .filter(user_id=user_id, role="user")
            .first()
        )

        if profile is None:
            return JsonResponse({
                "success": False,
                "error": "Account not found",
            }, status=404)

        if profile.approval_status != "pending":
            return JsonResponse({
                "success": False,
                "error": "Account already reviewed",
            }, status=409)

        profile.approval_status = decision
        profile.approved_by = reviewer
        profile.approved_at = (
            timezone.now() if decision == "approved" else None
        )
        profile.save()

    return JsonResponse({
        "success": True,
        "message": f"Account {decision}",
    })


def verify_google_token(token):
    if not isinstance(token, str) or not token:
        raise ValueError("Google ID token is required")

    if not settings.GOOGLE_CLIENT_ID:
        raise ValueError("Google Sign-In is not configured")

    claims = id_token.verify_oauth2_token(
        token,
        google_requests.Request(),
        settings.GOOGLE_CLIENT_ID,
    )

    if claims.get("iss") not in (
        "accounts.google.com",
        "https://accounts.google.com",
    ):
        raise ValueError("Invalid Google token issuer")

    if not claims.get("email_verified"):
        raise ValueError("Google email is not verified")

    if not claims.get("sub"):
        raise ValueError("Google account identifier is missing")

    return claims


@csrf_exempt
@require_POST
def google_login(request):
    try:
        data = json.loads(request.body)
        claims = verify_google_token(data.get("id_token"))

    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return JsonResponse({
            "success": False,
            "error": "Invalid Google authentication",
        }, status=401)

    google_sub = claims["sub"]
    google_email = claims.get("email", "")
    google_name = claims.get("name", "")

    account = (
        GoogleAccount.objects
        .select_related("user")
        .filter(google_sub=google_sub)
        .first()
    )

    if account is None:
        # New Google users must complete registration first.
        return JsonResponse({
            "success": True,
            "requires_profile": True,
            "suggested_name": google_name,
        })

    user = account.user

    if not user.is_active:
        return JsonResponse({
            "success": False,
            "error": "Account disabled",
        }, status=403)

    profile = UserProfile.objects.filter(user=user).first()

    if not user.is_superuser and (
        profile is None or profile.approval_status != "approved"
    ):
        status = profile.approval_status if profile else "pending"
        payload = {
            "success": False,
            "error": "Account awaiting approval",
            "approval_status": status,
        }
        if status == "rejected":
            payload["deletion_token"] = rejected_delete_token(user)
        return JsonResponse(payload, status=403)

    token, _ = Token.objects.get_or_create(user=user)

    return JsonResponse({
        "success": True,
        "requires_profile": False,
        "token": token.key,
        "username": user.username,
        "role": (
            "admin" if user.is_superuser
            else profile.role if profile else "user"
        ),
    })


@csrf_exempt
@require_POST
def complete_google_profile(request):
    try:
        data = json.loads(request.body)
        claims = verify_google_token(data.get("id_token"))

        full_name = data.get("full_name", "")
        if not isinstance(full_name, str):
            raise ValueError("Full name must be text")

        full_name = " ".join(full_name.strip().split())

        if len(full_name) < 2 or len(full_name) > 150:
            raise ValueError("Enter a valid full name")

    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return JsonResponse({
            "success": False,
            "error": "Invalid Google authentication or full name",
        }, status=400)

    google_sub = claims["sub"]
    email = claims.get("email", "")

    # Never create another account for an already linked Google identity.
    if GoogleAccount.objects.filter(google_sub=google_sub).exists():
        return JsonResponse({
            "success": False,
            "error": "Google account is already registered",
        }, status=409)

    # Do not silently link Google accounts to existing password accounts.
    if User.objects.filter(email__iexact=email).exists():
        return JsonResponse({
            "success": False,
            "error": "Email already registered. Contact an administrator.",
        }, status=409)

    first_name, _, last_name = full_name.partition(" ")

    try:
        with transaction.atomic():
            # Unique internal username based on Google's account ID.
            username = f"google_{google_sub}"

            user = User.objects.create_user(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name,
                is_active=True,
                is_staff=False,
                is_superuser=False,
            )

            user.set_unusable_password()
            user.save(update_fields=["password"])

            UserProfile.objects.create(
                user=user,
                role="user",
                approval_status="pending",
            )

            GoogleAccount.objects.create(
                user=user,
                google_sub=google_sub,
            )

    except IntegrityError:
        return JsonResponse({
            "success": False,
            "error": "Account already exists",
        }, status=409)

    return JsonResponse({
        "success": True,
        "message": "Registration submitted for manager approval",
        "approval_status": "pending",
    }, status=201)



@csrf_exempt
@require_POST
def delete_rejected_account(request):
    """Delete a rejected Algamon user using a short-lived login proof."""
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict) or not isinstance(data.get("deletion_token"), str):
            raise ValueError()
        payload = signing.loads(
            data["deletion_token"], salt=REJECTED_DELETE_SALT, max_age=300
        )
        user_id = payload["user_id"]
        password_hash = payload["password_hash"]
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, signing.BadSignature):
        return JsonResponse({
            "success": False,
            "error": "Verification expired or invalid. Return to login and sign in again.",
        }, status=401)

    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=user_id).first()
        if user is None or user.password != password_hash or user.is_superuser:
            return JsonResponse({"success": False, "error": "Account not eligible for deletion"}, status=403)
        profile = UserProfile.objects.select_for_update().filter(user=user).first()
        if profile is None or profile.approval_status != "rejected":
            return JsonResponse({"success": False, "error": "Only rejected accounts can be deleted"}, status=403)
        user.delete()  # Cascades to Algamon profile and linked GoogleAccount only.

    return JsonResponse({"success": True, "message": "Algamon account deleted"})
