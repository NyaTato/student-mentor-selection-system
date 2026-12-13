from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("students", "0004_studentprofile_department"),
    ]

    operations = [
        migrations.AddField(
            model_name="studentprofile",
            name="email",
            field=models.EmailField(blank=True, max_length=254, null=True, verbose_name="邮箱"),
        ),
    ]
