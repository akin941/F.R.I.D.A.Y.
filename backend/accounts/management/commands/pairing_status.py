"""Print, as one line of JSON, whether a browser is paired yet (Phase 23).

`make friday`, `make friday-brain` and `make friday-pair` ask this to choose
the owner's next step. Reads only, changes and audits nothing, and prints a
count and two yes/no answers -- never a name, an address or an id:

    {"browsers": 0, "local_pin": true, "owner": true}
"""

import json

from django.core.management.base import BaseCommand

from accounts.devices import pairing_status


class Command(BaseCommand):
    help = "Print how many browsers are paired (counts only, one line of JSON)."

    def handle(self, *args, **options):
        self.stdout.write(json.dumps(pairing_status(), sort_keys=True))
