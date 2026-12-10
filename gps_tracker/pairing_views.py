"""Factory-authorized pairing with short-lived manager approval."""
import base64
import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET
from .gps_device_views import manager, parse_json, validate_device_id
from .models import GPSDevice, GPSPairing


def normalize_secret(value):
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError('Invalid pairing code')
    code = value.strip().replace('-', '').upper()
    if not re.fullmatch(r'[0-9A-F]{32}', code):
        raise ValueError('Invalid pairing code')
    return code


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def issued_key(pair):
    # Stable during a single approval, no plaintext API key in the database.
    payload = f'gps-pairing-v1:{pair.device_id}:{pair.approval_nonce}'.encode()
    raw = hmac.digest(settings.SECRET_KEY.encode(), payload, 'sha256')
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def error(message, status):
    return JsonResponse({'success': False, 'error': message}, status=status)


def state(pair):
    device = GPSDevice.objects.filter(device_id=pair.device_id).first()
    same = device is not None and device.pk == pair.issued_device_pk
    if same and pair.confirmed_at:
        return 'confirmed'
    if pair.approved_until and pair.approved_until > timezone.now() and pair.approval_nonce:
        if (device is None and pair.issued_device_pk is None) or same:
            return 'approved'
    if device is not None:
        return 'registered'  # Never overwrite a manually registered key.
    return 'pending'


@csrf_exempt
@never_cache
@require_POST
def poll(request):
    try:
        device_id = validate_device_id(request.headers.get('X-Device-ID', ''))
        code = normalize_secret(request.headers.get('X-Pairing-Secret', ''))
    except ValueError:
        return error('Invalid pairing credentials', 401)
    try:
        with transaction.atomic():
            pair = GPSPairing.objects.select_for_update().filter(device_id=device_id).first()
            if pair is None or not secrets.compare_digest(pair.secret_hash, digest(code)):
                return error('Invalid pairing credentials', 401)
            pair.last_poll_at = timezone.now()
            pair.save(update_fields=['last_poll_at'])
            current = state(pair)
            if current != 'approved':
                return JsonResponse({'success': True, 'status': current, 'device_id': device_id}, status=202 if current == 'pending' else 409)
            device = GPSDevice.objects.filter(device_id=device_id).first()
            key = issued_key(pair)
            if device is None:
                # If a previously issued registration was deleted, require fresh approval.
                if pair.issued_device_pk is not None:
                    return error('Registration deleted; request fresh approval', 409)
                device = GPSDevice.objects.create(device_id=device_id, api_key_hash=digest(key))
                pair.issued_device_pk = device.pk
                pair.save(update_fields=['issued_device_pk'])
            elif device.pk != pair.issued_device_pk or not secrets.compare_digest(device.api_key_hash, digest(key)):
                return error('Existing registration protected', 409)
            return JsonResponse({'success': True, 'status': 'approved', 'device_id': device_id, 'device_key': key})
    except (IntegrityError, OperationalError):
        return error('Pairing temporarily busy; retry', 503)


@csrf_exempt
@never_cache
@require_POST
def approve(request):
    denied = manager(request)
    if denied is not None:
        return denied
    try:
        code = normalize_secret(parse_json(request)['pairing_code'])
    except (ValueError, KeyError, TypeError):
        return error('Invalid pairing code', 400)
    try:
        with transaction.atomic():
            pair = GPSPairing.objects.select_for_update().filter(secret_hash=digest(code)).first()
            if pair is None:
                return error('Pairing code not provisioned', 404)
            device = GPSDevice.objects.filter(device_id=pair.device_id).first()
            if device is not None:
                # Permit renewal of an unconfirmed issuance only if the key is unchanged.
                if (device.pk != pair.issued_device_pk or pair.confirmed_at or not pair.approval_nonce or
                    not secrets.compare_digest(device.api_key_hash, digest(issued_key(pair)))):
                    return error('Device already registered; existing key protected', 409)
            elif pair.issued_device_pk is not None or not pair.approval_nonce:
                pair.approval_nonce = secrets.token_hex(32)
                pair.issued_device_pk = None
                pair.confirmed_at = None
            pair.approved_until = timezone.now() + timedelta(minutes=5)
            pair.save(update_fields=['approval_nonce', 'issued_device_pk', 'confirmed_at', 'approved_until'])
            return JsonResponse({'success': True, 'status': 'approved', 'device_id': pair.device_id})
    except (IntegrityError, OperationalError):
        return error('Pairing temporarily busy; retry', 503)


@never_cache
@require_GET
def status(request):
    denied = manager(request)
    if denied is not None:
        return denied
    try:
        device_id = validate_device_id(request.GET.get('device_id', ''))
    except ValueError:
        return error('Invalid device ID', 400)
    pair = GPSPairing.objects.filter(device_id=device_id).first()
    if pair is None:
        return error('Device not provisioned', 404)
    return JsonResponse({'success': True, 'device_id': device_id, 'status': state(pair),
                         'last_poll_at': pair.last_poll_at.isoformat() if pair.last_poll_at else None})


def confirm_pairing(device):
    # Proof of installation: a request authenticated with the issued key.
    pair = GPSPairing.objects.filter(device_id=device.device_id, issued_device_pk=device.pk,
                                     confirmed_at__isnull=True).first()
    if pair and pair.approval_nonce and secrets.compare_digest(device.api_key_hash, digest(issued_key(pair))):
        GPSPairing.objects.filter(pk=pair.pk, issued_device_pk=device.pk,
                                  approval_nonce=pair.approval_nonce, confirmed_at__isnull=True).update(
            confirmed_at=timezone.now(), approval_nonce='', approved_until=None)
