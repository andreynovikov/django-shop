from collections import Counter, defaultdict

from django.db import migrations
from django.utils.text import slugify

MODELS = [('ShopUser', 'shopuser_id'), ('Product', 'product_id')]
SLUG_LENGTH = 50
BATCH = 5000


def split_tags(text):
    """
    The tags of a string the way the admin last showed it: separated by commas only, with the quotes around a tag of
    several words dropped, so "Madeira Mouline" is one tag, as it is quoted elsewhere. Empty tags between stray commas
    are skipped. Underscores, which stood for spaces while spaces separated tags, become spaces, and runs of spaces
    become one: швейная_машина is швейная машина.
    """
    names = []
    for part in text.split(','):
        name = part.strip()
        if len(name) > 1 and name[0] == name[-1] == '"':
            name = name[1:-1].strip()
        name = ' '.join(name.replace('_', ' ').split())
        if name:
            names.append(name)
    return names


def unique_slug(name, used):
    """ A slug the way tagulous makes it, unique among those already used """
    base = slugify(name)[:SLUG_LENGTH] or '_'
    slug, number = base, 1
    while slug in used:
        slug = f'{base[:SLUG_LENGTH - 5]}_{number}'
        number += 1
    used.add(slug)
    return slug


def copy_tags(apps, schema_editor):
    """
    Customers' and products' tag strings become tags. Spellings of a tag that differ in case become one tag, named the
    way most customers and products spell it, as tagulous matches tags regardless of case.
    """
    Tag = apps.get_model('shop', 'Tag')
    tagged = {}  # model name: {pk: set of lowercase name}
    spellings = defaultdict(Counter)  # lowercase name: Counter of spellings
    for model_name, _ in MODELS:
        model = apps.get_model('shop', model_name)
        tagged[model_name] = {}
        for pk, text in model.objects.exclude(tags_text='').values_list('pk', 'tags_text').iterator():
            keys = set()
            for name in split_tags(text):
                key = name.lower()
                if key not in keys:
                    keys.add(key)
                    spellings[key][name] += 1
            if keys:
                tagged[model_name][pk] = keys

    used_slugs = set()
    tags = []
    for key, counter in sorted(spellings.items()):
        name = min(counter, key=lambda spelling: (-counter[spelling], spelling))
        tags.append(Tag(name=name, slug=unique_slug(name, used_slugs), count=counter.total()))
    ids = {tag.name.lower(): tag.pk for tag in Tag.objects.bulk_create(tags, batch_size=BATCH)}

    for model_name, column in MODELS:
        through = apps.get_model('shop', model_name)._meta.get_field('tags').remote_field.through
        rows = [through(**{column: pk, 'tag_id': ids[key]}) for pk, keys in tagged[model_name].items() for key in keys]
        through.objects.bulk_create(rows, batch_size=BATCH)


def join_tags(names):
    """ A tag string the old admin widget reads: comma-separated, a single tag of several words in quotes """
    if len(names) == 1 and ' ' in names[0]:
        return f'"{names[0]}"'
    return ','.join(names)[:255]


def restore_tags_text(apps, schema_editor):
    Tag = apps.get_model('shop', 'Tag')
    for model_name, column in MODELS:
        model = apps.get_model('shop', model_name)
        through = model._meta.get_field('tags').remote_field.through
        names = defaultdict(list)
        for pk, name in through.objects.order_by(column, 'tag__name').values_list(column, 'tag__name').iterator():
            names[pk].append(name)
        objects = [model(pk=pk, tags_text=join_tags(tag_names)) for pk, tag_names in names.items()]
        model.objects.bulk_update(objects, ['tags_text'], batch_size=BATCH)
        through.objects.all().delete()
    Tag.objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0285_tag'),
    ]

    operations = [
        migrations.RunPython(copy_tags, reverse_code=restore_tags_text),
    ]
