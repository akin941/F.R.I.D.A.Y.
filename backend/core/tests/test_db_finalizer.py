"""Phase 19 D4 (ADR-023): the session finalizer in `backend/conftest.py`
terminates other sessions only on a TEST database -- a `test_` name or
exactly the configured TEST NAME -- never a development or production one."""

import pytest
from django.db import connection

import conftest as root_conftest


@pytest.mark.parametrize(
    ("current", "test_name", "allowed"),
    [
        ("test_friday", None, True),
        ("test_friday_p19rc", "test_friday_p19rc", True),
        ("friday_ci", "friday_ci", True),  # a custom DJANGO_TEST_DATABASE_NAME
        ("friday", None, False),  # the development database
        ("friday", "test_friday", False),
        ("friday_test", "test_friday", False),
        ("", "", False),
        (None, None, False),
        ("friday", "", False),
    ],
)
def test_is_test_database(current, test_name, allowed):
    assert root_conftest.is_test_database(current, test_name) is allowed


@pytest.mark.django_db
def test_this_run_is_on_a_test_database():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        current = cursor.fetchone()[0]
    test_name = (connection.settings_dict.get("TEST") or {}).get("NAME")
    assert root_conftest.is_test_database(current, test_name)
