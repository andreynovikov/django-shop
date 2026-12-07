"""
The files of media/products/ that no record links to. The product admin uploads a product's images under the folder
of the manufacturer it has then (see shop/models/product.py):

    products/<manufacturer code>/<code>.jpg                 Product.image
    products/<manufacturer code>/<code>.b.jpg               Product.big_image
    products/<manufacturer code>/<code>/<code>_<n>.jpg      ProductImage, the additional images

A file of such a name is linked to the product of the code, in whichever manufacturer's folder: an image or a big
image when the product has none, additional images, in the order of <n>, when it has none at all. Of several files
for one field, the one in the folder of the product's manufacturer, then a .jpg, wins. A field that names a file
missing from the disk counts as set, but the files that could replace it are kept. Such missing files of the
products' images are listed as well, for the products to get new ones in the admin.

The other files are unused: of no product, of a product that has another image, or of no such name. A file stays
when any file field links to it or any text does, as the file manager's "where used" finds them: '/products/...',
with or without /media/ and a host before it.

Lists the changes; --apply links the files, deletes the unused ones and the folders that they leave empty. The daily
media snapshots of backup_db keep what it deletes.
"""
import os
import re
from collections import defaultdict
from urllib.parse import unquote

from django.apps import apps
from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, models, transaction

from shop.models import ImportRun, Product, ProductImage
from shop.models.product import image_size
from shop.revalidation import revalidate_products

FOLDER = 'products'
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
TEXT_LINK = re.compile(rf'/({FOLDER}/[^\s"\'<>()?#\\]+)')


def linked_files():
    """ The names that file fields hold, and the paths under products/ that text fields link to """
    names, texts = set(), set()
    excluded = {label.lower() for label in getattr(settings, 'FILEMANAGER_USAGE_EXCLUDE', ())}
    tables = set(connection.introspection.table_names())
    for model in apps.get_models():
        opts = model._meta
        if opts.proxy or opts.db_table not in tables or opts.app_label in excluded or opts.label_lower in excluded:
            continue
        for field in opts.concrete_fields:
            if isinstance(field, models.FileField):
                names.update(model._default_manager.exclude(**{field.name: ''}).exclude(**{field.name: None})
                             .values_list(field.name, flat=True))
            elif isinstance(field, models.TextField):
                for text in model._default_manager.filter(**{f'{field.name}__contains': f'/{FOLDER}/'}).values_list(field.name, flat=True):
                    texts.update(unquote(path) for path in TEXT_LINK.findall(text))
    return names, texts


def product_files():
    """ The names of the files under products/, as file fields hold them """
    root = default_storage.path(FOLDER)
    found = []
    for directory, _, files in os.walk(root):
        relative = os.path.relpath(directory, default_storage.path(''))
        found.extend('/'.join([*relative.split(os.sep), name]) for name in files)
    return sorted(found)


def parse(name):
    """ (field, product code, manufacturer folder, order) of a file of a product image name, or None """
    parts = name.split('/')
    stem, extension = os.path.splitext(parts[-1])
    if extension.lower() not in IMAGE_EXTENSIONS or parts[0] != FOLDER:
        return None
    if len(parts) == 3:
        if stem.endswith('.b'):
            return 'big_image', stem[:-2], parts[1], None
        return 'image', stem, parts[1], None
    if len(parts) == 4:
        code = parts[2]
        match = re.fullmatch(rf'{re.escape(code)}_(\d+)', stem)
        if match:
            return 'images', code, parts[1], int(match[1])
    return None


def exists(name):
    return bool(name) and os.path.isfile(default_storage.path(name))


class Command(BaseCommand):
    help = ('Links the files of media/products/ named after products to the products without such images, and lists '
            'the unused files. Changes nothing unless --apply, which links them and deletes the unused files.')

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='link the files and delete the unused ones')

    def handle(self, *args, apply=False, **options):
        if apply and ImportRun.running():
            raise CommandError('The 1C import is running, and products can\'t be saved until it ends')

        names, texts = linked_files()
        products = {
            product.code: product
            for product in Product.objects.select_related('manufacturer').only('code', 'image', 'big_image', 'manufacturer__code')
        }
        extras = defaultdict(list)  # {product id: names of its additional images}
        for product_id, name in ProductImage.objects.values_list('product_id', 'image'):
            extras[product_id].append(name)

        missing = defaultdict(list)  # {name: the images of products that it is}, of the files missing from the disk
        codes = {}
        for product in products.values():
            codes[product.pk] = product.code
            for field, what in (('image', 'image'), ('big_image', 'big image')):
                name = getattr(product, field).name
                if name and not exists(name):
                    missing[name].append(f'{what} of {product.code}')
        for product_id, images in extras.items():
            for name in images:
                if not exists(name):
                    missing[name].append(f'additional image of {codes[product_id]}')

        candidates = defaultdict(list)  # {(product, field): [(folder, order, name)]}
        unused = {}  # {name: why}
        kept = {}  # {name: why}, of the files that would be unused
        for name in product_files():
            if name in names or name in texts:
                continue
            parsed = parse(name)
            if parsed is None:
                unused[name] = 'not a product image name'
                continue
            field, code, folder, order = parsed
            product = products.get(code)
            if product is None:
                unused[name] = f'no product {code}'
                continue
            if field == 'images':
                current = extras.get(product.pk, [])
                if current and any(other not in missing for other in current):
                    unused[name] = f'{code} has other additional images'
                    continue
                if current:
                    kept[name] = f'the additional images of {code} are missing: {", ".join(current)}'
                    continue
            else:
                current = getattr(product, field).name
                if current and current not in missing:
                    unused[name] = f'{code} has another {"big image" if field == "big_image" else "image"}, {current}'
                    continue
                if current:
                    kept[name] = f'the {"big image" if field == "big_image" else "image"} of {code} is missing: {current}'
                    continue
            candidates[product, field].append((folder, order, name))

        links = []  # (product, field, [(order, name)])
        for (product, field), files in candidates.items():
            # the folder of the product's manufacturer first
            files.sort(key=lambda file: (file[0] != product.manufacturer.code, file[0], file[1] or 0,
                                         os.path.splitext(file[2])[1].lower() != '.jpg', file[2]))
            if field == 'images':
                folder = files[0][0]
                links.append((product, field, [(order, name) for other, order, name in files if other == folder]))
                for other, _, name in files:
                    if other != folder:
                        unused[name] = f'{product.code} gets additional images from {FOLDER}/{folder}/{product.code}/'
            else:
                links.append((product, field, [(None, files[0][2])]))
                for _, _, name in files[1:]:
                    unused[name] = f'{product.code} gets {files[0][2]}'
        links.sort(key=lambda link: (link[0].code, link[1]))

        for product, field, files in links:
            for _, name in files:
                self.stdout.write(f'link   {name} -> {product.code} {field}')
        for name, why in sorted(kept.items()):
            self.stdout.write(f'keep   {name}: {why}')
        for name, why in sorted(unused.items()):
            self.stdout.write(f'unused {name}: {why}')
        for name, images in sorted(missing.items()):
            self.stdout.write(f'missing {name}: {", ".join(images)}')

        summary = (f'{sum(len(files) for _, _, files in links)} files to link to {len(links)} fields of '
                   f'{len({product.pk for product, _, _ in links})} products, {len(unused)} unused, '
                   f'{len(kept)} kept for products whose linked files are missing, {len(missing)} files that products '
                   f'link to missing')
        if not apply:
            self.stdout.write(f'{summary}. Run with --apply to link and delete them.')
            return

        with transaction.atomic():
            for product, field, files in links:
                # with the images' sizes, as the models' save() stores them
                if field == 'images':
                    images = []
                    for order, name in files:
                        width, height = image_size(default_storage.path(name))
                        images.append(ProductImage(product=product, image=name, order=order, width=width, height=height))
                    ProductImage.objects.bulk_create(images)
                else:
                    _, width_field, height_field = next(sizes for sizes in Product.IMAGE_SIZE_FIELDS if sizes[0] == field)
                    width, height = image_size(default_storage.path(files[0][1]))
                    Product.objects.filter(pk=product.pk).update(**{field: files[0][1], width_field: width, height_field: height})
            # one revalidation of all the products, as the updates skip their save receivers
            revalidate_products({product.pk for product, _, _ in links}, background=True)

        folders = set()
        for name in unused:
            default_storage.delete(name)
            folders.add(os.path.dirname(default_storage.path(name)))
        root = default_storage.path(FOLDER)
        for folder in sorted(folders, key=len, reverse=True):
            # a folder of the list may have gone with its last subfolder
            while folder.startswith(root + os.sep) and os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
                folder = os.path.dirname(folder)
        self.stdout.write(f'{summary}: linked and deleted.')
