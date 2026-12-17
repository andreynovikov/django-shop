"""
Links in the stored HTML to the old site's addresses, which nginx still redirects for visitors from elsewhere (the
rewrites between the two `set $legacy_uri` of deploy/ansible/roles/server/files/nginx/sites-available/
www.sewing-world.ru.conf), rewritten to the addresses they lead to. Once no content links to an old address, its
rewrite can go as soon as the legacy redirect log (deploy/legacy_redirects.py) shows that visitors don't need it.

A link counts where an attribute value, a url() or a word of text starts with the old path, alone or after the shop's
own host (http or https, with or without www). An absolute link stays absolute, as https://www.sewing-world.ru, for
marketplaces and other sites that show the same HTML; a relative one stays relative, since every storefront serves
/media/ and /pages/ itself. Only www.sewing-world.ru has the blog, so the old articles always get its host.
"""
import re
from collections import Counter

HOST = 'https://www.sewing-world.ru'

# Where a link starts: an attribute value, a url(), a word of text, the old forum's [url] and [img], the text itself
START = r'''(?:(?<=["'(=\s>\]])|^)'''
OWN_HOST = r'(?P<host>(?:https?:)?//(?:www\.)?sewing-world\.ru)?'
# Where the path of a page ends, also before punctuation that follows a link in text
END = r'''(?=["'\s<>()\[\],;!#?]|\.(?:\s|$)|$)'''
# The rest of an image's path, as nginx's rules for the old images take it
IMAGE = r'''(?=[^"'\s<>()?#]+\.(?:gif|png|jpg))'''

# The old articles, now blog entries, by the short link of the entry (its pk in base36)
ARTICLES = {'sewingmachines': 'Q', 'embroidery': 'R', 'serger': 'S', 'serger/tension.html': 'T'}

# (name, the old path after the host, the new path); the new path may use the old one's named groups as \g<name>.
# None is an old article.
RULES = [
    ('/images/', r'/images/', '/media/images/'),
    ('/pictures/', r'/pictures/', '/media/images/'),
    ('/i/b/', r'/i/b/', '/media/slides/'),
    ('/blog/wp-content/uploads/', rf'/blog/wp-content/uploads/{IMAGE}', '/media/blog/'),
    ('/articles/<section>/<image>', rf'/articles/(?P<section>serger|sewingmachines)/{IMAGE}', r'/media/articles/\g<section>/'),
    ('/articles/<article>', rf'/articles/(?:(?P<article>serger/tension\.html)|(?P<section>sewingmachines|embroidery|serger)/(?:index\.html)?){END}', None),
    ('/articles/', rf'/articles/(?:index\.html)?{END}', '/pages/articles/'),
    ('/index.html', rf'/index\.html{END}', '/'),
    ('/catalog/…/index.html', rf'''/catalog/(?P<path>(?:[^"'\s<>?#]+/)?)index\.html{END}''', r'/catalog/\g<path>'),
    ('/products/<code>.html', rf'''/products/(?P<code>[^"'\s<>/?#]+)\.html{END}''', r'/products/\g<code>/'),
    ('/shops.html', rf'/shops\.html{END}', '/stores/'),
    ('/shops/<id>.html', rf'/shops/(?P<id>\d+)\.html{END}', r'/stores/\g<id>/'),
    ('/service.html', rf'/service\.html{END}', '/service/'),
    ('/shipping.html', rf'/shipping\.html{END}', '/pages/delivery/'),
    ('/oferta.html', rf'/oferta\.html{END}', '/pages/oferta/'),
    ('/personaldata.html', rf'/personaldata\.html{END}', '/pages/personaldata/'),
    ('/extend_warranty/', rf'/extend_warranty/{END}', '/warranty/extend/'),
    # not an old address, a mistake that leads nowhere
    ('/pages/<page>.html', rf'''/pages/(?P<page>[^"'\s<>/?#]+)\.html{END}''', r'/pages/\g<page>/'),
]
COMPILED = [(name, re.compile(START + OWN_HOST + path), new) for name, path, new in RULES]
MEDIA = re.compile(START + OWN_HOST + r'''/media/(?P<path>[^"'\s<>()\[\]?#]+)''')


def article_urls():
    """ The address of each old article's blog entry, or its short link, which the storefront redirects """
    from blog.models import Entry

    entries = Entry.objects.in_bulk([int(short, 36) for short in ARTICLES.values()])
    return {article: HOST + (entries[int(short, 36)].get_absolute_url() if int(short, 36) in entries else f'/blog/{short}/')
            for article, short in ARTICLES.items()}


def rewrite(text, articles):
    """ (the text with its old links rewritten, Counter of the rules that rewrote them) """
    counts = Counter()

    def replace(name, new, match):
        counts[name] += 1
        if new is None:
            return articles[match['article'] or match['section']]
        return (HOST if match['host'] else '') + match.expand(new)

    for name, pattern, new in COMPILED:
        text = pattern.sub(lambda match: replace(name, new, match), text)
    return text, counts


def media_paths(text):
    """ The paths under /media/ that the text links to, as rewrite() leaves them """
    return {match['path'] for match in MEDIA.finditer(text)}
