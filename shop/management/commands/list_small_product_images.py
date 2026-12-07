"""
The products whose main image (Product.image) is small: its longer side, which fills the square of a storefront's
product card, is under --min-size pixels. The storefronts show such an image at its own size rather than stretch it
blurred, so it looks lost in the card; these products need a larger image in the admin.

The sizes are read from the files, not from the image_width and image_height that Product.save() stores, so a
product whose stored size differs from its file (a file replaced on the disk) is listed too, as are products whose
file is missing or no image. Only lists, changes nothing.

A line of a small image has tab-separated columns, to paste into a spreadsheet:

    <code>  <width>x<height>  enabled|disabled  <title>  <file>
"""
import os

from django.contrib.sites.models import Site
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from shop.models import Product
from shop.models.product import image_size


class Command(BaseCommand):
    help = 'Lists the products whose main image is under --min-size pixels on its longer side. Changes nothing.'

    def add_arguments(self, parser):
        parser.add_argument('--min-size', type=int, default=400,
                            help='an image whose longer side is under this many pixels is small (default 400)')
        parser.add_argument('--site', help='only the products of the site of this id or domain')
        parser.add_argument('--enabled', action='store_true', help='only the enabled products')

    def handle(self, *args, min_size=400, site=None, enabled=False, **options):
        if min_size < 1:
            raise CommandError('--min-size must be positive')
        products = Product.objects.exclude(image='').exclude(image=None)
        if site:
            try:
                site = Site.objects.get(pk=int(site)) if site.isdigit() else Site.objects.get(domain=site)
            except Site.DoesNotExist:
                raise CommandError(f'No site {site}')
            products = products.filter(sites=site)
        if enabled:
            products = products.filter(enabled=True)

        small, missing, unreadable, stale = [], [], [], []
        read = 0
        for product in products.only('code', 'title', 'enabled', 'image', 'image_width', 'image_height').order_by('code').iterator():
            name = product.image.name
            path = default_storage.path(name)
            if not os.path.isfile(path):
                missing.append(f'missing {name}: {product.code}')
                continue
            width, height = image_size(path)
            if not width or not height:
                unreadable.append(f'unreadable {name}: {product.code}')
                continue
            read += 1
            if (product.image_width, product.image_height) != (width, height):
                stored = f'{product.image_width}x{product.image_height}' if product.image_width and product.image_height else 'none'
                stale.append(f'stale size {product.code}: stored {stored}, file {width}x{height}')
            if max(width, height) < min_size:
                small.append('\t'.join([product.code, f'{width}x{height}', 'enabled' if product.enabled else 'disabled',
                                        product.title, name]))

        for line in small + missing + unreadable + stale:
            self.stdout.write(line)
        self.stdout.write(f'{len(small)} of {read} images are under {min_size}px on their longer side, {len(missing)} '
                          f'files missing, {len(unreadable)} not images, {len(stale)} with another stored size.')
