"""Back up one school's data to a password-locked file the VET Coordinator keeps (for example in the school's Drive).

The file holds exactly what `offboard_school` hands back to a leaving school: one CSV per table plus a manifest of
row counts and checksums (see offboarding.export_school). It is then locked with a password the coordinator
chooses at the moment of download: the password is turned into a key with scrypt, and the whole zip is sealed with
AES-256-GCM, which also detects a wrong password or a damaged file. The password is never stored anywhere, so a
forgotten password means a backup that can't be opened.

Only the school's VET Coordinator can make one, every download is written to the change log, and the dashboard shows
when the last one was made."""
import datetime
import os
import re
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.timesince import timesince
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import changelog
from .models import AuditLog, User
from .offboarding import export_school
from .views import school_user_required

MAGIC = b"VETBACKUP1\n"          # first bytes of every backup file; the 1 is the format version
SALT_LEN, NONCE_LEN = 16, 12
MIN_PASSWORD = 12                # characters
STALE_DAYS = 7                   # after this the dashboard asks for a fresh backup
EXTENSION = ".vetbackup"


class BackupError(Exception):
    """A backup couldn't be made or opened; the message is safe to show the person."""


def _key(password, salt):
    return Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(password.encode("utf-8"))


def lock(zip_bytes, password):
    """Seal zip bytes with a password. Layout: MAGIC + salt + nonce + AES-GCM ciphertext (header is authenticated)."""
    salt, nonce = os.urandom(SALT_LEN), os.urandom(NONCE_LEN)
    sealed = AESGCM(_key(password, salt)).encrypt(nonce, zip_bytes, MAGIC + salt)
    return MAGIC + salt + nonce + sealed


def unlock(data, password):
    """The zip bytes inside a backup file. Raises BackupError for a wrong password or a damaged/foreign file."""
    head = len(MAGIC) + SALT_LEN + NONCE_LEN
    if not data.startswith(MAGIC) or len(data) <= head + 16:
        raise BackupError("This isn't a VET Coordinator backup file.")
    salt = data[len(MAGIC):len(MAGIC) + SALT_LEN]
    nonce = data[len(MAGIC) + SALT_LEN:head]
    try:
        return AESGCM(_key(password, salt)).decrypt(nonce, data[head:], MAGIC + salt)
    except InvalidTag:
        raise BackupError("That password doesn't open this file, or the file is damaged.") from None


def make_backup(school, password):
    """(file bytes, rows per table) for one school, locked with `password`."""
    if len(password) < MIN_PASSWORD:
        raise BackupError(f"Choose a password of at least {MIN_PASSWORD} characters.")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "school.zip")
        manifest = export_school(school, path)
        with open(path, "rb") as f:
            zip_bytes = f.read()
    return lock(zip_bytes, password), manifest


def file_name(school, when=None):
    when = when or timezone.localdate()
    clean = re.sub(r"[^A-Za-z0-9]+", "-", school.name).strip("-") or "school"
    return f"{clean}-backup-{when.isoformat()}{EXTENSION}"


def last_backup(school):
    """The most recent change-log entry for a backup download, or None."""
    return AuditLog.objects.filter(school=school, action="backup").order_by("-when").first()


def status(school):
    """What the dashboard shows: {when, ago, stale, never}."""
    entry = last_backup(school)
    if entry is None:
        return {"never": True, "stale": True, "when": None, "ago": ""}
    age = timezone.now() - entry.when
    return {"never": False, "stale": age > datetime.timedelta(days=STALE_DAYS), "when": entry.when,
            "ago": timesince(entry.when) + " ago"}


@school_user_required
@never_cache
@require_http_methods(["GET", "POST"])
def backup_page(request):
    user = request.user
    if user.role != User.EDITOR:
        raise PermissionDenied("Only your school's VET Coordinator can back up the school's data.")
    ctx = {"status": status(user.school), "min_password": MIN_PASSWORD}
    if request.method == "POST":
        password, again = request.POST.get("password", ""), request.POST.get("password2", "")
        if password != again:
            messages.error(request, "The two passwords don't match. Nothing was downloaded.")
            return render(request, "core/backup.html", ctx)
        try:
            data, manifest = make_backup(user.school, password)
        except BackupError as e:
            messages.error(request, str(e))
            return render(request, "core/backup.html", ctx)
        records = sum(manifest.values())
        changelog.record_changes(user, "backup", model="data", object_id=user.school_id,
                                 summary=f"password-locked backup downloaded ({records:,} records)", changes=[])
        response = HttpResponse(data, content_type="application/octet-stream")
        response["Content-Disposition"] = f'attachment; filename="{file_name(user.school)}"'
        response["Cache-Control"] = "no-store"
        return response
    return render(request, "core/backup.html", ctx)
