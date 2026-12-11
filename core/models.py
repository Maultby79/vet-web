"""Data model for the VET Coordinator web platform.

Tenancy rule: every school-owned row carries a ``school`` foreign key and is
only ever read through ``for_school()``. The cluster layer (a group of
schools sharing buses) sees AGGREGATE bus counts only, never student rows.
"""
import datetime

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models


class Cluster(models.Model):
    name = models.CharField(max_length=120, unique=True)

    def __str__(self):
        return self.name


class School(models.Model):
    name = models.CharField(max_length=160, unique=True)
    cluster = models.ForeignKey(Cluster, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="schools")
    # Consent switch: only a school's AGGREGATE bus counts are shared up to its
    # cluster, and only while this is on. Leaving the cluster is one click.
    share_bus_numbers = models.BooleanField(default=False)
    # Features released after the school started that its VET Coordinator has switched on (see permissions.GATED).
    enabled_features = models.JSONField(default=list, blank=True)
    # The school's own levels and preferences (see school_settings.py for the keys and their defaults).
    settings = models.JSONField(default=dict, blank=True)
    # Subscription (see plan.py): set by the platform administrator, never by the school.
    TRIAL, PAID, COMPLIMENTARY = "trial", "paid", "complimentary"
    PLAN_CHOICES = [(TRIAL, "Trial"), (PAID, "Paid (invoiced)"), (COMPLIMENTARY, "Complimentary")]
    plan = models.CharField(max_length=14, choices=PLAN_CHOICES, default=TRIAL)
    plan_ends = models.DateField(null=True, blank=True, help_text="The last day that is covered. Blank = no end date.")
    plan_note = models.CharField(max_length=200, blank=True, help_text="For example an invoice number. No student details.")

    def __str__(self):
        return self.name


class Destination(models.Model):
    """A training destination shared across a cluster (e.g. a TAFE campus)."""
    cluster = models.ForeignKey(Cluster, on_delete=models.CASCADE, related_name="destinations")
    name = models.CharField(max_length=120)

    class Meta:
        unique_together = [("cluster", "name")]
        ordering = ["name"]

    def __str__(self):
        return self.name


class User(AbstractUser):
    EDITOR, AP, HOSS, TIMETABLE, FEES, OPERATIONS, VASS, CLUSTER = (
        "editor", "ap", "hoss", "timetable", "fees", "operations", "vass", "cluster")
    SCHOOL_ROLES = (EDITOR, AP, HOSS, TIMETABLE, FEES, OPERATIONS, VASS)
    ROLE_CHOICES = [(EDITOR, "VET Coordinator"), (AP, "Assistant principal"), (HOSS, "Head of senior school"),
                    (TIMETABLE, "Timetable"),
                    (FEES, "Fees"), (OPERATIONS, "Operations manager"), (VASS, "VASS administrator"),
                    (CLUSTER, "Cluster coordinator")]
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default=OPERATIONS)
    school = models.ForeignKey(School, null=True, blank=True, on_delete=models.PROTECT,
                               related_name="users")
    cluster = models.ForeignKey(Cluster, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="coordinators")

    def clean(self):
        if self.role == self.CLUSTER:
            if not self.cluster_id or self.school_id:
                raise ValidationError("A cluster coordinator belongs to a cluster and no school.")
        elif self.role in self.SCHOOL_ROLES and not self.is_superuser and not self.school_id:
            raise ValidationError("School users must belong to a school.")

    extra_capabilities = models.JSONField(default=list, blank=True)   # features switched on beyond the role
    denied_capabilities = models.JSONField(default=list, blank=True)  # features switched off that the role has

    @property
    def caps(self):
        """The set of features this person can use. Empty for anyone without a school."""
        from .access import school_access
        from .permissions import effective
        if self.school_id is None:
            return set()
        cached = getattr(self, "_access_cache", None)
        if cached is None or cached[0] != self.school_id:
            cached = self._access_cache = (self.school_id, *school_access(self.school))
        _sid, role_map, enabled = cached
        return effective(self.role, self.extra_capabilities, self.denied_capabilities,
                         role_features=role_map.get(self.role), enabled=enabled)

    def has_cap(self, capability):
        return capability in self.caps

    @property
    def can_edit(self):
        return self.has_cap("edit_records")


class SchoolQuerySet(models.QuerySet):
    def for_school(self, school):
        if school is None:
            return self.none()
        return self.filter(school=school)


class ActiveManager(models.Manager.from_queryset(SchoolQuerySet)):
    """Hides archived rows everywhere by default (and from the reverse relations built on it), so a student or
    enrolment moved to the archive disappears from every list, count and report without each one having to
    remember to filter. Use `.everything` for the archive screens and for guards that must see archived rows."""
    def get_queryset(self):
        return super().get_queryset().filter(archived_date__isnull=True)


class ResultManager(models.Manager.from_queryset(SchoolQuerySet)):
    """Results of archived enrolments are archived with them."""
    def get_queryset(self):
        return super().get_queryset().filter(enrolment__archived_date__isnull=True)


class SchoolOwned(models.Model):
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="+")
    objects = SchoolQuerySet.as_manager()

    class Meta:
        abstract = True


class RoleSetting(SchoolOwned):
    """What one role includes at one school, when the VET Coordinator has changed it from the standard bundle.
    No row means the school uses the standard bundle for that role."""
    role = models.CharField(max_length=10)
    features = models.JSONField(default=list)

    class Meta:
        unique_together = [("school", "role")]

    def __str__(self):
        return f"{self.role} at {self.school}"


class LibraryCourse(models.Model):
    """A course on the shared starter list. NOT tied to any school: it holds no school or student details.
    A school ticks courses from this list and gets its own copy (a Course) that it can then edit freely."""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=200)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"


class LibraryRto(models.Model):
    """A registered training organisation (RTO) on the shared starter list. Same rules as LibraryCourse.
    An RTO is who the qualification belongs to (for example Collarts); it is not the same as a provider,
    which is where the class is delivered (for example Bellarine)."""
    name = models.CharField(max_length=160, unique=True)
    rto_code = models.CharField("RTO code", max_length=10, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class LibraryProvider(models.Model):
    """A delivery place (provider) on the shared starter list. Same rules as LibraryCourse: no school details."""
    name = models.CharField(max_length=160, unique=True)
    abbreviation = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Branding(SchoolOwned):
    """How a school wants the app to look: a tagline, two colours and a small logo. One row per school at most; no
    row (or blank colours) means the standard look. The logo is kept here, with the school's other records, so it is
    isolated, backed up and handed back with them. Only PNG and JPEG logos are accepted (see core/branding.py)."""
    tagline = models.CharField(max_length=120, blank=True)
    primary_color = models.CharField(max_length=7, blank=True)
    accent_color = models.CharField(max_length=7, blank=True)
    logo = models.BinaryField(null=True, blank=True, editable=False)
    logo_type = models.CharField(max_length=10, blank=True)           # "png" or "jpeg"
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["school"], name="branding_one_per_school")]
        verbose_name_plural = "branding"

    def __str__(self):
        return f"Branding for {self.school}"


class Provider(SchoolOwned):
    name = models.CharField(max_length=160)
    abbreviation = models.CharField(max_length=20, blank=True)
    is_local = models.BooleanField("Local (no bus needed)", default=False)
    location = models.CharField(max_length=160, blank=True)
    destination = models.ForeignKey(Destination, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    class Meta:
        ordering = ["name"]
        unique_together = [("school", "name")]

    def __str__(self):
        return self.name


class Rto(SchoolOwned):
    """A registered training organisation: whose qualification the course is (for example Collarts). Different from a
    provider, which is where the class is delivered (for example Bellarine). VASS needs both."""
    name = models.CharField(max_length=160)
    rto_code = models.CharField("RTO code", max_length=10, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "RTO"
        unique_together = [("school", "name")]

    def __str__(self):
        return f"{self.name} ({self.rto_code})" if self.rto_code else self.name


class Course(SchoolOwned):
    code = models.CharField("Course code", max_length=20)
    name = models.CharField(max_length=200)

    class Meta:
        ordering = ["code"]
        unique_together = [("school", "code")]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Campus(SchoolOwned):
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name="campuses")
    name = models.CharField(max_length=160)
    location = models.CharField(max_length=160, blank=True)
    destination = models.ForeignKey(Destination, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    class Meta:
        ordering = ["provider__name", "name"]
        verbose_name_plural = "campuses"
        unique_together = [("school", "provider", "name")]

    def __str__(self):
        return f"{self.provider.name} - {self.name}"


DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Timetable", "Online"]
WEEKDAYS = DAYS[:5]


class CourseOffering(SchoolOwned):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="offerings")
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name="offerings")
    campus = models.ForeignKey(Campus, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="offerings")
    rto = models.ForeignKey(Rto, null=True, blank=True, on_delete=models.SET_NULL, related_name="offerings",
                            verbose_name="RTO")
    schedule_day = models.CharField("Day", max_length=10, blank=True,
                                    choices=[(d, d) for d in DAYS])
    session = models.CharField(max_length=2, blank=True, choices=[("AM", "AM"), ("PM", "PM")])
    ve_classification = models.CharField("VE classification", max_length=3, blank=True,
                                         choices=[("VE1", "VE1"), ("VE2", "VE2"), ("VE3", "VE3")])
    scored_sequence = models.BooleanField(default=False)

    class Meta:
        ordering = ["course__code", "provider__name"]
        unique_together = [("school", "course", "provider", "campus", "schedule_day", "session")]

    def __str__(self):
        bits = [b for b in (self.schedule_day, self.session) if b]
        return f"{self.course.code} @ {self.provider.name}" + (f" ({' '.join(bits)})" if bits else "")

    @property
    def bus_destination(self):
        if self.campus_id and self.campus.destination_id:
            return self.campus.destination
        return self.provider.destination


class Student(SchoolOwned):
    student_number = models.CharField(max_length=30)
    surname = models.CharField(max_length=80)
    first_name = models.CharField(max_length=80)
    year_level = models.CharField(max_length=2, choices=[("10", "10"), ("11", "11"), ("12", "12")])
    guardian_email = models.EmailField(blank=True)
    student_email = models.EmailField(blank=True)
    usi = models.CharField("USI", max_length=10, blank=True)
    archived_date = models.DateField(null=True, blank=True)
    archive_reason = models.CharField(max_length=80, blank=True)

    objects = ActiveManager()
    everything = SchoolQuerySet.as_manager()

    class Meta:
        ordering = ["surname", "first_name"]
        unique_together = [("school", "student_number")]

    def __str__(self):
        return f"{self.surname}, {self.first_name}"


class Enrolment(SchoolOwned):
    ACTIVE, WITHDRAWN = "Active", "Withdrawn"
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="enrolments")
    offering = models.ForeignKey(CourseOffering, on_delete=models.CASCADE, related_name="enrolments")
    year_of_study = models.CharField(max_length=3, choices=[("1st", "1st"), ("2nd", "2nd")], default="1st")
    status = models.CharField(max_length=10, choices=[(ACTIVE, ACTIVE), (WITHDRAWN, WITHDRAWN)],
                              default=ACTIVE)
    scored = models.CharField(max_length=8, blank=True, choices=[("", "-"), ("Scored", "Scored"), ("Unscored", "Unscored")])
    # Scored VET paperwork: a student who elects NOT to do scored assessment that is on offer needs a signed consent form
    # (student, school, parent and provider); a scored student needs an assessment plan verified in VASS.
    consent_form_date = models.DateField("Consent form signed on", null=True, blank=True)
    assessment_plan_date = models.DateField("Assessment plan verified on", null=True, blank=True)
    vass_confirmed = models.BooleanField("Entered into VASS", default=False)
    vass_entered_date = models.DateField("Entered in VASS on", null=True, blank=True)
    vass_update_reason = models.CharField("VASS update needed", max_length=300, blank=True)
    withdrawn_date = models.DateField(null=True, blank=True)
    withdrawal_reason = models.CharField(max_length=200, blank=True)
    archived_date = models.DateField(null=True, blank=True)
    archive_reason = models.CharField(max_length=80, blank=True)

    objects = ActiveManager()
    everything = SchoolQuerySet.as_manager()

    class Meta:
        ordering = ["student__surname", "student__first_name"]
        constraints = [models.UniqueConstraint(fields=["school", "student", "offering", "year_of_study"],
                                               condition=models.Q(archived_date__isnull=True),
                                               name="one_live_enrolment_per_student_offering_year")]

    def __str__(self):
        return f"{self.student} - {self.offering}"

    # --- keeping the VASS list honest -------------------------------------------------------------------------
    # Once an enrolment has been ticked as entered in VASS, anything that changes what VASS should hold for it
    # (withdrawn or reinstated, moved to another offering, year of study changed, a unit added or removed) puts it
    # straight back on the VASS list with the reason. Reasons pile up until it is ticked again. An enrolment that
    # was never entered needs no reason: it all goes in together the first time.
    TRACKED = ("status", "offering_id", "year_of_study", "vass_confirmed", "vass_entered_date", "vass_update_reason",
               "withdrawn_date")

    @classmethod
    def from_db(cls, db, field_names, values):
        obj = super().from_db(db, field_names, values)
        obj._orig = {f: obj.__dict__[f] for f in cls.TRACKED if f in obj.__dict__}
        return obj

    def was_entered_in_vass(self):
        """Ticked at some point (older ticks have no date): it is in VASS, or was, and needs updating there."""
        return bool(self.vass_confirmed or self.vass_entered_date or self.vass_update_reason)

    def save(self, *args, **kwargs):
        import datetime
        orig = getattr(self, "_orig", None) if self.pk else None
        fields = kwargs.get("update_fields")
        touched = set()
        if orig is not None:
            def watching(name):
                return fields is None or name in fields
            ticked_now = self.vass_confirmed and not orig.get("vass_confirmed")
            if ticked_now:
                # ticking records the date, unless whoever saved set one on purpose; it clears the reasons
                if self.vass_entered_date == orig.get("vass_entered_date"):
                    self.vass_entered_date = datetime.date.today()
                    touched.add("vass_entered_date")
                if self.vass_update_reason:
                    self.vass_update_reason = ""
                    touched.add("vass_update_reason")
            elif orig.get("vass_confirmed") or orig.get("vass_entered_date") or orig.get("vass_update_reason"):
                reasons = []
                if watching("status") and orig.get("status") != self.status:
                    if self.status == self.WITHDRAWN:
                        when = self.withdrawn_date.strftime("%d/%m/%Y") if self.withdrawn_date else ""
                        reasons.append(f"Withdrawn {when} - withdraw in VASS" if when else "Withdrawn - withdraw in VASS")
                    elif orig.get("status") == self.WITHDRAWN:
                        reasons.append("Reinstated after withdrawal")
                if (watching("offering") or watching("offering_id")) and "offering_id" in orig and orig["offering_id"] != self.offering_id:
                    old = CourseOffering.objects.filter(pk=orig["offering_id"]).first()
                    reasons.append(f"Moved from {old or 'another offering'} to {self.offering}")
                if watching("year_of_study") and orig.get("year_of_study") != self.year_of_study:
                    reasons.append(f"Year of study {orig.get('year_of_study') or '?'} to {self.year_of_study}")
                if reasons:
                    existing = "" if orig.get("vass_confirmed") else (orig.get("vass_update_reason") or "")
                    self.vass_update_reason = "; ".join(filter(None, [existing, *reasons]))[:300]
                    self.vass_confirmed = False
                    touched |= {"vass_update_reason", "vass_confirmed"}
            if orig.get("vass_confirmed") and not self.vass_confirmed and not self.vass_update_reason \
                    and watching("vass_confirmed") and self.vass_entered_date is not None:
                self.vass_entered_date = None           # an untick with no reason is an undo: back to "not yet"
                touched.add("vass_entered_date")
        if fields is not None and touched:
            kwargs["update_fields"] = list(set(fields) | touched)
        super().save(*args, **kwargs)
        self._orig = {f: self.__dict__[f] for f in self.TRACKED if f in self.__dict__}


class AuditLog(models.Model):
    """Who changed what, when. Written by the views for every create/edit/delete."""
    when = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    school = models.ForeignKey(School, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=20)
    model = models.CharField(max_length=40)
    object_id = models.CharField(max_length=20)
    summary = models.CharField(max_length=300)
    reason = models.CharField(max_length=300, blank=True)        # why the change was made
    changes = models.JSONField(default=list, blank=True)         # [{"field", "old", "new"}, ...]

    class Meta:
        ordering = ["-when"]


class Invitation(models.Model):
    """One-time link that lets an invited person bind a Google or Microsoft
    identity to their account. Only a hash of the token is stored."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="invitations")
    token_hash = models.CharField(max_length=64, unique=True)
    created = models.DateTimeField(auto_now_add=True)
    expires = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    @staticmethod
    def hash_token(raw):
        import hashlib
        return hashlib.sha256(raw.encode()).hexdigest()

    @classmethod
    def create_for(cls, user, days=7):
        import secrets
        from datetime import timedelta
        from django.utils import timezone
        raw = secrets.token_urlsafe(32)
        inv = cls.objects.create(user=user, token_hash=cls.hash_token(raw),
                                 expires=timezone.now() + timedelta(days=days))
        return inv, raw

    @property
    def is_usable(self):
        from django.utils import timezone
        return self.used_at is None and self.expires > timezone.now() and self.user.is_active


class Unit(SchoolOwned):
    """A unit of competency taught in one course offering."""
    TYPES = [("", "-"), ("Core", "Core"), ("Elective", "Elective")]
    offering = models.ForeignKey(CourseOffering, on_delete=models.CASCADE, related_name="units")
    unit_code = models.CharField(max_length=30)
    unit_name = models.CharField(max_length=250)
    display_order = models.PositiveSmallIntegerField(null=True, blank=True)
    unit_type = models.CharField("Unit type", max_length=10, blank=True, choices=TYPES)
    nominal_hours = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["unit_code"]
        unique_together = [("school", "offering", "unit_code")]

    def __str__(self):
        return f"{self.unit_code} — {self.unit_name}"

    @property
    def sort_key(self):
        return (self.display_order is None, self.display_order or 0, self.unit_code)


class UnitResult(SchoolOwned):
    """One student's result for one unit. The row existing means the student is doing that unit; a blank
    result means not resulted yet."""
    CODES = [("", "-"), ("C", "C (competent)"), ("N", "N (not yet competent)"), ("W", "W (withdrawn)")]
    enrolment = models.ForeignKey(Enrolment, on_delete=models.CASCADE, related_name="results")
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="results")
    result_code = models.CharField("Result", max_length=1, blank=True, choices=CODES)
    date_entered = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=60, blank=True)
    vass_confirmed = models.BooleanField("Result entered into VASS", default=False)

    objects = ResultManager()
    everything = SchoolQuerySet.as_manager()

    class Meta:
        ordering = ["enrolment_id", "unit_id"]
        unique_together = [("school", "enrolment", "unit")]

    def __str__(self):
        return f"{self.enrolment.student} / {self.unit.unit_code}: {self.result_code or '-'}"


class ImportBatch(SchoolOwned):
    """One upload of a desktop-app workbook: previewed first, then applied (and possibly undone)."""
    PREVIEW, APPLIED, UNDONE, CANCELLED = "preview", "applied", "undone", "cancelled"
    STATUS_CHOICES = [(PREVIEW, "Waiting for confirmation"), (APPLIED, "Imported"),
                      (UNDONE, "Undone"), (CANCELLED, "Cancelled")]
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    filename = models.CharField(max_length=200)
    created = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PREVIEW)
    # Cleaned workbook rows, kept only while waiting for confirmation (emptied once applied or cancelled,
    # because they contain student details).
    parsed = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created"]


class ImportChange(SchoolOwned):
    """What an applied import did to one record, so the whole batch can be undone."""
    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="changes")
    model = models.CharField(max_length=30)        # e.g. "Student"
    object_id = models.BigIntegerField()
    action = models.CharField(max_length=10)       # "created" or "updated"
    previous = models.JSONField(default=dict, blank=True)   # field values before (updates only)
    after = models.JSONField(default=dict, blank=True)      # field values the import set (updates only)

    class Meta:
        ordering = ["id"]


class StudentNote(SchoolOwned):
    SOURCES = [("Mine", "My own observation"), ("Provider", "From a training provider")]
    CONCERNS = [("", "-"), ("Academic Concern", "Academic concern"),
                ("Behavioural Concern", "Behavioural concern"), ("Attendance Concern", "Attendance concern")]
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="notes")
    date = models.DateField(default=datetime.date.today)
    source = models.CharField(max_length=10, choices=SOURCES, default="Mine")
    provider = models.ForeignKey(Provider, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    category = models.CharField("Concern type", max_length=30, blank=True, choices=CONCERNS)
    text = models.TextField("Note", max_length=4000)
    parent_contacted = models.BooleanField(default=False)
    student_contacted = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created"]

    def __str__(self):
        return f"Note for {self.student} ({self.date})"


_tracking = {"paused": False}


from contextlib import contextmanager  # noqa: E402


@contextmanager
def units_not_tracked():
    """While importing a workbook the units come from records that were already entered together with their
    enrolments, so adding them must not put every enrolment back on the VASS list."""
    _tracking["paused"] = True
    try:
        yield
    finally:
        _tracking["paused"] = False


def flag_for_vass(enrolment_id, reason):
    """Put an already-entered enrolment back on the VASS list, with the reason."""
    if _tracking["paused"] and reason.startswith("Unit "):
        return
    e = Enrolment.objects.filter(pk=enrolment_id).first()
    if e is None or not e.was_entered_in_vass():
        return
    existing = "" if e.vass_confirmed else e.vass_update_reason
    e.vass_update_reason = "; ".join(filter(None, [existing, reason]))[:300]
    e.vass_confirmed = False
    e.save(update_fields=["vass_update_reason", "vass_confirmed"])


def _unit_code(result):
    from django.core.exceptions import ObjectDoesNotExist
    try:
        return result.unit.unit_code
    except ObjectDoesNotExist:
        return "a unit"


from django.db.models.signals import post_delete, post_save  # noqa: E402
from django.dispatch import receiver  # noqa: E402


@receiver(post_save, sender=UnitResult)
def _unit_added(sender, instance, created, **kwargs):
    if created:
        flag_for_vass(instance.enrolment_id, f"Unit added: {_unit_code(instance)}")


@receiver(post_delete, sender=UnitResult)
def _unit_removed(sender, instance, **kwargs):
    flag_for_vass(instance.enrolment_id, f"Unit removed: {_unit_code(instance)}")


class VassDeadline(SchoolOwned):
    """A date by which something has to be in VASS, which the coordinator enters each year (the dates change every
    year and come from VCAA, so none is built in)."""
    SCORED = [("", "All enrolments"), ("Scored", "Scored only"), ("Unscored", "Unscored only")]
    VE = [("", "Any VE classification"), ("VE1", "VE1"), ("VE2", "VE2"), ("VE3", "VE3")]
    label = models.CharField(max_length=120)
    due_date = models.DateField()
    scored_filter = models.CharField("Applies to", max_length=8, blank=True, choices=SCORED)
    ve_filter = models.CharField("VE classification", max_length=3, blank=True, choices=VE)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["due_date", "label"]

    def __str__(self):
        return self.label


class FeesTick(SchoolOwned):
    """The invoice department's tick that fees are organised for one enrolment. One per enrolment, so a student
    who carries on into next year's enrolment starts unticked again (it's a new invoice)."""
    enrolment = models.OneToOneField(Enrolment, on_delete=models.CASCADE, related_name="fees_tick")
    ticked_by = models.ForeignKey("core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ticked_on = models.DateField()


class CodeMapping(SchoolOwned):
    """What one provider's own word for a result means in the school's results (C, N, W, or 'no result yet').
    Config, not code: a new word from a provider is a row here."""
    MAPS_TO = [("C", "C (competent)"), ("N", "N (not yet competent)"), ("W", "W (withdrawn)"),
               ("", "Blank (doing the unit, no result yet)")]
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name="code_mappings")
    native_code = models.CharField("Provider's word", max_length=60)
    maps_to = models.CharField("Means", max_length=1, blank=True, choices=MAPS_TO)

    class Meta:
        ordering = ["provider__name", "native_code"]
        unique_together = [("school", "provider", "native_code")]

    def __str__(self):
        return f"{self.provider.name}: {self.native_code} -> {self.maps_to or 'blank'}"


class PdfImportBatch(SchoolOwned):
    """Rows read from provider PDFs, waiting for the coordinator to confirm. The PDFs themselves are never kept, and
    the rows (which name students) are emptied once the batch is applied or cancelled."""
    PREVIEW, APPLIED, CANCELLED = "preview", "applied", "cancelled"
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    provider = models.ForeignKey(Provider, null=True, on_delete=models.SET_NULL, related_name="+")
    report_format = models.CharField(max_length=20)
    created = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, default=PREVIEW)
    files = models.JSONField(default=list, blank=True)       # [{"name", "ok", "error", "course", "rows"}]
    rows = models.JSONField(default=list, blank=True)        # [{"course","student_id","student_name","unit","native"}]
    summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created"]


class AttendanceRecord(SchoolOwned):
    """One student's attendance at one class on one date. Tied to the enrolment (a student can be in two classes at
    once). Taken as a class roll: everyone starts Present and only exceptions are changed. A date with no record means
    no roll was taken, which is not the same as absent."""
    PRESENT, ABSENT, LATE, LEFT = "Present", "Absent", "Late", "Left Early"
    STATUSES = [(PRESENT, PRESENT), (ABSENT, ABSENT), (LATE, LATE), (LEFT, LEFT)]
    ATTENDED = (PRESENT, LATE, LEFT)
    enrolment = models.ForeignKey(Enrolment, on_delete=models.CASCADE, related_name="attendance")
    date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUSES, default=PRESENT)
    note = models.CharField(max_length=200, blank=True)
    taken_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    objects = ResultManager()                      # an archived enrolment's attendance is archived with it
    everything = SchoolQuerySet.as_manager()

    class Meta:
        ordering = ["-date", "enrolment_id"]
        constraints = [models.UniqueConstraint(fields=["school", "enrolment", "date"], name="one_record_per_enrolment_per_day")]

    def __str__(self):
        return f"{self.enrolment.student} {self.date} {self.status}"


class Flag(SchoolOwned):
    """Someone who can look but not change (or who just noticed something) flags a record for the coordinator, who
    looks into it and says whether it was changed. The person who raised it sees the outcome once and acknowledges it.
    Replaces emailing back and forth. A flag never edits the record it is about."""
    OPEN, RESOLVED = "Open", "Resolved"
    CHANGED, NOT_CHANGED = "Changed", "Not changed"
    RESOLUTIONS = [(CHANGED, CHANGED), (NOT_CHANGED, NOT_CHANGED)]
    entity = models.CharField(max_length=20)                 # students, enrolments, providers, ...
    record_id = models.PositiveIntegerField()
    record_label = models.CharField(max_length=250)          # what it was called when flagged (it may be deleted later)
    note = models.CharField(max_length=500)
    raised_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    raised_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, default=OPEN)
    resolution = models.CharField(max_length=12, blank=True, choices=RESOLUTIONS)
    resolution_reason = models.CharField(max_length=300, blank=True)
    resolved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)
    acknowledged = models.BooleanField(default=False)
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-raised_at", "-id"]

    def __str__(self):
        return f"Flag on {self.record_label}"


class TwoFactor(models.Model):
    """A person's authenticator-app second step. Not school data (one per login), so no row-level security.
    The secret is stored encrypted; recovery codes only as keyed hashes."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="twofactor")
    secret_enc = models.TextField()
    confirmed_at = models.DateTimeField(null=True, blank=True)     # set when the first code was proven
    last_step = models.BigIntegerField(default=0)                   # newest 30-second step used (no replays)
    failures = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    recovery_hashes = models.JSONField(default=list, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Two-step sign-in for {self.user}"


class AdminAccessLog(models.Model):
    """A record of platform-administrator actions: signing in to the admin site, every admin-site request, and every
    management command run on the server. Not school data (no school key, no row-level security) and append-only:
    the database refuses to change or remove a row. Raw database access by someone with the database's own
    credentials can't be seen from here; the host's own database audit log covers that."""
    when = models.DateTimeField(auto_now_add=True)
    actor = models.CharField(max_length=200)
    source = models.CharField(max_length=20)       # "sign-in", "admin site", "command"
    school_name = models.CharField(max_length=160, blank=True)
    summary = models.CharField(max_length=400)
    reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-when", "-id"]

    def __str__(self):
        return f"{self.when:%Y-%m-%d %H:%M} {self.actor}: {self.summary}"
