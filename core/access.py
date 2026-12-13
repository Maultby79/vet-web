"""Looking up what a school's roles include, and which released features it has switched on."""
from . import permissions
from .tenancy import use_school


def school_access(school):
    """(role -> features the school set for it, released features the school switched on)."""
    from .models import RoleSetting
    with use_school(school):
        overrides = {r.role: set(r.features) for r in RoleSetting.objects.filter(school=school)}
    return overrides, set(school.enabled_features or [])


def available(school):
    """Features a school can currently use or hand out: all except released ones it hasn't switched on."""
    return set(permissions.CAPABILITIES) - permissions.hidden_features(school.enabled_features)


def role_bundle(school, role, overrides=None):
    """The features a role has at this school (custom bundle if set, else standard), limited to what's available."""
    overrides = school_access(school)[0] if overrides is None else overrides
    base = overrides.get(role, set(permissions.ROLE_PRESETS.get(role, set())))
    return {f for f in base if f in permissions.CAPABILITIES} & available(school)


def standard_bundle(role):
    return {f for f in permissions.ROLE_PRESETS.get(role, set()) if f in permissions.CAPABILITIES}


def save_role_bundle(school, role, features):
    """Store a school's version of a role; delete the override when it matches the standard one."""
    from .models import RoleSetting
    features = set(features) & set(permissions.CAPABILITIES)
    hidden = permissions.hidden_features(school.enabled_features)
    # Complete what each ticked feature needs, but a released feature the school hasn't switched on yet must not
    # bring its dependencies back (that would undo what the coordinator just removed from the role).
    features = permissions.close(features - hidden) | (features & hidden)
    with use_school(school):
        if features == standard_bundle(role):
            RoleSetting.objects.filter(school=school, role=role).delete()
        else:
            RoleSetting.objects.update_or_create(school=school, role=role, defaults={"features": sorted(features)})
