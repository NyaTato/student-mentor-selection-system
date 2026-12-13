from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("teachers", "0005_alter_teacherprofile_profile"),
    ]

    operations = [
        migrations.AddField(
            model_name="teacherprofile",
            name="phone",
            field=models.CharField(blank=True, max_length=20, null=True, verbose_name="电话号码"),
        ),
        migrations.AddField(
            model_name="teacherprofile",
            name="email",
            field=models.EmailField(blank=True, max_length=254, null=True, verbose_name="邮箱"),
        ),
    ]
