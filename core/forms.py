from django import forms

from .models import (Campus, Course, CourseOffering, Enrolment, Provider, Rto, Student, StudentNote, Unit,
                     VassDeadline)


class SchoolForm(forms.ModelForm):
    """Base form: every foreign-key choice is limited to the user's own school,
    so a forged POST cannot attach a record to another school's data."""

    def __init__(self, *args, school=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.school = school
        if school is not None and self.instance.school_id is None:
            self.instance.school = school
        for name, field in self.fields.items():
            if isinstance(field, forms.ModelChoiceField):
                model = field.queryset.model
                if hasattr(model.objects, "for_school"):
                    field.queryset = model.objects.for_school(school)
                elif name == "destination":
                    cluster = school.cluster if school else None
                    field.queryset = model.objects.filter(cluster=cluster) if cluster else model.objects.none()

    def _drop_destination_if_none_to_pick(self):
        """Cluster destinations are optional. A school with none to choose from isn't shown the field at all."""
        field = self.fields.get("destination")
        if field is not None and not field.queryset.exists():
            del self.fields["destination"]

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.school = self.school
        if commit:
            obj.save()
        return obj

    def _get_validation_exclusions(self):
        # school isn't a form field, but it's part of every school-scoped uniqueness rule (school + code ...), so it
        # must not be excluded or a duplicate would reach the database and crash instead of showing an error.
        exclude = super()._get_validation_exclusions()
        exclude.discard("school")
        exclude.discard("archived_date")        # part of the "one live enrolment" rule
        return exclude

    def validate_unique(self):
        # school is set in save(), not a form field, so enforce school-scoped
        # uniqueness here for a friendly error rather than an IntegrityError.
        self.instance.school = self.school
        super().validate_unique()


class ProviderForm(SchoolForm):
    """Where a provider is is what builds the bus numbers: its name, the campus if the class is at one, and the
    suburb. A provider at the school itself needs no suburb because nobody travels."""
    class Meta:
        model = Provider
        fields = ["name", "abbreviation", "location", "is_local", "destination"]
        labels = {"location": "Suburb"}
        help_texts = {"location": "The suburb the class is held in, for example Geelong. Bus numbers are built from "
                                  "this, the provider's name and its campus.",
                      "destination": "Only needed if your cluster has agreed destination names."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drop_destination_if_none_to_pick()

    def clean(self):
        data = super().clean()
        if not data.get("is_local") and not (data.get("location") or "").strip() and "location" not in self.errors:
            self.add_error("location", "Add the suburb, so this provider shows up in the bus numbers. "
                                       "(Tick Local if the class is at your own school.)")
        return data


class RtoForm(SchoolForm):
    class Meta:
        model = Rto
        fields = ["name", "rto_code"]


class CourseForm(SchoolForm):
    class Meta:
        model = Course
        fields = ["code", "name"]


class CampusForm(SchoolForm):
    class Meta:
        model = Campus
        fields = ["provider", "name", "location", "destination"]
        labels = {"location": "Suburb"}
        help_texts = {"location": "Only if this campus is in a different suburb from the provider's. Leave it blank to "
                                  "use the provider's.",
                      "destination": "Only needed if your cluster has agreed destination names."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drop_destination_if_none_to_pick()


class OfferingForm(SchoolForm):
    class Meta:
        model = CourseOffering
        fields = ["course", "provider", "rto", "campus", "schedule_day", "session",
                  "ve_classification", "scored_sequence"]

    def clean(self):
        data = super().clean()
        provider, campus = data.get("provider"), data.get("campus")
        if provider and campus and campus.provider_id != provider.id:
            self.add_error("campus", "That campus belongs to a different provider.")
        return data


class StudentForm(SchoolForm):
    class Meta:
        model = Student
        fields = ["student_number", "surname", "first_name", "year_level",
                  "guardian_email", "student_email", "usi"]

    def clean_student_number(self):
        number = self.cleaned_data["student_number"]
        if self.school is not None and Student.everything.for_school(self.school).filter(
                archived_date__isnull=False, student_number__iexact=number).exists():
            raise forms.ValidationError("That number belongs to an archived student. Restore them from the Archive "
                                        "tab instead of adding them again.")
        return number


class EnrolmentForm(SchoolForm):
    class Meta:
        model = Enrolment
        fields = ["student", "offering", "year_of_study", "status", "scored", "consent_form_date",
                  "assessment_plan_date", "vass_confirmed", "withdrawn_date", "withdrawal_reason"]
        widgets = {"consent_form_date": forms.DateInput(attrs={"type": "date"}),
                   "assessment_plan_date": forms.DateInput(attrs={"type": "date"})}

    def clean(self):
        data = super().clean()
        if data.get("status") == Enrolment.WITHDRAWN and not (data.get("withdrawn_date") and data.get("withdrawal_reason")):
            self.add_error("status", "To withdraw a student give the date and a reason, or use the Withdraw button "
                                     "(it also writes the student note).")
        return data


class NoteForm(SchoolForm):
    class Meta:
        model = StudentNote
        fields = ["date", "source", "provider", "category", "text", "parent_contacted", "student_contacted"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}),
                   "text": forms.Textarea(attrs={"rows": 5, "style": "width:100%;max-width:640px"})}

    def clean(self):
        data = super().clean()
        if data.get("source") == "Mine" and data.get("provider"):
            self.add_error("provider", "Leave this empty for your own observations.")
        return data


class UnitForm(SchoolForm):
    class Meta:
        model = Unit
        fields = ["offering", "unit_code", "unit_name", "display_order", "unit_type", "nominal_hours"]


class VassDeadlineForm(SchoolForm):
    class Meta:
        model = VassDeadline
        fields = ["label", "due_date", "scored_filter", "ve_filter", "note"]
        widgets = {"due_date": forms.DateInput(attrs={"type": "date"})}
