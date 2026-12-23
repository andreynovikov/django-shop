from django.db import migrations

# Words that customers look for and the catalog has another word for, as the queries of the storefront show. Staff edit
# them in the admin.
BRANDS = (  # more ways to write those that 0311 added, unless staff changed them
    ('джаноме, жаноме, джанома', 'джаноме, жаноме, джанома, джаномэ, жаномэ, дженоме, джаном'),
    ('зингер, сингер', 'зингер, сингер, zinger'),
    ('пфафф, пфаф', 'пфафф, пфаф, прафф'),
    ('хускварна, гускварна', 'хускварна, гускварна, хузкварна'),
    ('фэмили, фемили', 'фэмили, фемили, фамили'),
)
SYNONYMS = (
    ('прим, прум, prum', 'prym'),
    ('веритас', 'veritas'),
    ('аэрофил', 'aerofil'),
    ('аэрофлок', 'aeroflock'),
    ('аэролок', 'aerolock'),
    ('шагающая лапка, лапка шагающая, шагающая', 'верхний транспортер'),
    ('распошивальная, распошивалка', 'плоскошовная'),
    ('лампочка, электролампа, светильник', 'лампа'),
    ('чехол', 'сумка, футляр'),
    ('бегунок, собачка', 'язычок для молнии'),
    ('блочка, блочки', 'люверсы'),
    ('нашивка', 'аппликация, заплатка'),
    ('подшпульник', 'шпульный колпачок'),
    ('шпуля', 'шпулька'),
    ('электродвигатель, двигатель, электропривод, сервомотор', 'мотор'),
    ('шестеренка', 'шестерня'),
    ('мусороприемник', 'мусоросборник'),
    ('кеттель, линкер, линкерная', 'кеттельная'),
    ('дублерин', 'флизелин'),
    ('экокожа, кожзам, искусственная кожа', 'кожа'),
    ('стропа', 'лента-ремень'),
    ('резак', 'раскройный нож'),
    ('коврик для резки', 'коврик для раскроя, коврик для раскройных ножей'),
    ('дырокол', 'пробойник, пробивание отверстий'),
    ('клипсы, прищепки', 'зажимы'),
    ('мел, мелок', 'меловой карандаш, мел портновский'),
    ('сантиметр', 'сантиметровая лента, рулетка портновская'),
    ('спрей', 'аэрозольный'),
    ('скидка', 'уценка'),
)


def add_synonyms(apps, schema_editor):
    SearchSynonym = apps.get_model('shop', 'SearchSynonym')
    for before, after in BRANDS:
        SearchSynonym.objects.filter(words=before).update(words=after)
    SearchSynonym.objects.bulk_create((SearchSynonym(words=words, meanings=meanings) for words, meanings in SYNONYMS), ignore_conflicts=True)


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0311_product_search'),
    ]

    operations = [
        # 2,700 words are compared one by one, as an index can't find those of little similarity
        migrations.RemoveIndex(model_name='searchword', name='shop_searchword_trgm'),
        migrations.RunPython(add_synonyms, migrations.RunPython.noop),
    ]
