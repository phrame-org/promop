"""Self-signup from PROMOP's own pages verifies in PROMOP (not the phr portal),
and the sign-up organization is named PHRAME."""
from __future__ import annotations

import importlib
import re

import pytest
from django.apps import apps
from rest_framework.test import APIClient

from omop_core.models import Organization
from tests.factories import OrganizationFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_throttles():
    from django.core.cache import cache
    cache.clear()
    yield
    cache.clear()


def _signup(slug, **extra):
    return APIClient().post(f"/api/v1/orgs/{slug}/patient-signup/", {
        "email": "pat@example.com", "password": "a-long-enough-pass-42",
        "given_name": "Pat", "family_name": "Lee", **extra,
    }, format="json")


def _link(mailoutbox):
    return re.search(r"https?://\S+", mailoutbox[-1].body).group(0)


def test_own_app_signup_gets_a_link_to_promop_not_the_phr_portal(settings, mailoutbox):
    OrganizationFactory(slug="phr", name="PHRAME", allows_patient_signup=True)
    settings.FAMILY_AUTH_APP_URLS = ["phr=https://phr.test"]
    settings.APP_BASE_URL = "https://promop.test"
    assert _signup("phr", own_app=True).status_code == 201
    message = mailoutbox[-1]
    assert _link(mailoutbox).startswith("https://promop.test/verify-email?token=")
    assert "HealthKey" not in message.body and "HealthKey" not in message.subject
    assert message.body.rstrip().endswith("— The PROMOP team")


def test_signup_without_the_flag_still_goes_to_the_phr_portal(settings, mailoutbox):
    OrganizationFactory(slug="phr", name="PHRAME", allows_patient_signup=True)
    settings.FAMILY_AUTH_APP_URLS = ["phr=https://phr.test"]
    assert _signup("phr").status_code == 201
    assert _link(mailoutbox).startswith("https://phr.test/verify-email?token=")
    assert mailoutbox[-1].body.rstrip().endswith("— PHRAME")


def test_a_non_true_flag_is_ignored(settings, mailoutbox):
    OrganizationFactory(slug="phr", name="PHRAME", allows_patient_signup=True)
    settings.FAMILY_AUTH_APP_URLS = ["phr=https://phr.test"]
    assert _signup("phr", own_app="no").status_code == 201
    assert _link(mailoutbox).startswith("https://phr.test/")


def test_resend_from_promop_uses_the_own_app_link(settings, mailoutbox):
    from patient_portal.models import Identity
    OrganizationFactory(slug="phr", name="PHRAME", allows_patient_signup=True)
    settings.FAMILY_AUTH_APP_URLS = ["phr=https://phr.test"]
    settings.APP_BASE_URL = "https://promop.test"
    assert _signup("phr").status_code == 201
    client = APIClient()
    client.force_authenticate(Identity.objects.get(email="pat@example.com"))
    assert client.post("/api/v1/auth/verify-email/resend/", {"own_app": True}, format="json").status_code == 200
    assert _link(mailoutbox).startswith("https://promop.test/verify-email?token=")


def test_migration_renames_only_the_phr_org_and_is_idempotent():
    migration = importlib.import_module("omop_core.migrations.0384_rename_phr_org_to_phrame")
    phr = OrganizationFactory(slug="phr", name="HealthKey PHR")
    other = OrganizationFactory(slug="other-org", name="HealthKey PHR")
    renamed = OrganizationFactory(slug="synthea-fl", name="Synthea FL")
    migration.rename(apps, None)
    migration.rename(apps, None)
    assert Organization.objects.get(pk=phr.pk).name == "PHRAME"
    assert Organization.objects.get(pk=other.pk).name == "HealthKey PHR"
    assert Organization.objects.get(pk=renamed.pk).name == "Synthea FL"
