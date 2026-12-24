"""Boot-time check of the poll triggers' seen window (Phase 20 D5, ADR-024
decision 5): `FLOWS_POLL_SEEN_MAX` must hold at least ten times the largest
list of every pollable read, so an item still inside a read's window can
never fall out of the seen set and fire again. Error-level: a server
configured below it does not boot. Runs after every app is ready, so the
connectors' read tools are registered."""

from django.core.checks import Error, register


@register()
def check_poll_seen_window(app_configs=None, **kwargs):
    from flows.polling import seen_window_problems

    problems = seen_window_problems()
    if not problems:
        return []
    return [
        Error(
            "FLOWS_POLL_SEEN_MAX must be at least 10 x max_items of every pollable read: "
            + ", ".join(problems),
            id="flows.E001",
        )
    ]
