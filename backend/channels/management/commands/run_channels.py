"""`manage.py run_channels` (Phase 16 D3): the long-running channels poller
(the `channels` compose service): Telegram long polls, and one websocket
session thread per Discord/Slack account (D4). `--once` runs one iteration
and exits (tests, a manual check); a streaming session it started is
stopped and joined before the exit, so its lock is released."""

import signal

from django.core.management.base import BaseCommand

from channels.runner import Runner


class Command(BaseCommand):
    help = (
        "Run every enabled channel account (Telegram polls, Discord/Slack sessions) until stopped."
    )

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run one iteration and exit.")

    def handle(self, *args, **options):
        runner = Runner()
        if options["once"]:
            outcomes = runner.run_once()
            runner.shutdown()
            self.stdout.write(f"polled {len(outcomes)} account(s)")
            return

        def _stop(signum, frame):
            runner.stop()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        self.stdout.write("channels poller started")
        runner.run()
        self.stdout.write("channels poller stopped")
