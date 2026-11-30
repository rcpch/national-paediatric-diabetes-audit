"""
Set is_staff to is_superuser for every user.

Django admin access is restricted to superusers, so from this release
NPDAUser.save() keeps is_staff equal to is_superuser
(https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1565).
This brings existing users into line: staff who aren't superusers lose
is_staff, superusers who aren't staff gain it.

Each changed user gets a VisitActivity entry recording the change, as the user
change log does for flag changes made through save().

Reversing leaves both the flags and the entries as they are: the previous
values are recorded in the entries.
"""

from django.db import migrations
from django.db.models import F

# VisitActivity.CHANGED_ADMIN_FLAG ("Superuser or admin status changed"), the
# activity the user change log already uses for flag changes
CHANGED_ADMIN_FLAG = 13


def sync_is_staff_with_is_superuser(apps, schema_editor):
    NPDAUser = apps.get_model("npda", "NPDAUser")
    VisitActivity = apps.get_model("npda", "VisitActivity")

    # Lock the rows until the migration's transaction commits, so a save by
    # the previous revision (still serving during deploy) can't change the
    # flags between recording the change and making it.
    mismatched = NPDAUser.objects.select_for_update().exclude(
        is_staff=F("is_superuser")
    )
    changes = list(mismatched.values_list("pk", "is_staff", "is_superuser"))

    VisitActivity.objects.bulk_create(
        [
            VisitActivity(
                activity=CHANGED_ADMIN_FLAG,
                npdauser_id=pk,
                details=(
                    "is_staff set to match is_superuser (migration 0050): "
                    f"is_staff: {is_staff} -> {is_superuser}"
                ),
            )
            for pk, is_staff, is_superuser in changes
        ]
    )

    NPDAUser.objects.filter(pk__in=[pk for pk, _, _ in changes]).update(
        is_staff=F("is_superuser")
    )


class Migration(migrations.Migration):
    dependencies = [
        ("npda", "0049_drop_rcpch_user_flag_columns"),
    ]

    operations = [
        migrations.RunPython(
            sync_is_staff_with_is_superuser, migrations.RunPython.noop
        ),
    ]
