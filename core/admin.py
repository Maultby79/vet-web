from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import AdminAccessLog, Cluster, Destination, School, User

# Deliberately NOT registered here: students, enrolments, providers, courses,
# offerings, campuses and audit entries. They are school-owned data behind
# row-level security, so the platform admin site cannot casually browse them.


@admin.register(User)
class VetUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (("VET Coordinator", {"fields": ("role", "school", "cluster")}),)
    list_display = ("username", "role", "school", "cluster", "is_active")


for m in (Cluster, Destination):
    admin.site.register(m)


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = ("name", "plan", "plan_ends", "plan_state", "cluster")
    list_filter = ("plan",)
    search_fields = ("name",)

    @admin.display(description="Plan state")
    def plan_state(self, obj):
        from .plan import state
        info = state(obj)
        if info["state"] == "open":
            return "open (no end date)"
        return f"{info['state']} ({info['days_left']} days left)" if info["days_left"] >= 0 \
            else f"{info['state']} (ended {-info['days_left']} days ago)"


@admin.register(AdminAccessLog)
class AdminAccessLogAdmin(admin.ModelAdmin):
    """Read-only. The database also refuses to change or remove these rows."""
    list_display = ("when", "actor", "source", "school_name", "summary", "reason")
    list_filter = ("source",)
    search_fields = ("actor", "summary", "school_name", "reason")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
