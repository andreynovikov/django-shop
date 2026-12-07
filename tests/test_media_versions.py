"""
Media URLs in the API carry ?v=<version of the file's content>: feed consumers and the storefronts' image caches fetch
a file again only when its URL changes, while files are replaced under the same name. See settings.py on how to run.
"""
import hashlib
import importlib
import inspect
import os
import pkgutil
import tempfile

from django.contrib.sites.models import Site
from django.db import models
from django.test import TestCase, override_settings

from rest_framework import serializers

import sewingworld.serializers
from sewingworld.serializers.common import MediaModelSerializer
from shop.models import Category, Manufacturer, ProductImage

from .clients import StorefrontClient, add_storefront_key
from .fixtures import add_catalog, add_product


def version(content):
    return hashlib.sha256(content).hexdigest()[:16]


class MediaVersionTests(TestCase):
    def setUp(self):
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.media = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        self.client = StorefrontClient()
        self.machines = Category.objects.create(name='Швейные машины', slug='machines', parent=add_catalog())
        Category.objects.filter(pk=self.machines.pk).update(image='categories/machines.png', image_width=1, image_height=1)  # else loading reads its size
        self.product = add_product(1, title='Janome 1225s', sites=[self.site], categories=[self.machines],
                                   image='products/test/p1.jpg', big_image='products/test/p1.b.jpg')

    def write(self, name, content):
        path = os.path.join(self.media, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as file:
            file.write(content)

    def get(self, path, **params):
        response = self.client.get(f'/api/v0/{path}', params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_product_images(self):
        self.write('products/test/p1.jpg', b'image')
        self.write('products/test/p1.b.jpg', b'big image')
        self.write('products/test/p1/1.jpg', b'more')
        self.write('images/test/stitches/p1_stitches.jpg', b'stitches')
        ProductImage.objects.create(product=self.product, image='products/test/p1/1.jpg', order=1)
        ProductImage.objects.create(product=self.product, image='products/test/p1/2.jpg', order=2)  # no such file
        Manufacturer.objects.filter(pk=49).update(logo='logos/test.svg')
        self.write('logos/test.svg', b'<svg/>')

        data = self.get('products/1/')
        # no size of a file that is no image
        self.assertEqual(data['image'], {'src': f'http://testserver/media/products/test/p1.jpg?v={version(b"image")}'})
        self.assertEqual(data['big_image'], {'src': f'http://testserver/media/products/test/p1.b.jpg?v={version(b"big image")}'})
        self.assertEqual(data['manufacturer']['logo'], f'http://testserver/media/logos/test.svg?v={version(b"<svg/>")}')
        self.assertIn(f'src="http://testserver/media/images/test/stitches/p1_stitches.jpg?v={version(b"stitches")}"', data['stitches'])
        self.assertEqual(self.get('products/1/images/'), [
            {'src': f'http://testserver/media/products/test/p1/1.jpg?v={version(b"more")}'},
            {'src': 'http://testserver/media/products/test/p1/2.jpg'},
        ])
        [listed] = self.get('products/', id=1)['results']
        self.assertEqual(listed['image'], data['image'])

    def test_version_follows_the_content(self):
        for content in (b'first', b'second', b'third!'):
            self.write('categories/machines.png', content)
            self.assertEqual(self.get(f'categories/{self.machines.pk}/')['image'],
                             f'http://testserver/media/categories/machines.png?v={version(content)}')
        os.remove(os.path.join(self.media, 'categories/machines.png'))
        self.assertEqual(self.get(f'categories/{self.machines.pk}/')['image'], 'http://testserver/media/categories/machines.png')

    def test_serializers_of_models_with_files_version_them(self):
        # a serializer that a new model with files gets must derive from MediaModelSerializer as well
        modules = [importlib.import_module(f'sewingworld.serializers.{info.name}') for info in pkgutil.iter_modules(sewingworld.serializers.__path__)]
        modules.append(importlib.import_module('blog.serializers'))
        checked = set()
        for module in modules:
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if not issubclass(cls, serializers.ModelSerializer) or not hasattr(cls, 'Meta') or cls in checked:
                    continue
                checked.add(cls)
                if any(isinstance(field, models.FileField) for field in cls.Meta.model._meta.concrete_fields):
                    self.assertTrue(issubclass(cls, MediaModelSerializer), cls)
        self.assertGreater(len(checked), 10)
