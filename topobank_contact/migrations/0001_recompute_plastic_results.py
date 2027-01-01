"""Have the results of plastic calculations computed again.

Since version 1.9.0, the contact area and the contact maps of calculations with
a hardness lacked the points that deform plastically. Marking the existing
results as deprecated makes TopoBank compute them again the next time they are
shown, and its custodian delete the old ones (except named ones).
"""

from django.db import migrations
from django.utils import timezone


def deprecate_plastic_results(apps, schema_editor):
    WorkflowResult = apps.get_model("analysis", "WorkflowResult")
    WorkflowResult.objects.filter(
        workflow_name="topobank_contact.boundary_element_method",
        kwargs__hardness__gt=0,
        deprecation_time__isnull=True,
    ).update(deprecation_time=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("analysis", "0064_backfill_subject_hash"),
    ]

    operations = [
        migrations.RunPython(deprecate_plastic_results, migrations.RunPython.noop),
    ]
