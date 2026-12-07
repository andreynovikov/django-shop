"""
The sizes in pixels of a product's image, big image and additional images, which the API sends with the images, so
that the storefronts show a small image at its own size rather than stretched. Product.save() and ProductImage.save()
keep them; this fills them for the images there are, from the files on the disk (some 16 seconds for 12,000 products
and their images). Images whose file is missing or no image are left without.
"""
from django.core.files.images import get_image_dimensions
from django.core.files.storage import default_storage
from django.db import migrations, models

BATCH_SIZE = 1000


def size(name):
    try:
        return get_image_dimensions(default_storage.path(name))
    except (OSError, ValueError):
        return None, None


def fill(model, fields):
    """ The sizes of the images of the model's fields: [(image field, width field, height field)] """
    batch = []
    names = [field for field, _, _ in fields]
    sizes = [size_field for _, *size_fields in fields for size_field in size_fields]
    for instance in model.objects.only('id', *names).iterator(chunk_size=BATCH_SIZE):
        changed = False
        for field, width_field, height_field in fields:
            name = getattr(instance, field).name
            width, height = size(name) if name else (None, None)
            if width and height:
                setattr(instance, width_field, width)
                setattr(instance, height_field, height)
                changed = True
        if changed:
            batch.append(instance)
        if len(batch) >= BATCH_SIZE:
            model.objects.bulk_update(batch, sizes)
            batch = []
    if batch:
        model.objects.bulk_update(batch, sizes)


def fill_image_sizes(apps, schema_editor):
    fill(apps.get_model('shop', 'Product'), [('image', 'image_width', 'image_height'),
                                             ('big_image', 'big_image_width', 'big_image_height')])
    fill(apps.get_model('shop', 'ProductImage'), [('image', 'width', 'height')])


class Migration(migrations.Migration):
    # The columns are added at once, and each batch is committed by itself: in one transaction, the lock of adding
    # them would keep the products from being read until every file is read
    atomic = False

    dependencies = [
        ('shop', '0293_metrika_health_checks'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='image_width',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, verbose_name='ширина изображения'),
        ),
        migrations.AddField(
            model_name='product',
            name='image_height',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, verbose_name='высота изображения'),
        ),
        migrations.AddField(
            model_name='product',
            name='big_image_width',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, verbose_name='ширина большого изображения'),
        ),
        migrations.AddField(
            model_name='product',
            name='big_image_height',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, verbose_name='высота большого изображения'),
        ),
        migrations.AddField(
            model_name='productimage',
            name='width',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, verbose_name='ширина'),
        ),
        migrations.AddField(
            model_name='productimage',
            name='height',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True, verbose_name='высота'),
        ),
        migrations.RunPython(fill_image_sizes, migrations.RunPython.noop),
    ]
