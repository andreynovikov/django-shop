"""
Links that confirm a user's email address. The token is signed and names the user, the address and whether the phone
was proven, so it confirms nothing once the address has changed, nor after the owner's first SMS login: an account
made at checkout for someone else's phone may have had its maker's address confirmed, see LoginSerializer. It needs no
record and works without a session.
"""
from datetime import timedelta
from urllib.parse import quote

from django.core import signing

LIFETIME = timedelta(days=7)
SALT = 'shop.email-confirmation'


def make_token(user):
    return signing.dumps({'user': user.pk, 'email': user.email, 'pv': user.phone_verified}, salt=SALT, compress=True)


def read_token(token):
    """
    Returns user id, email and whether the phone was proven. Raises signing.BadSignature, or its subclass
    SignatureExpired, also for a token made before it told the phone.
    """
    data = signing.loads(token, salt=SALT, max_age=LIFETIME)
    try:
        return data['user'], data['email'], data['pv']
    except (KeyError, TypeError):
        raise signing.BadSignature('Not a token of this kind')


def make_link(site, user):
    # A storefront page, which sends the token to the API: browsers reach Django only through the storefronts
    return 'https://%s/confirm-email/?token=%s' % (site.domain, quote(make_token(user)))
