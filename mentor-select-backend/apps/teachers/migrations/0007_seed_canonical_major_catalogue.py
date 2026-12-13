from django.db import migrations


CANONICAL_MAJOR_NAMES = (
    "大数据技术",
    "动漫制作技术",
    "计算机网络技术",
    "人工智能技术应用",
    "软件技术",
    "数字媒体技术",
)


def seed_canonical_majors(apps, schema_editor):
    Major = apps.get_model("teachers", "Major")
    manager = Major.objects.using(schema_editor.connection.alias)
    for name in CANONICAL_MAJOR_NAMES:
        normalized = " ".join(name.strip().casefold().split())
        row = manager.filter(name=name).first()
        if row:
            if row.normalized_name != normalized and not manager.filter(normalized_name=normalized).exclude(pk=row.pk).exists():
                row.normalized_name = normalized
                row.save(update_fields=["normalized_name"])
            continue
        normalized_row = manager.filter(normalized_name=normalized).first()
        if normalized_row:
            # Canonicalize a legacy alias in place so existing teacher links
            # remain attached to the same primary key.
            if not manager.filter(name=name).exclude(pk=normalized_row.pk).exists():
                normalized_row.name = name
                normalized_row.save(update_fields=["name"])
            continue
        manager.create(name=name, normalized_name=normalized)


class Migration(migrations.Migration):
    dependencies = [("teachers", "0006_teacherprofile_contact_fields")]

    operations = [migrations.RunPython(seed_canonical_majors, migrations.RunPython.noop)]
