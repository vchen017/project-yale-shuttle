from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0004_tripnotification_alert_facts"),
    ]

    operations = [
        migrations.AddField(
            model_name="tripnotification",
            name="bus_due",
            field=models.DateTimeField(
                blank=True,
                help_text=(
                    "When the alerted bus itself was predicted to reach the stop, as the watch "
                    "computed it when it decided to send (#212). The nightly scoring checks the "
                    "recorded arrival closest to this, so an earlier bus on bunched service "
                    "doesn't score a good alert as missed; rows without it fall back to the "
                    "first arrival from the time to leave on."
                ),
                null=True,
            ),
        ),
    ]
