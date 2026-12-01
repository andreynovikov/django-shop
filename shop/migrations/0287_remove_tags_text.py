from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0286_copy_tags'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='product',
            name='tags_text',
        ),
        migrations.RemoveField(
            model_name='shopuser',
            name='tags_text',
        ),
    ]
