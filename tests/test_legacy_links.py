"""
The stored HTML's links to the old site's addresses (shop/legacy_links.py) and the command that rewrites them,
cleanup_legacy_links. See settings.py on how to run.
"""
import io
import tempfile
from datetime import datetime, timezone
from unittest import mock

from django.contrib.flatpages.models import FlatPage
from django.contrib.sites.models import Site
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings

from blog.models import Entry
from forum.models import BassetUser, Opinion, Thread, Topic
from shop.legacy_links import article_urls, rewrite
from shop.models import Category, Product, ShopUser

from .fixtures import add_product

ARTICLES = {'sewingmachines': 'https://www.sewing-world.ru/blog/q/', 'embroidery': 'https://www.sewing-world.ru/blog/r/',
            'serger': 'https://www.sewing-world.ru/blog/s/', 'serger/tension.html': 'https://www.sewing-world.ru/blog/t/'}


class RewriteTests(SimpleTestCase):
    def assertRewrites(self, old, new, *rules):
        text, counts = rewrite(old, ARTICLES)
        self.assertEqual(text, new)
        self.assertEqual(set(counts), set(rules))

    def test_images_keep_a_relative_link_relative(self):
        self.assertRewrites('<img src="/images/Janome/a.jpg">', '<img src="/media/images/Janome/a.jpg">', '/images/')
        self.assertRewrites("<div style=\"background: url('/images/bg.png')\">", "<div style=\"background: url('/media/images/bg.png')\">",
                            '/images/')

    def test_an_absolute_link_gets_the_shops_https_host(self):
        self.assertRewrites('<img src="http://www.sewing-world.ru/images/a.jpg">',
                            '<img src="https://www.sewing-world.ru/media/images/a.jpg">', '/images/')
        self.assertRewrites('<a href="//sewing-world.ru/products/p1.html">', '<a href="https://www.sewing-world.ru/products/p1/">',
                            '/products/<code>.html')

    def test_leaves_current_and_other_sites_links(self):
        for text in ('<img src="/media/images/a.jpg">', '<a href="https://www.pfaff.com/products/a.html">',
                     '<a href="/products/p1/">', '<a href="/blog/wp-content/uploads/a.pdf">', '<a href="/articles/embroidery">'):
            self.assertRewrites(text, text)

    def test_products_keep_their_fragment_and_query(self):
        self.assertRewrites('<a href="/products/p1.html#r5">', '<a href="/products/p1/#r5">', '/products/<code>.html')
        self.assertRewrites('<a href="/products/p1.html?66">', '<a href="/products/p1/?66">', '/products/<code>.html')

    def test_old_articles_go_to_their_blog_entries(self):
        self.assertRewrites('<a href="/articles/sewingmachines/">', '<a href="https://www.sewing-world.ru/blog/q/">', '/articles/<article>')
        self.assertRewrites('<a href="/articles/serger/index.html">', '<a href="https://www.sewing-world.ru/blog/s/">', '/articles/<article>')
        self.assertRewrites('<a href="/articles/serger/tension.html">', '<a href="https://www.sewing-world.ru/blog/t/">',
                            '/articles/<article>')
        self.assertRewrites('<img src="/articles/serger/3lock.gif">', '<img src="/media/articles/serger/3lock.gif">',
                            '/articles/<section>/<image>')
        self.assertRewrites('<a href="/articles/index.html">', '<a href="/pages/articles/">', '/articles/')

    def test_old_pages(self):
        self.assertRewrites('<a href="/catalog/index.html">', '<a href="/catalog/">', '/catalog/…/index.html')
        self.assertRewrites('<a href="/catalog/accessories/threads/index.html">', '<a href="/catalog/accessories/threads/">',
                            '/catalog/…/index.html')
        self.assertRewrites('<a href="/oferta.html">', '<a href="/pages/oferta/">', '/oferta.html')
        self.assertRewrites('<a href="/pages/oferta.html">', '<a href="/pages/oferta/">', '/pages/<page>.html')
        self.assertRewrites('<a href="/shops/25.html">', '<a href="/stores/25/">', '/shops/<id>.html')
        self.assertRewrites("<img src='/i/b/slide.jpg'>", "<img src='/media/slides/slide.jpg'>", '/i/b/')

    def test_links_in_text(self):
        self.assertRewrites('see http://www.sewing-world.ru/products/p1.html, or /products/p2.html.',
                            'see https://www.sewing-world.ru/products/p1/, or /products/p2/.', '/products/<code>.html')
        self.assertRewrites('/products/p1.html', '/products/p1/', '/products/<code>.html')
        self.assertRewrites('[url]http://www.sewing-world.ru/shops.html[/url] [img]/pictures/a.gif[/img]',
                            '[url]https://www.sewing-world.ru/stores/[/url] [img]/media/images/a.gif[/img]', '/shops.html', '/pictures/')


class CleanupLegacyLinksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # the old forum's tables (managed = False), dropped with the rest of the class's data
        with connection.schema_editor() as editor:
            for model in (BassetUser, Topic, Thread, Opinion):
                editor.create_model(model)
        owner = BassetUser.objects.create(id='u1', login='u1', passwd='', fio='', email='u1@example.com', penalty=0, trnfio='',
                                          rating=0, showemail=0)
        topic = Topic.objects.create(pk=1, title='Тема', privacy=0, enabled=True, isopen=True, seq=1)
        thread = Thread.objects.create(pk=1, topic=topic, title='Ветка', isopen=True, archived=False, owner=owner, notify=False,
                                       mtime=datetime(2020, 1, 1, tzinfo=timezone.utc), enabled=True)
        cls.opinion = Opinion.objects.create(tid=thread, author=owner, text='http://www.sewing-world.ru/shops/2.html', mode=0,
                                             post=datetime(2020, 1, 1, tzinfo=timezone.utc), rate=0, edited=False, rated=False)

    def setUp(self):
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(tempfile.TemporaryDirectory())))
        site = Site.objects.get_current()
        author = ShopUser.objects.create(phone='+79160000001')
        self.entry = Entry.objects.create(pk=int('S', 36), title='Как выбрать оверлок', slug='kak-vybrat-overlok', status=Entry.PUBLISHED,
                                          content='<p>Текст</p>', author=author,
                                          publication_date=datetime(2016, 7, 23, 12, tzinfo=timezone.utc))
        self.product = add_product(1, sites=[site], spec='<img src="/images/a.jpg"> <a href="/products/p2.html">p2</a>',
                                   shortdescr='<p>Без ссылок</p>')
        self.category = Category.objects.create(name='Оверлоки', slug='sergers',
                                                description='<a href="/articles/serger/">Как выбрать</a>')
        self.page = FlatPage.objects.create(url='/personaldata/', title='Согласие', content='<a href="/oferta.html">оферта</a>')
        self.page.sites.add(site)

    def run_command(self, *args):
        out = io.StringIO()
        call_command('cleanup_legacy_links', *args, stdout=out)
        return out.getvalue().splitlines()

    def values(self):
        for obj in (self.product, self.category, self.page, self.opinion):
            obj.refresh_from_db()
        return self.product.spec, self.product.shortdescr, self.category.description, self.page.content, self.opinion.text

    def test_article_urls_fall_back_to_the_short_link(self):
        urls = article_urls()
        self.assertEqual(urls['serger'], 'https://www.sewing-world.ru/blog/2016/07/23/kak-vybrat-overlok/')
        self.assertEqual(urls['embroidery'], 'https://www.sewing-world.ru/blog/R/')

    def test_lists_without_changes(self):
        before = self.values()
        lines = self.run_command()
        self.assertIn('shop.Product.spec: 1 values, /images/ ×1, /products/<code>.html ×1', lines)
        self.assertIn('shop.Category.description: 1 values, /articles/<article> ×1', lines)
        self.assertIn('flatpages.FlatPage.content: 1 values, /oferta.html ×1', lines)
        self.assertIn('forum.Opinion.text: 1 values, /shops/<id>.html ×1', lines)
        self.assertIn('1 rewritten links name files that media/ lacks (the old links were broken too); -v 2 lists them.', lines)
        self.assertEqual(lines[-1], 'Dry run: 4 values would change. Run with --apply to save them.')
        self.assertEqual(self.values(), before)

    @mock.patch('shop.management.commands.cleanup_legacy_links.revalidate_products')
    @mock.patch('shop.management.commands.cleanup_legacy_links.revalidate_product_pages')
    def test_apply_saves_and_revalidates(self, product_pages, products):
        lines = self.run_command('--apply')
        self.assertEqual(lines[-1], 'Saved 4 values.')
        self.assertEqual(self.values(), (
            '<img src="/media/images/a.jpg"> <a href="/products/p2/">p2</a>',
            '<p>Без ссылок</p>',
            '<a href="https://www.sewing-world.ru/blog/2016/07/23/kak-vybrat-overlok/">Как выбрать</a>',
            '<a href="/pages/oferta/">оферта</a>',
            'https://www.sewing-world.ru/stores/2/',
        ))
        product_pages.assert_called_once_with({self.product.pk})
        products.assert_called_once_with(set())
        self.assertEqual(self.run_command()[-1], 'Dry run: 0 values would change. Run with --apply to save them.')

    def test_skips_a_value_changed_since_it_was_read(self):
        from shop.management.commands import cleanup_legacy_links

        def edit_then_rewrite(text, articles):
            if text == self.product.spec:  # staff save the product after the command read it
                Product.objects.filter(pk=self.product.pk).update(spec='<p>Новое</p>')
            return rewrite(text, articles)

        with mock.patch.object(cleanup_legacy_links, 'rewrite', edit_then_rewrite):
            lines = self.run_command('--apply')
        self.assertIn('Saved 3 values.', lines)
        self.assertIn('1 values changed since they were read and were skipped: run the command again for them.', lines)
        self.assertEqual(self.values()[0], '<p>Новое</p>')
