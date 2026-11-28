import core.models
import django.contrib.gis.db.models.fields
from django.contrib.gis.geos import Point
from django.db import migrations, models


def backfill_tag_locations(apps, schema_editor):
    Tag = apps.get_model("core", "Tag")
    tags = list(Tag.objects.filter(location__isnull=True))
    for tag in tags:
        tag.location = Point(float(tag.longitude), float(tag.latitude), srid=4326)
    if tags:
        Tag.objects.bulk_update(tags, ["location"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_alter_tag_latitude_alter_tag_longitude_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="AuditLog",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("level", models.CharField(db_index=True, max_length=16)),
                ("logger_name", models.CharField(default="locus", max_length=64)),
                ("message", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
            ],
            options={
                "ordering": ["-created_at", "-id"],
            },
        ),
        migrations.AlterField(
            model_name="userprofile",
            name="storage_quota_mb",
            field=models.PositiveIntegerField(
                default=core.models.default_storage_quota_mb,
                help_text="Maximum storage space (in MB) allowed for this user's uploaded media.",
            ),
        ),
        migrations.AddField(
            model_name="tag",
            name="location",
            field=django.contrib.gis.db.models.fields.PointField(
                geography=True,
                help_text="PostGIS WGS84 geography point (lon, lat), kept in sync with latitude/longitude.",
                null=True,
                srid=4326,
            ),
        ),
        migrations.RunPython(backfill_tag_locations, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="tag",
            name="location",
            field=django.contrib.gis.db.models.fields.PointField(
                geography=True,
                help_text="PostGIS WGS84 geography point (lon, lat), kept in sync with latitude/longitude.",
                srid=4326,
            ),
        ),
    ]
