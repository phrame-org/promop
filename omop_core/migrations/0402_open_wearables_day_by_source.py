from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("omop_core", "0401_remove_wearable_height_field"),
    ]

    operations = [
        migrations.AddField(
            model_name="openwearablesday",
            name="by_source",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
