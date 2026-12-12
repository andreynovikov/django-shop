"""
The sizes of a product's images: Product.save() and ProductImage.save() store them, the API sends them with the images
as {src, width, height}, and list_small_product_images lists the products whose main image is small. See settings.py
on how to run.
"""
import io
import os
import tempfile

from django.contrib.sites.models import Site
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from PIL import Image

from shop.models import Category, Product, ProductImage, ProductSet

from .clients import StorefrontClient, add_storefront_key
from .fixtures import add_catalog, add_product


def png(width, height):
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), 'white').save(buffer, 'PNG')
    return buffer.getvalue()


class MediaTestCase(TestCase):
    def setUp(self):
        self.media = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=self.media))

    def write(self, name, content):
        path = os.path.join(self.media, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as file:
            file.write(content)


class ProductSaveTests(MediaTestCase):
    def setUp(self):
        super().setUp()
        self.product = add_product(1)

    def size(self):
        self.product.refresh_from_db()
        return self.product.image_width, self.product.image_height

    def test_upload_stores_its_size(self):
        self.product.image = SimpleUploadedFile('upload.png', png(120, 90))
        self.product.save()
        self.assertEqual(self.product.image.name, 'products/test/p1.png')
        self.assertEqual(self.size(), (120, 90))

    def test_existing_file_and_update_fields(self):
        self.write('products/test/p1.png', png(800, 600))
        self.product.image = 'products/test/p1.png'
        self.product.save(update_fields=['image'])
        self.assertEqual(self.size(), (800, 600))

    def test_other_update_fields_leave_the_size(self):
        Product.objects.filter(pk=1).update(image='products/test/p1.png', image_width=10, image_height=10)
        self.product.refresh_from_db()
        self.product.title = 'Другой'
        self.product.save(update_fields=['title'])
        self.assertEqual(self.size(), (10, 10))

    def test_missing_file_and_no_image_have_no_size(self):
        Product.objects.filter(pk=1).update(image='products/test/gone.png', image_width=10, image_height=10)
        self.product.refresh_from_db()
        self.product.save()
        self.assertEqual(self.size(), (None, None))

        self.write('products/test/p1.png', png(50, 50))
        self.product.image = 'products/test/p1.png'
        self.product.save()
        self.assertEqual(self.size(), (50, 50))
        self.product.image = None
        self.product.save()
        self.assertEqual(self.size(), (None, None))

    def test_big_image_has_its_own_size(self):
        self.write('products/test/p1.png', png(300, 200))
        self.product.image = 'products/test/p1.png'
        self.product.big_image = SimpleUploadedFile('big.png', png(1200, 800))
        self.product.save()
        self.product.refresh_from_db()
        self.assertEqual(self.product.big_image.name, 'products/test/p1.b.png')
        self.assertEqual((self.product.image_width, self.product.image_height, self.product.big_image_width, self.product.big_image_height),
                         (300, 200, 1200, 800))

        self.product.big_image = None
        self.product.save(update_fields=['big_image'])
        self.product.refresh_from_db()
        self.assertEqual((self.product.image_width, self.product.big_image_width), (300, None))

    def test_additional_image_has_its_size(self):
        image = ProductImage(product=self.product, image=SimpleUploadedFile('1.png', png(640, 480)), order=1)
        image.save()
        image.refresh_from_db()
        self.assertEqual((image.image.name, image.width, image.height), ('products/test/p1/1.png', 640, 480))
        missing = ProductImage.objects.create(product=self.product, image='products/test/p1/gone.png', order=2)
        self.assertEqual((missing.width, missing.height), (None, None))

    def test_not_an_image_has_no_size(self):
        self.write('products/test/p1.jpg', b'not an image')
        self.product.image = 'products/test/p1.jpg'
        self.product.save()
        self.assertEqual(self.size(), (None, None))

    def test_cleanup_links_images_with_their_sizes(self):
        self.write('products/test/p1.png', png(200, 300))
        self.write('products/test/p1.b.png', png(800, 1200))
        self.write('products/test/p1/p1_1.png', png(500, 400))
        call_command('cleanup_product_images', '--apply', stdout=io.StringIO())
        self.assertEqual(self.size(), (200, 300))
        self.assertEqual((self.product.image.name, self.product.big_image_width, self.product.big_image_height),
                         ('products/test/p1.png', 800, 1200))
        self.assertEqual(list(self.product.images.values_list('image', 'width', 'height')), [('products/test/p1/p1_1.png', 500, 400)])


class ProductListImageTests(MediaTestCase):
    def setUp(self):
        super().setUp()
        add_storefront_key()
        site = Site.objects.get_current()
        machines = Category.objects.create(name='Швейные машины', slug='machines', parent=add_catalog())
        self.write('products/test/p1.png', png(120, 120))
        self.product = add_product(1, sites=[site], categories=[machines], image='products/test/p1.png',
                                   image_width=120, image_height=120)
        self.unsized = add_product(2, sites=[site], categories=[machines], image='products/test/p2.png')
        self.bare = add_product(3, sites=[site], categories=[machines])
        self.client = StorefrontClient()

    def get(self, path, **params):
        response = self.client.get(f'/api/v0/{path}', params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_list_image_with_its_size(self):
        listed = {product['id']: product for product in self.get('products/', ordering='id')['results']}
        src = listed[1]['image']['src']
        self.assertTrue(src.startswith('http://testserver/media/products/test/p1.png?v='), src)
        self.assertEqual(listed[1]['image'], {'src': src, 'width': 120, 'height': 120})
        self.assertEqual(listed[2]['image'], {'src': 'http://testserver/media/products/test/p2.png'})  # no file, no size
        self.assertNotIn('image', listed[3])

    def test_fields_and_nested_lists(self):
        [listed] = self.get('products/', id=1, fields='id,image')['results']
        self.assertEqual(listed['image']['width'], 120)

        ProductSet.objects.create(declaration=self.bare, constituent=self.product)
        data = self.get('products/3/')
        self.assertEqual(data['constituents'][0]['image']['height'], 120)

    def test_product_page_images_with_their_sizes(self):
        self.write('products/test/p1.b.png', png(1200, 1200))
        self.write('products/test/p1/1.png', png(640, 480))
        Product.objects.filter(pk=1).update(big_image='products/test/p1.b.png', big_image_width=1200, big_image_height=1200)
        ProductImage.objects.create(product=self.product, image='products/test/p1/1.png', order=1)
        ProductImage.objects.create(product=self.product, image='products/test/p1/2.png', order=2)  # no such file
        data = self.get('products/1/')
        self.assertEqual((data['image']['width'], data['big_image']['width']), (120, 1200))
        self.assertTrue(data['big_image']['src'].startswith('http://testserver/media/products/test/p1.b.png?v='))
        self.assertNotIn('image_width', data)
        self.assertNotIn('big_image_height', data)
        images = self.get('products/1/images/')
        self.assertEqual(data['images'], images)
        self.assertEqual([(image.get('width'), image.get('height')) for image in images], [(640, 480), (None, None)])

    def test_basket_product_image_with_its_size(self):
        Product.objects.filter(pk__in=[1, 2]).update(enabled=True)  # to be ordered
        basket = self.client.post('/api/v0/baskets/').json()['id']
        for product in (1, 2):
            self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': product}, format='json')
        images = {item['product']['id']: item['product']['image'] for item in self.get(f'baskets/{basket}/')['items']}
        self.assertEqual((images[1]['width'], images[1]['height']), (120, 120))
        self.assertEqual(images[2], {'src': 'http://testserver/media/products/test/p2.png'})  # orders show it the same way


class ListSmallProductImagesTests(MediaTestCase):
    def setUp(self):
        super().setUp()
        self.other_site = Site.objects.create(domain='other.example', name='Other')
        for pk, size in ((1, (120, 120)), (2, (800, 600)), (3, (300, 500)), (4, (100, 380))):
            self.write(f'products/test/p{pk}.png', png(*size))
            add_product(pk, image=f'products/test/p{pk}.png', image_width=size[0], image_height=size[1],
                        enabled=pk != 4, sites=[self.other_site] if pk == 3 else [])
        add_product(5, image='products/test/gone.png')
        add_product(6)  # no image
        Product.objects.filter(pk=2).update(image_width=80, image_height=60)  # the file was replaced

    def run_command(self, *args):
        out = io.StringIO()
        call_command('list_small_product_images', *args, stdout=out)
        return out.getvalue().splitlines()

    def test_lists_small_images(self):
        lines = self.run_command()
        self.assertEqual(lines[:2], [
            'p1\t120x120\tenabled\tТовар 1\tproducts/test/p1.png',
            'p4\t100x380\tdisabled\tТовар 4\tproducts/test/p4.png',
        ])
        self.assertIn('missing products/test/gone.png: p5', lines)
        self.assertIn('stale size p2: stored 80x60, file 800x600', lines)
        self.assertEqual(lines[-1], '2 of 4 images are under 400px on their longer side, 1 files missing, 0 not images, '
                                    '1 with another stored size.')

    def test_options(self):
        self.assertEqual([line.split('\t')[0] for line in self.run_command('--min-size', '600') if '\t' in line], ['p1', 'p3', 'p4'])
        self.assertEqual([line.split('\t')[0] for line in self.run_command('--enabled') if '\t' in line], ['p1'])
        self.assertEqual([line.split('\t')[0] for line in self.run_command('--site', 'other.example', '--min-size', '600') if '\t' in line], ['p3'])
        self.assertEqual([line.split('\t')[0] for line in self.run_command('--site', str(self.other_site.pk), '--min-size', '600') if '\t' in line], ['p3'])
        with self.assertRaises(CommandError):
            self.run_command('--site', 'nowhere.example')
