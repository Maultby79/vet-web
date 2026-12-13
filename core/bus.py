"""Bus numbers: counts of active enrolments per place students travel to, day and session.

A place is built from the provider's name, its campus if the class is at one, and the suburb (the campus's own
suburb if it has one, otherwise the provider's). That is all a school needs to fill in. A cluster destination, when a
school's provider or campus has been matched to one, takes over as the name so schools in a cluster line up on the
same wording.

Aggregates only. This module returns COUNTS, never student rows, so a cluster
coordinator's view cannot leak student details even by accident.
"""
from collections import defaultdict

from django.db.models import Count

from .models import WEEKDAYS, Enrolment
from .tenancy import use_school

DAY_ORDER = {d: i for i, d in enumerate(WEEKDAYS)}
SESSION_ORDER = {"AM": 0, "PM": 1, "": 2}
NO_SUBURB = "no suburb set"


def place_of(provider_name, provider_suburb, campus_name, campus_suburb):
    """(shown name, grouping key, has a suburb) for where a class is held."""
    name = provider_name + (f" - {campus_name}" if campus_name else "")
    suburb = (campus_suburb or "").strip() or (provider_suburb or "").strip()
    shown = f"{name} ({suburb or NO_SUBURB})"
    return shown, ("p", name.casefold(), suburb.casefold()), bool(suburb)


def bus_table(schools, destinations):
    """Return the bus table for the given schools.

    ``destinations`` is the iterable of Destination rows that count (a cluster's
    own; may be empty). Each place is named from its provider, campus and suburb, unless the provider or campus is
    matched to one of these destinations. A place with no suburb (and no matched destination) is flagged
    ``unmapped`` rather than silently dropped, so the school knows to add one.
    """
    schools = list(schools)
    dest_names = {d.id: d.name for d in destinations}
    # The database only lets a session see one school's rows at a time, so the
    # counts are gathered school by school and only the numbers are kept.
    rows = []
    for school in schools:
        with use_school(school):
            rows.extend(list(
                Enrolment.objects.filter(
                    status=Enrolment.ACTIVE,
                    offering__schedule_day__in=WEEKDAYS,
                    offering__provider__is_local=False,
                )
                .values("school_id", "offering__campus__destination_id", "offering__provider__destination_id",
                        "offering__provider__name", "offering__provider__location",
                        "offering__campus__name", "offering__campus__location",
                        "offering__schedule_day", "offering__session")
                .annotate(n=Count("id"))
            ))
    grid = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    shown = {}          # grouping key -> (name to show, needs a suburb)
    for r in rows:
        dest = r["offering__campus__destination_id"] or r["offering__provider__destination_id"]
        if dest in dest_names:
            key, shown[key] = ("d", dest), (dest_names[dest], False)
        else:
            name, key, has_suburb = place_of(r["offering__provider__name"], r["offering__provider__location"],
                                             r["offering__campus__name"], r["offering__campus__location"])
            shown.setdefault(key, (name, not has_suburb))
        slot = (r["offering__schedule_day"], r["offering__session"])
        grid[slot][key][r["school_id"]] += r["n"]

    slots = []
    for slot in sorted(grid, key=lambda s: (DAY_ORDER[s[0]], SESSION_ORDER.get(s[1], 2))):
        day, session = slot
        label = f"{day} {session}" if session else f"{day} (no session set)"
        out_rows = []
        for dest in sorted(grid[slot], key=lambda k: (shown[k][1], shown[k][0].lower())):
            counts = {s.id: grid[slot][dest].get(s.id, 0) for s in schools}
            out_rows.append({
                "destination": shown[dest][0],
                "unmapped": shown[dest][1],
                "counts": [counts[s.id] for s in schools],
                "total": sum(counts.values()),
            })
        slots.append({
            "label": label,
            "rows": out_rows,
            "school_totals": [sum(r["counts"][i] for r in out_rows) for i in range(len(schools))],
            "total": sum(r["total"] for r in out_rows),
        })
    return {"schools": schools, "slots": slots}
