from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("data_desk", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="transferjob",
            name="target_fingerprint",
            field=models.CharField(blank=True, default="", max_length=64),
            preserve_default=False,
        ),
    ]
