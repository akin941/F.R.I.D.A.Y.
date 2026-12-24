"""Kernel-only test settings (Phase 7 D1, ADR-026 decision 2): the test
settings (locmem cache, the per-process node signing key, the transport
guards) with every `apps.modules.*` pack filtered out of INSTALLED_APPS.

The kernel-only CI job (and `make test-kernel-only`) runs `manage.py check`,
`makemigrations --check` and `pytest` under these settings with
`backend/apps` physically removed: the kernel must import nothing from a
module pack and keep working without one."""

from .test import *  # noqa: F403

WORKSHOP_ENABLED = False
INSTALLED_APPS = [app for app in INSTALLED_APPS if not app.startswith("apps.modules.")]  # noqa: F405
