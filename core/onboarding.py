"""Getting a new school started: a short checklist on the coordinator's dashboard (ticked from what is really in the
school's records, so it can't drift out of date) and a plain-language guide for anyone who signs in. Nothing here
stores student data; the only thing saved is whether the coordinator has hidden the checklist."""
from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import school_settings
from .models import Student, TwoFactor, User
from .views import needs, school_user_required


def steps(user):
    """The setup steps for a VET Coordinator, each with whether it is already done. Empty for everyone else."""
    if not user.has_cap("manage_users"):
        return []
    school = user.school
    has_twofa = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).exists()
    has_records = Student.objects.for_school(school).exists()
    has_colleague = User.objects.filter(school=school, role__in=User.SCHOOL_ROLES, is_superuser=False) \
        .exclude(pk=user.pk).exists()
    return [
        {"key": "twofa", "done": has_twofa, "title": "Turn on two-step sign-in for yourself",
         "why": "You can see every student's records, so your account needs the extra code from an authenticator app.",
         "url": reverse("twofa_setup"), "button": "Set it up"},
        {"key": "import", "done": has_records, "title": "Bring in your students",
         "why": "Upload a list from your student system (Excel or CSV) and match its columns. You see a preview first, "
                "nothing is saved until you confirm, and a whole upload can be undone.",
         "url": reverse("student_upload"), "button": "Upload students"},
        {"key": "staff", "done": has_colleague, "title": "Invite a colleague",
         "why": "Choose what they can see. You get a link to send them yourself; the system never sends email.",
         "url": reverse("staff_invite"), "button": "Invite someone"},
    ]


def checklist(user):
    """What the dashboard needs: the steps and how far along, or None when it should not be shown."""
    todo = steps(user)
    if not todo or school_settings.get(user.school)["setup_dismissed"]:
        return None
    done = sum(1 for s in todo if s["done"])
    return {"steps": todo, "done": done, "total": len(todo), "all_done": done == len(todo)}


@needs("manage_users")
@require_POST
def hide_setup(request):
    school_settings.save(request.user.school, {"setup_dismissed": True})
    messages.success(request, "Checklist hidden. The guide stays linked at the bottom of the left menu.")
    return redirect("home")


@school_user_required
def guide(request):
    from django.conf import settings
    return render(request, "core/guide.html", {"school": request.user.school, "invite_days": settings.INVITE_DAYS})
