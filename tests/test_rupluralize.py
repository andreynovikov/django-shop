""" The Russian plural forms that the bonus SMS use """
from django.test import SimpleTestCase

from sewingworld.rupluralize import rupluralize


class RupluralizeTests(SimpleTestCase):
    def test_forms_for_the_count(self):
        forms = 'бонус,бонуса,бонусов'
        for count, form in ((1, 'бонус'), (2, 'бонуса'), (4, 'бонуса'), (5, 'бонусов'), (11, 'бонусов'), (14, 'бонусов'),
                            (21, 'бонус'), (22, 'бонуса'), (100, 'бонусов'), (111, 'бонусов'), (0, 'бонусов')):
            with self.subTest(count):
                self.assertEqual(rupluralize(count, forms), form)
