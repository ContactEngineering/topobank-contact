from importlib import import_module

import pytest
from django.apps import apps
from topobank.analysis.models import WorkflowResult
from topobank.testing.factories import UserFactory

migration = import_module(
    "topobank_contact.migrations.0001_recompute_plastic_results"
)


@pytest.mark.django_db
def test_only_plastic_results_are_computed_again():
    user = UserFactory()

    def result(kwargs, name="topobank_contact.boundary_element_method"):
        return WorkflowResult.objects.create(
            workflow_name=name, kwargs=kwargs, created_by=user, task_state="su"
        )

    plastic = result({"hardness": 0.05, "nsteps": 10})
    others = [
        result({"hardness": None, "nsteps": 10}),
        result({"hardness": 0, "nsteps": 10}),
        result({"nsteps": 10}),
        result({"hardness": 0.05}, name="another.workflow"),
    ]

    migration.deprecate_plastic_results(apps, None)

    plastic.refresh_from_db()
    assert plastic.deprecation_time is not None
    for other in others:
        other.refresh_from_db()
        assert other.deprecation_time is None
