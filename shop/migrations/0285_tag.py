import django_tagulous.models.fields
import django_tagulous.models.models
from django.db import migrations, models


class Migration(migrations.Migration):
    """
    Tags of customers and products become tagulous tags. The tag strings stay as tags_text until 0286 has copied
    them, and 0287 drops them: separate migrations, as PostgreSQL won't alter a table in the transaction that has
    filled its many-to-many rows.
    """

    dependencies = [
        ('shop', '0284_posterminal_fiscal_operator'),
    ]

    operations = [
        migrations.CreateModel(
            name='Tag',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=255, unique=True)),
                ('slug', models.SlugField()),
                ('count', models.IntegerField(default=0, help_text='Internal counter of how many times this tag is in use')),
                ('protected', models.BooleanField(default=False, help_text='Will not be deleted when the count reaches 0')),
            ],
            options={
                'verbose_name': 'тег',
                'verbose_name_plural': 'теги',
                'ordering': ('name',),
                'abstract': False,
                'unique_together': {('slug',)},
            },
            bases=(django_tagulous.models.models.BaseTagModel, models.Model),
        ),
        migrations.RenameField(
            model_name='product',
            old_name='tags',
            new_name='tags_text',
        ),
        migrations.RenameField(
            model_name='shopuser',
            old_name='tags',
            new_name='tags_text',
        ),
        migrations.AddField(
            model_name='product',
            name='tags',
            field=django_tagulous.models.fields.TagField(_set_tag_meta=True, blank=True, help_text='через запятую', protect_all=True, related_name='products', space_delimiter=False, to='shop.tag', verbose_name='теги'),
        ),
        migrations.AddField(
            model_name='shopuser',
            name='tags',
            field=django_tagulous.models.fields.TagField(_set_tag_meta=True, blank=True, help_text='через запятую', protect_all=True, related_name='users', space_delimiter=False, to='shop.tag', verbose_name='теги'),
        ),
    ]
