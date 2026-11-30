"""The step-free filter on the next-buses page (#15).

A rider turns it on or off with a button; a logged-in rider's choice is
saved with their account, so it's still on next time and on their other
devices. Without an account it lasts for the browser session.

With it on, the board keeps a route when admins marked the whole route
step-free, and otherwise only the arrivals of buses they marked step-free.
"""

from dataclasses import dataclass, replace

from .models import (
    AccessibleBus,
    AccessibleRoute,
    AccessibleVan,
    FilterChoice,
    bus_number,
)

SESSION_KEY = "step_free_only"


def wanted(request):
    """Whether this rider has the step-free filter on."""
    if request.user.is_authenticated:
        return FilterChoice.objects.filter(user=request.user, step_free_only=True).exists()
    return bool(request.session.get(SESSION_KEY, False))


def choose(request, on):
    """Turn the rider's step-free filter on or off, and remember it."""
    if request.user.is_authenticated:
        FilterChoice.objects.update_or_create(user=request.user, defaults={"step_free_only": on})
    else:
        request.session[SESSION_KEY] = on


@dataclass
class StepFree:
    board: object  # transit.next_buses.Board, with only step-free rows
    hidden: int  # rows of the full board the filter took out
    anything_marked: bool  # False until an admin marks a route or a bus
    vans: list  # AccessibleVan, the ones riders are shown


def step_free(board):
    """The board with only what a rider who needs step-free travel can
    board, and what the page says around it."""
    routes = set(AccessibleRoute.objects.values_list("route_id", flat=True))
    buses = set(AccessibleBus.objects.values_list("number", flat=True))
    rows = [row for row in (_step_free_row(row, routes, buses) for row in board.rows) if row is not None]
    rows.sort(key=lambda row: (row.soonest, row.name))
    return StepFree(
        board=replace(board, rows=rows),
        hidden=len(board.rows) - len(rows),
        anything_marked=bool(routes or buses),
        vans=shown_vans(),
    )


def shown_vans():
    """The accessible vans riders are shown, with how to book them."""
    return list(AccessibleVan.objects.filter(shown=True))


def _step_free_row(row, routes, buses):
    """The row with only step-free buses, or None when it has none."""
    if row.route_id in routes:
        return replace(row, step_free="route")
    keep = [i for i, name in enumerate(row.bus_names) if bus_number(name) in buses]
    if not keep:
        return None
    # Our prediction, and how long ago the bus was seen, are for the row's
    # soonest bus. When the filter took that bus out, they'd be about a bus
    # the rider can't board.
    same_soonest = keep[0] == 0
    official = [row.official[i] for i in keep]
    return replace(
        row,
        official=official,
        bus_names=[row.bus_names[i] for i in keep],
        step_free="bus",
        ours=row.ours if same_soonest else None,
        last_seen=row.last_seen if same_soonest else None,
        ours_hidden=row.ours_hidden if same_soonest else False,
        ours_for_other_bus=not same_soonest and (row.ours is not None or row.ours_hidden),
        cushions={minute: cushion for minute, cushion in row.cushions.items() if minute in official},
    )
