"""A school's own look: logo, tagline and two colours. Checked on the way in, shown only to that school, and the
standard look is untouched for a school that sets nothing."""
import base64
import struct

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from . import branding, offboarding
from .models import AuditLog, Branding, School
from .tenancy import use_school
from .test_schedules import SchedBase


def png(w=120, h=40, extra=b""):
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h)
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00" + extra)


def jpeg(w=120, h=40):
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", h, w) + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


class Checks(SchedBase):
    def test_every_ready_made_set_is_readable(self):
        for name, primary, accent in branding.PRESETS:
            self.assertEqual(branding.check_colours(primary, accent), "", name)
            t = branding.theme_colours(primary, accent)
            self.assertGreaterEqual(branding.contrast(t["accent_ink"], "#ffffff"), 4.5, name)

    def test_colours_that_would_be_unreadable_are_refused(self):
        self.assertIn("main colour is too light", branding.check_colours("#f5e9a0", "#2f6fe0"))
        self.assertIn("accent colour is too light", branding.check_colours("#0f2a43", "#ffe066"))
        self.assertIn("valid colour", branding.check_colours("blue", "#2f6fe0"))
        self.assertIn("valid colour", branding.check_colours("#0f2a43", "#2f6fe"))
        self.assertIn("valid colour", branding.check_colours("#0f2a43", ""))

    def test_links_on_white_are_darkened_until_they_read_clearly(self):
        light_ish = "#3b82f6"                                              # fine for buttons, a bit pale for link text
        t = branding.theme_colours("#0f2a43", light_ish)
        self.assertGreaterEqual(branding.contrast(t["accent_ink"], "#ffffff"), 4.5)

    def test_logo_must_be_a_png_or_jpeg_picture_of_a_sensible_size(self):
        self.assertEqual(branding.read_logo(png())[1], "png")
        self.assertEqual(branding.read_logo(jpeg(300, 100))[1], "jpeg")
        bad = {"svg": b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
               "gif": b"GIF89a" + b"\x00" * 40, "text": b"hello", "empty": b"",
               "too big": png(extra=b"\x00" * branding.MAX_LOGO_BYTES), "tiny": png(8, 8), "huge": png(4000, 100)}
        for name, data in bad.items():
            with self.assertRaises(branding.BrandingError, msg=name) as cm:
                branding.read_logo(data)
            if name in ("svg", "gif", "text", "empty"):
                self.assertIn("PNG or JPEG", str(cm.exception), name)
        with self.assertRaises(branding.BrandingError):                     # a PNG signature with no real header
            branding.read_logo(b"\x89PNG\r\n\x1a\n" + b"x" * 30)
        with self.assertRaises(branding.BrandingError):                     # a JPEG with no size in it
            branding.read_logo(b"\xff\xd8\xff\xe0" + b"\x00" * 30)


class Pages(SchedBase):
    URL = property(lambda self: reverse("branding"))

    def save(self, user=None, primary="#14432e", accent="#1f7a4d", tagline="Learning for life", logo=None, **extra):
        data = {"action": "save", "primary": primary, "accent": accent, "tagline": tagline, **extra}
        if logo is not None:
            data["logo"] = logo
        return self.post(user or self.a_ed, self.URL, data)

    def rows(self, school=None):
        school = school or self.a
        with use_school(school):
            return list(Branding.objects.for_school(school))

    def test_a_school_with_no_branding_keeps_the_standard_look(self):
        page = self.get(self.a_ed, reverse("home")).content.decode()
        self.assertNotIn("school-theme", page)
        self.assertIn('<div class="school">VET Coordinator</div>', page)
        self.assertNotIn("branding/logo", page)

    def test_saving_colours_tagline_and_logo_changes_the_whole_look(self):
        r = self.save(logo=SimpleUploadedFile("logo.png", png(), content_type="image/png"))
        self.assertRedirects(r, self.URL)
        (row,) = self.rows()
        self.assertEqual((row.primary_color, row.accent_color, row.tagline, row.logo_type), ("#14432e", "#1f7a4d", "Learning for life", "png"))
        page = self.get(self.a_ed, reverse("home")).content.decode()
        self.assertIn("--navy:#14432e", page)
        self.assertIn("--accent:#1f7a4d", page)
        self.assertIn('<div class="school">Learning for life</div>', page)
        self.assertIn('class="logo" src="' + reverse("branding_logo"), page)
        self.assertIn("<title>" + self.a.name + " · VET</title>", page)
        # and the printout header carries the logo and the tagline
        printout = self.get(self.a_ed, reverse("class_list")).content.decode()
        head = printout[printout.index('id="print-head"'):][:900]
        self.assertIn("ph-logo", head)
        self.assertIn("Learning for life", head)

    def test_unreadable_colours_or_a_bad_logo_save_nothing_at_all(self):
        self.save(primary="#f5e9a0")
        self.assertEqual(self.rows(), [])
        r = self.save(logo=SimpleUploadedFile("x.svg", b"<svg><script>1</script></svg>", content_type="image/svg+xml"))
        self.assertContains(self.get(self.a_ed, self.URL), "PNG or JPEG")          # the reason is shown, once
        self.assertEqual(self.rows(), [])                                    # the colours weren't saved either
        page = self.get(self.a_ed, reverse("home")).content.decode()
        self.assertNotIn("school-theme", page)

    def test_a_logo_is_judged_by_what_is_inside_not_its_name(self):
        self.save(logo=SimpleUploadedFile("picture.jpg", png(), content_type="image/jpeg"))
        self.assertEqual(self.rows()[0].logo_type, "png")
        self.save(logo=SimpleUploadedFile("evil.png", b"<html><script>1</script></html>", content_type="image/png"))
        self.assertEqual(self.rows()[0].logo_type, "png")                    # still the earlier good one

    def test_the_tagline_cannot_inject_markup(self):
        self.save(tagline="<script>alert(1)</script>")
        page = self.get(self.a_ed, reverse("home")).content.decode()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)

    def test_saving_twice_keeps_one_row_and_a_blank_tagline_goes_back_to_the_product_name(self):
        self.save()
        self.save(tagline="")
        self.assertEqual(len(self.rows()), 1)
        self.assertIn('<div class="school">VET Coordinator</div>', self.get(self.a_ed, reverse("home")).content.decode())

    def test_remove_the_logo_and_reset_to_standard(self):
        self.save(logo=SimpleUploadedFile("logo.png", png(), content_type="image/png"))
        self.post(self.a_ed, self.URL, {"action": "remove_logo"})
        self.assertIsNone(self.rows()[0].logo)
        self.assertEqual(self.get(self.a_ed, reverse("branding_logo")).status_code, 404)
        self.assertNotIn('class="logo"', self.get(self.a_ed, reverse("home")).content.decode())
        self.post(self.a_ed, self.URL, {"action": "reset"})
        self.assertEqual(self.rows(), [])
        self.assertNotIn("school-theme", self.get(self.a_ed, reverse("home")).content.decode())

    def test_only_the_coordinator_can_change_branding(self):
        for who in (self.hoss, self.fees, self.vass, self.tt, self.ops):
            self.assertEqual(self.get(who, self.URL).status_code, 403, who.username)
            self.assertEqual(self.save(user=who).status_code, 403, who.username)
        self.assertEqual(self.rows(), [])
        self.client.logout()
        self.assertEqual(self.client.get(self.URL).status_code, 302)
        self.assertEqual(self.client.get(reverse("branding_logo")).status_code, 302)

    def test_the_logo_is_served_safely_and_only_to_its_own_school(self):
        self.save(logo=SimpleUploadedFile("logo.png", png(), content_type="image/png"))
        r = self.get(self.hoss, reverse("branding_logo"))                    # any signed-in person at the school
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/png")
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", r["Content-Security-Policy"])
        self.assertEqual(r.content, png())
        self.assertEqual(self.get(self.b_ed, reverse("branding_logo")).status_code, 404)    # school B has none

    def test_one_school_never_sees_anothers_colours_name_or_logo(self):
        self.save(logo=SimpleUploadedFile("logo.png", png(), content_type="image/png"))
        theirs = self.get(self.b_ed, reverse("home")).content.decode()
        self.assertNotIn("school-theme", theirs)
        self.assertNotIn("Learning for life", theirs)
        self.assertNotIn('class="logo"', theirs)
        self.assertEqual(self.rows(self.b), [])

    def test_changes_are_logged_without_the_picture_itself(self):
        self.save(logo=SimpleUploadedFile("logo.png", png(), content_type="image/png"))
        with use_school(self.a):
            entry = AuditLog.objects.filter(school=self.a, model="branding").latest("id")
        fields = {c["field"]: c for c in entry.changes}
        self.assertEqual(fields["Main colour"]["new"], "#14432e")
        self.assertEqual(fields["Logo"]["new"], "new PNG picture")
        self.assertNotIn("PNG\\r", str(entry.changes))
        self.assertEqual(entry.user_id, self.a_ed.pk)

    def test_printouts_offer_to_leave_the_letterhead_off(self):
        self.save()
        page = self.get(self.a_ed, reverse("class_list"))
        self.assertContains(page, "Print without letterhead")
        self.assertContains(page, "body.noletter .print-head .ph-brand")

    def test_the_settings_page_links_to_branding_and_the_page_has_ready_made_sets_and_a_preview(self):
        self.assertContains(self.get(self.a_ed, reverse("school_settings")), reverse("branding"))
        page = self.get(self.a_ed, self.URL)
        for name, _p, _a in branding.PRESETS:
            self.assertContains(page, name)
        self.assertContains(page, 'id="preview"')

    def test_a_logo_is_handed_back_as_text_when_a_school_leaves(self):
        self.assertEqual(offboarding._cell(memoryview(b"abc")), base64.b64encode(b"abc").decode())
        self.save(logo=SimpleUploadedFile("logo.png", png(), content_type="image/png"))
        with use_school(self.a):
            text, n = offboarding._csv(Branding, Branding._base_manager.filter(school=self.a))
        self.assertEqual(n, 1)
        self.assertIn(base64.b64encode(png()).decode(), text)
