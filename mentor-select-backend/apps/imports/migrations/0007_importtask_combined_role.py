from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("imports", "0006_alter_importlog_status"),
    ]

    operations = [
        migrations.AlterField(
            model_name="importtask",
            name="role",
            field=models.PositiveSmallIntegerField(
                choices=[(1, "学生"), (2, "导师"), (3, "管理员"), (4, "学生与导师")],
                verbose_name="导入角色",
            ),
        ),
    ]
