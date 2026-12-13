"""A school's own look: a logo, a tagline and two colours, shown in the sidebar, on buttons and links, in the browser
tab, and in the header of every printout. Colours and the logo are checked on the way in so a school can't make its own
pages unreadable or upload something that isn't a picture. A school that sets nothing keeps the standard look."""
import re
import struct

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET

from . import changelog
from .models import Branding
from .views import needs, school_user_required

STANDARD = {"primary": "#0f2a43", "accent": "#2f6fe0"}
SIDEBAR_TEXT = "#cbd8e6"            # the sidebar's text colour; the primary colour has to stay readable under it
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_LOGO_BYTES = 400_000
MIN_SIDE, MAX_SIDE = 16, 3000
PRESETS = [
    ("Standard navy and blue", "#0f2a43", "#2f6fe0"),
    ("Forest green", "#14432e", "#1f7a4d"),
    ("Maroon", "#5a1a2b", "#a3243f"),
    ("Teal", "#0d3b3f", "#0f766e"),
    ("Purple", "#2e1a47", "#6d3fc0"),
    ("Charcoal and orange", "#1f2933", "#c2410c"),
]


class BrandingError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------- colours

def _rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in rgb)


def luminance(color):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(v) for v in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(color, other, amount):
    return _hex(tuple(c + (o - c) * amount for c, o in zip(_rgb(color), _rgb(other))))


def theme_colours(primary, accent):
    """The CSS colours a page needs from a school's two choices: the sidebar's two gradient stops, the accent, and a
    darker version of the accent for links on white (darkened until it reads clearly)."""
    link = accent
    while contrast(link, "#ffffff") < 4.5 and link != "#000000":
        link = mix(link, "#000000", 0.15)
    return {"navy": primary, "navy2": mix(primary, "#ffffff", 0.12), "navy3": mix(primary, "#000000", 0.25),
            "accent": accent, "accent_ink": link}


def check_colours(primary, accent):
    """Error text, or "" when both colours are fine. The primary sits behind the sidebar's light text and the accent
    behind white button text, so each has to be dark enough."""
    for label, value in (("main", primary), ("accent", accent)):
        if not HEX.match(value or ""):
            return f"The {label} colour isn't a valid colour. Use the colour picker."
    if contrast(primary, SIDEBAR_TEXT) < 4.5:
        return "The main colour is too light: the menu text wouldn't be readable on it. Pick a darker one."
    if contrast(accent, "#ffffff") < 4.5:
        return "The accent colour is too light: white button text wouldn't be readable on it. Pick a darker one."
    return ""


# ---------------------------------------------------------------------------------------------- the logo

def _png_size(data):
    if data[12:16] != b"IHDR":
        raise BrandingError("That PNG file looks damaged.")
    return struct.unpack(">II", data[16:24])


def _jpeg_size(data):
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0x01, *range(0xD0, 0xD9)):
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    raise BrandingError("That JPEG file looks damaged.")


def read_logo(data):
    """(bytes, "png" | "jpeg") for a usable logo, or a BrandingError saying what is wrong. Judged by what is inside the
    file, not its name. Only PNG and JPEG: other formats (SVG especially) can carry code."""
    if len(data) > MAX_LOGO_BYTES:
        raise BrandingError(f"That logo is too big ({len(data) // 1000} KB). Please keep it under {MAX_LOGO_BYTES // 1000} KB.")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        kind, (width, height) = "png", _png_size(data)
    elif data[:3] == b"\xff\xd8\xff":
        kind, (width, height) = "jpeg", _jpeg_size(data)
    else:
        raise BrandingError("The logo has to be a PNG or JPEG picture.")
    if not (MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE):
        raise BrandingError(f"That logo is {width} by {height} pixels. Use between {MIN_SIDE} and {MAX_SIDE} pixels on each side.")
    return data, kind


# ---------------------------------------------------------------------------------------------- the look, per request

def theme(user):
    """What the page templates need, or an empty dict for anyone without a school."""
    if user is None or not user.is_authenticated or not getattr(user, "school_id", None):
        return {}
    row = Branding.objects.for_school(user.school).first()
    out = {"tagline": row.tagline if row else "", "has_logo": bool(row and row.logo),
           "version": int(row.updated.timestamp()) if row else 0}
    if row and not check_colours(row.primary_color, row.accent_color) and row.primary_color:
        out.update(theme_colours(row.primary_color, row.accent_color))
    return out


# ---------------------------------------------------------------------------------------------- the pages

@needs("manage_school")
def branding_page(request):
    school = request.user.school
    row = Branding.objects.for_school(school).first()
    shown = {"tagline": row.tagline if row else "", "primary": (row.primary_color if row and row.primary_color else STANDARD["primary"]),
             "accent": (row.accent_color if row and row.accent_color else STANDARD["accent"])}
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "reset":
            if row:
                row.delete()
                changelog.record_changes(request.user, "update", model="branding", object_id=school.pk,
                                         summary="Branding reset to the standard look", changes=[])
            messages.success(request, "Back to the standard look.")
            return redirect("branding")
        if action == "remove_logo":
            if row and row.logo:
                row.logo, row.logo_type = None, ""
                row.save()
                changelog.record_changes(request.user, "update", model="branding", object_id=school.pk,
                                         summary="Logo removed", changes=[])
            messages.success(request, "Logo removed.")
            return redirect("branding")
        shown = {"tagline": request.POST.get("tagline", "").strip()[:120],
                 "primary": request.POST.get("primary", "").strip().lower(),
                 "accent": request.POST.get("accent", "").strip().lower()}
        error = check_colours(shown["primary"], shown["accent"])
        logo = request.FILES.get("logo")
        new_logo = None
        if not error and logo is not None:
            try:
                new_logo = read_logo(logo.read(MAX_LOGO_BYTES + 1))
            except BrandingError as exc:
                error = str(exc)
        if error:
            messages.error(request, error + " Nothing was saved.")
        else:
            row = row or Branding(school=school)
            changes = []
            for field, label, new in (("tagline", "Tagline", shown["tagline"]), ("primary_color", "Main colour", shown["primary"]),
                                      ("accent_color", "Accent colour", shown["accent"])):
                old = getattr(row, field) or ""
                if old != new:
                    changes.append({"field": label, "old": old, "new": new})
                setattr(row, field, new)
            if new_logo:
                row.logo, row.logo_type = new_logo
                changes.append({"field": "Logo", "old": "", "new": f"new {new_logo[1].upper()} picture"})
            row.save()
            if changes:
                changelog.record_changes(request.user, "update", model="branding", object_id=school.pk,
                                         summary="Changed the school's branding", changes=changes)
            messages.success(request, "Branding saved.")
            return redirect("branding")
    return render(request, "core/branding.html", {
        "shown": shown, "has_logo": bool(row and row.logo), "presets": PRESETS, "school": school,
        "version": int(row.updated.timestamp()) if row else 0, "max_kb": MAX_LOGO_BYTES // 1000,
        "has_row": row is not None})


@school_user_required
@require_GET
def branding_logo(request):
    """The signed-in person's own school's logo, and nobody else's."""
    row = Branding.objects.for_school(request.user.school).first()
    if not row or not row.logo:
        raise Http404("No logo.")
    resp = HttpResponse(bytes(row.logo), content_type=f"image/{row.logo_type}")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp["Cache-Control"] = "private, max-age=3600"
    return resp
