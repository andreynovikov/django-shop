from django.db import migrations, models


class Migration(migrations.Migration):
    """
    Renames Category.description to article in the code only, the column keeps its name: the workers of the previous code
    read it until they are all restarted
    """

    dependencies = [
        ('shop', '0322_searchquerystat_pages'),
    ]

    operations = [
        migrations.AlterField(
            model_name='category',
            name='description',
            field=models.TextField(blank=True, db_column='description', verbose_name='статья'),
        ),
        migrations.RenameField(
            model_name='category',
            old_name='description',
            new_name='article',
        ),
        migrations.AddField(
            model_name='category',
            name='seoarticle',
            field=models.TextField(blank=True, verbose_name='статья (SEO)'),
        ),
    ]
