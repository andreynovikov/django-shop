"""
cleanup_product_images: files of media/products/ named after products are linked to products without such images, and
the unused ones are deleted with --apply. See settings.py on how to run.
"""
import io
import os
import tempfile

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from shop.models import ImportRun, Manufacturer, Product, ProductImage

from .fixtures import add_product


class CleanupProductImagesTests(TestCase):
    def setUp(self):
        self.media = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        self.bare = add_product(1)  # manufacturer test, no images
        self.pictured = add_product(2, image='products/test/p2.jpg', big_image='products/test/p2.b.jpg')
        ProductImage.objects.create(product=self.pictured, image='products/test/p2/p2_1.jpg', order=1)
        for name in ('products/test/p2.jpg', 'products/test/p2.b.jpg', 'products/test/p2/p2_1.jpg'):
            self.write(name)

    def write(self, name):
        path = os.path.join(self.media, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as file:
            file.write(name.encode())

    def files(self):
        return sorted(os.path.relpath(os.path.join(directory, name), self.media)
                      for directory, _, names in os.walk(self.media) for name in names)

    def run_command(self, *args):
        out = io.StringIO()
        call_command('cleanup_product_images', *args, stdout=out)
        return out.getvalue().splitlines()

    def test_lists_without_changes(self):
        self.write('products/test/p1.jpg')
        self.write('products/test/stray.txt')
        before = self.files()
        lines = self.run_command()
        self.assertIn('link   products/test/p1.jpg -> p1 image', lines)
        self.assertIn('unused products/test/stray.txt: not a product image name', lines)
        self.assertEqual(self.files(), before)
        self.bare.refresh_from_db()
        self.assertFalse(self.bare.image)

    def test_links_images_to_empty_fields(self):
        self.write('products/test/p1.jpg')
        self.write('products/test/p1.b.jpg')
        for n in (2, 10, 1):
            self.write(f'products/test/p1/p1_{n}.jpg')
        self.run_command('--apply')
        self.bare.refresh_from_db()
        self.assertEqual((self.bare.image.name, self.bare.big_image.name), ('products/test/p1.jpg', 'products/test/p1.b.jpg'))
        self.assertEqual(list(self.bare.images.values_list('image', 'order')), [
            ('products/test/p1/p1_1.jpg', 1), ('products/test/p1/p1_2.jpg', 2), ('products/test/p1/p1_10.jpg', 10),
        ])
        self.assertEqual(self.run_command()[-1], '0 files to link to 0 fields of 0 products, 0 unused, 0 kept for products '
                                                 'whose linked files are missing, 0 files that products link to missing. '
                                                 'Run with --apply to link and delete them.')

    def test_deletes_files_of_products_with_other_images(self):
        self.write('products/test/p2_AbCdEfG.jpg')  # an older upload, the name taken
        self.write('products/test/p2/p2_2.jpg')
        Product.objects.filter(pk=2).update(image='products/test/p2_AbCdEfG.jpg')
        lines = self.run_command()
        self.assertIn('unused products/test/p2.jpg: p2 has another image, products/test/p2_AbCdEfG.jpg', lines)
        self.assertIn('unused products/test/p2/p2_2.jpg: p2 has other additional images', lines)
        self.run_command('--apply')
        self.assertEqual(self.files(), ['products/test/p2.b.jpg', 'products/test/p2/p2_1.jpg', 'products/test/p2_AbCdEfG.jpg'])
        self.assertEqual(self.pictured.images.count(), 1)

    def test_deletes_files_of_no_product_and_their_empty_folders(self):
        self.write('products/gone/p9.jpg')
        self.write('products/gone/p9/p9_1.jpg')
        self.assertIn('unused products/gone/p9.jpg: no product p9', self.run_command())
        self.run_command('--apply')
        self.assertFalse(os.path.exists(os.path.join(self.media, 'products/gone')))
        self.assertTrue(os.path.isdir(os.path.join(self.media, 'products/test')))

    def test_keeps_files_that_records_link_to(self):
        self.write('products/test/p7.jpg')  # another product's image
        self.write('products/test/Швейная машина.jpg')  # in a description
        self.write('products/test/p8.jpg')  # in a description, with the host
        Product.objects.filter(pk=1).update(image='products/test/p7.jpg',
                                            descr='<img src="/media/products/test/%D0%A8%D0%B2%D0%B5%D0%B9%D0%BD%D0%B0%D1%8F%20%D0%BC'
                                                  '%D0%B0%D1%88%D0%B8%D0%BD%D0%B0.jpg"> <a href="https://www.sewing-world.ru/media/products/test/p8.jpg?v=1">')
        self.assertEqual([line for line in self.run_command() if not line.startswith(('0 ', '1 '))], [])
        self.run_command('--apply')
        self.assertIn('products/test/p7.jpg', self.files())
        self.assertIn('products/test/Швейная машина.jpg', self.files())
        self.assertIn('products/test/p8.jpg', self.files())

    def test_prefers_the_folder_of_the_products_manufacturer(self):
        Manufacturer.objects.create(code='other', name='Other')
        for name in ('products/other/p1.jpg', 'products/test/p1.png', 'products/test/p1.jpg',
                     'products/other/p1/p1_1.jpg', 'products/test/p1/p1_1.jpg'):
            self.write(name)
        lines = self.run_command('--apply')
        self.assertIn('unused products/other/p1.jpg: p1 gets products/test/p1.jpg', lines)
        self.assertIn('unused products/test/p1.png: p1 gets products/test/p1.jpg', lines)
        self.assertIn('unused products/other/p1/p1_1.jpg: p1 gets additional images from products/test/p1/', lines)
        self.bare.refresh_from_db()
        self.assertEqual(self.bare.image.name, 'products/test/p1.jpg')
        self.assertEqual(list(self.bare.images.values_list('image', flat=True)), ['products/test/p1/p1_1.jpg'])

    def test_links_a_product_whose_manufacturer_changed(self):
        self.write('products/former/p1.jpg')
        self.run_command('--apply')
        self.bare.refresh_from_db()
        self.assertEqual(self.bare.image.name, 'products/former/p1.jpg')

    def test_keeps_files_for_a_set_field_whose_file_is_missing(self):
        os.remove(os.path.join(self.media, 'products/test/p2.jpg'))
        Product.objects.filter(pk=2).update(image='products/test/p2_lost.jpg')
        self.write('products/test/p2.jpg')
        lines = self.run_command('--apply')
        self.assertIn('keep   products/test/p2.jpg: the image of p2 is missing: products/test/p2_lost.jpg', lines)
        self.assertIn('missing products/test/p2_lost.jpg: image of p2', lines)
        self.assertIn('products/test/p2.jpg', self.files())
        self.pictured.refresh_from_db()
        self.assertEqual(self.pictured.image.name, 'products/test/p2_lost.jpg')

    def test_lists_missing_files(self):
        os.remove(os.path.join(self.media, 'products/test/p2/p2_1.jpg'))
        os.remove(os.path.join(self.media, 'products/test/p2.b.jpg'))
        Product.objects.filter(pk=1).update(big_image='products/test/p2.b.jpg')  # shares the file
        lines = self.run_command('--apply')
        self.assertEqual([line for line in lines if line.startswith('missing')], [
            'missing products/test/p2.b.jpg: big image of p1, big image of p2',
            'missing products/test/p2/p2_1.jpg: additional image of p2',
        ])
        self.assertTrue(lines[-1].endswith(', 2 files that products link to missing: linked and deleted.'), lines[-1])
        self.assertEqual(self.pictured.images.count(), 1)  # left for the admin

    def test_refuses_to_apply_during_the_import(self):
        ImportRun.start('stocks.xml')
        self.write('products/gone/p9.jpg')
        with self.assertRaises(CommandError):
            self.run_command('--apply')
        self.assertIn('products/gone/p9.jpg', self.files())
