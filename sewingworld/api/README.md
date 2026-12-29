# The storefront API

Rules for work on `/api/v0/`: the views here, `sewingworld/serializers/`, `sewingworld/filters.py`, site selection and
product queries. The storefronts are the branches `sworld`, `family`, `janome`, `singer` and `dortak`; their contract
tests check this API's schema.

## Sites

- `SiteProfile` extends `django.contrib.sites`. API code must use `request.site`. `settings.SITE_ID` (the main site,
  whose in-progress orders reserve stock, see `Product.get_stocks()`) is distinct from request-site selection.
- `FrontendKeyMiddleware` (`sewingworld/middleware.py`) sets `request.site` from the frontend key, or to the default
  site, for `/api/v0/` only; nothing takes the site from `Origin` or `Referer`. Code outside the API that needs a site
  uses `Site.objects.get_current()`. Keyless writes require token authentication. Preserve browser `Origin`
  forwarding for CSRF checks. `SECURE_SSL_REDIRECT` stays off (nginx redirects).
- For site-specific tests, use the existing local `SiteProfile.frontend_key` and restore any key changed. Default-site
  reads can look correct even when a key is rejected.

## Product lists and filters

- Declare product-list parameters in `ProductFilterSet` and OpenAPI: the backend ignores unknown ones, but storefront
  contract tests reject them. Coordinate with storefront `src/lib/search-params.ts` (`productSearchParams`).
- Preserve range syntax (`price=a-b`, `cost=a-b`), `variations=` meaning no variations, and `ta=1` returning title
  strings; `text` with `ta` keeps relevance order, and empty `ordering=` must not discard it.
- `text` is looked up by `shop/search.py`, whose docstring tells how: keep what the index holds, the synonyms, the
  corrections and the ranking there. The list adds `correction`, the query as it was understood after a typing error,
  and `partial: true` when no product is just what the text says and the closest are listed; a storefront should say so. The words
  mean the same whatever filters are picked: they are looked up in the site's products with the request's flags
  (`enabled`, `show_on_sw`), not in what the other filters leave. The search page of sewing-world.ru doesn't send
  `show_on_sw`, unlike its categories: customers look for the descriptions and documents of discontinued products too.
  Judge a change of the ranking with `manage.py evaluate_search` on real queries, which are business data: keep them in
  `logs/`, out of the repository.
- `products/suggestions/` is for the search box: popular `queries` and the best `products` for a text whose last word may
  be unfinished, with `correction` and `partial` as in the list. It takes the list's parameters: a storefront sends the
  same flags, so that it suggests only what its search page finds. The list keeps taking words as they are. To highlight
  what was found, mark the words that begin with the typed (or corrected) ones, and the whole words of `matched`: other
  forms and synonyms, 'лапка' for 'лапки'.
- Both bring `pages`, when a text finds any: the site's `categories`, `stores` and blog `entries`, see
  `shop/search_pages.py` on how; the list only on its first page. `stores` without `results` asks for a link to all of
  them, and a `city` there is one that has none. A changed page is found within ten minutes, as they are looked up in the cache.
- The list counts the searches with nothing but a text (`ProductFilterSet.only_text`, first page, no `ta`) for the staff's
  list of queries and the popular ones, see `shop/search_queries.py`. Only those made by a page of the site's own domain
  count, which the `Referer` that a storefront passes on tells: not its tests, stage or local copies. Keep it free of who searched: no user, address or
  session, and no text that looks like a phone number or an e-mail address.
- `price` is list price, `cost` includes site discounts. Keep `Product.site_cost()` and SQL `Product.with_site_cost()`
  consistent for filtering, facets and ordering; keep `price` compatibility and price bounds in sitemap/XML feeds.
- `instock` is applied after the other parameters (`ProductFilterSet.filter_queryset()`, facets too) and counts the reset
  stock (`num < 0`) of what they find without saving it; `count_stocks()` and `check_stock()` save it. Counted first and
  saved, it wrote every reset product of the site, which made the first lists after an import take seconds.
- Product flags filter lists, and categories can show them as filters, but for the price import's (`PRIVATE_FLAGS` in
  `sewingworld/filters.py`), which the product page doesn't publish either.
- `Category.filters` selects visible filters. Their metadata: `id`, `label`, `unit`, `choices`,
  `attrs.step/min_value/max_value`, `class`, `widget`. Preserve the strings `NullBooleanField`, `ChoiceField`,
  `MultipleChoiceField`, `ShopRangeWidget` and `ShopSliderWidget`, though the Django widgets are gone. Facets reflect
  the other active filters.

## Baskets and orders

- What a customer may order on a storefront is `Product.orderable()`: enabled, among the site's products (`sites`), with
  a site price and cost above 0. A set is judged by itself, not by its parts. Basket add, update of a product new to
  the basket, preorder and checkout apply it, and restore leaves such products out. An item already in a basket can
  still change or go, so that a cart never gets stuck on it; checkout names the items to remove. Marketplace imports
  build their baskets directly, without it.
- Gifts are related products of the kind «подарок» that are enabled and among the site's products, in stock or not
  (`ProductRelation.gifts()`): the product page, the basket and the order take them by this one rule. A basket doesn't
  keep them. Each of its items tells its `gifts`, as many of each as the item has, apart from `items`, `total` and
  `quantity`, so nothing can change them but the item. `Order.register()` orders them after the product they come
  with, at a discount of 100 %, a preorder's too, but not for a marketplace's order. A store assistant's reservation
  has none, as the product page promises gifts to those who buy online. Staff who change the quantity of a product in
  an order change its gifts' themselves. YooKassa's receipt leaves out what is free, the other documents have it.
- On a wholesale site a pack-only product goes into baskets in whole packs (`Product.whole_packs()`), and a basket
  item's product tells its `pack` (`Product.pack()`), which the storefronts' cart steps by. A cart that rounds by
  another rule resends its own quantity after every refetch. The product list tells `pack` too, and `pack_instock`,
  whether a whole pack is in stock (any stock for a product sold singly): a card offers a product only then, as
  `instock` stops at 10 and a pack may be larger. It tells no more of the stock than that.
- `instock` is at most 10 (`public_stock()`). A set that holds several of one of its parts (`Product.repeats_parts`)
  tells only 0, 1 or 10, as its count would tell the part's stock in steps of how many it holds; the storefronts still
  say when the last one is left. The marketplaces' feed `stock` keeps the count, up to 20, as the stock pushes do.
- Checkout also refuses parts of packs, which an item holds from before its product was sold in packs or its pack
  grew. It returns its refusals as responses: an exception inside its `try` becomes `ORDER_FAILED`, a 500 with an
  idempotency key, which the storefront retries.
- No visitor input picks an order's integration or a discount. `POST baskets/` doesn't take `phone`, which used to
  give the discount of its account. A storefront order has no integration: only the marketplaces' exchanges pass
  theirs to `Order.register()`. The `utm_source` of the abandoned basket link is for the storefront's statistics, and
  `restore` ignores it.
- An order's items price their products for the order's site (`OrderSerializer.get_items()`), not for the storefront
  that reads it: a customer's order can be read through any storefront, and a dealers' one would tell the dealers'
  price of anything in a retail order.
- Customers change only their NEW orders, under the order lock and through `write_order()`, which records the change.
- The checkout steps after the cart (`sewingworld/api/checkout.py`) work only on the caller's own new order placed
  from the cart (`basket_checkout_key`). The delivery is one of the site's `DeliveryOption` rows. The managers agree
  on its price and on the payment, except for CDEK orders of one unit of a product that can be priced
  (`integrations/cdek/offers.py`): the buyer chooses the cheapest or the fastest tariff and pays by card, once
  managers have collected the order, or on delivery. The price is the server's own, kept for half an hour from being
  shown, and never the request's; another destination or way of delivery voids it. CDEK brings it to a pickup point or
  the door, not to a parcel locker, though older orders may show one. A CDEK point is read again from CDEK, never
  taken from the request. Calls to CDEK are made before the order is locked, so a slow CDEK holds no lock. Completing
  the checkout and the delayed notices both read the order under its lock, so each notice goes once
  (`shop/checkout.py`); keep that when changing either.

## Price watches

- «Хочу дешевле» (`PriceWatch`, `pricewatches/`) tells a signed-in customer when a product costs less on the site: by
  SMS, and by mail to a confirmed address. An account made at checkout signs in by SMS first (`phone_verified`), so
  that nobody subscribes a stranger's phone. The price is `Product.site_cost()`, without the personal discount.
- Nothing but the hourly task `shop.tasks.check_price_watches` looks for drops, from 9:00 to 20:00 Moscow time: don't
  add receivers for prices. It covers product saves, imports, currencies, sets and products back in stock alike, tells
  of a drop of 1% or more, and lowers the watch's `cost` to the price it told of.
- An order that holds the product ends the watch, on every site, whoever places it, preorders included.
- The managers hear of a watch that a customer starts or prolongs (`StaffNotification.PRICE_WATCH`), not of drops:
  `price_watch_saved()` in `shop/signals.py` tells them apart by the fields saved, so save only those that change.

## Serializers

- `NonNullModelSerializer` omits null, empty-string and empty-list fields; account for it in types and consumers.
- Use `NumberReadOnlyField`/`IntegerReadOnlyField` for numeric properties and return annotations on serializer methods.
- Explicit schema response mappings must keep the success responses alongside the errors.
- Media URLs carry `?v=<content hash>` (`media_version()` in `common.py`): feed consumers and the storefronts' image
  caches fetch a file again only for a new URL. Model serializers with file fields derive from `MediaModelSerializer`;
  URLs built by hand go through `versioned_url()`. The storefronts' `next/image` remote patterns must allow the query.
- A product's `image` and `big_image`, in lists, feeds and on its page, and its additional `images` are `{src,
  width, height}` (`PRODUCT_IMAGE`), the sizes that `Product.save()` and `ProductImage.save()` store, so storefronts
  don't stretch small images. The feed templates on the storefronts' servers print `product.image.src`. Basket and order
  items send their product's image the same way.

## Performance

- Apply product serializers' `prefetch()` before serialization to select only the needed columns and relations of the
  wide product rows. Reuse prefetched `site_prices`, batch stock, avoid wide-row `DISTINCT` through many-to-many joins,
  and keep `pk` as an ordering tie-breaker.
- Use `count_queries` in `tests/clients.py` so query counts don't grow with result size. psycopg 3, pooling and extra
  general indexes measured no gain: look at query counts and Python work first, unless new evidence says otherwise. A
  driver migration must also handle psycopg2 `cursor.copy_from` in the stock import.
- Benchmarks: measure cold and warm stock, roll back incidental writes, set the frontend key and allowed host, and clear
  `connection.queries_log` before capture (it stops at 9,000 queries).

## Verifying with the storefronts

- Run local Django and set the storefront's `API_SERVER=http://127.0.0.1:8000`: its `.env` may point at production.
  Reuse the user's running server; restart your own `--noreload` server after backend changes and stop it only by its
  PID.
- The storefront Playwright tests live in the `sworld` branch's checkout, `../cartzilla`. Tests that write must use its
  `backend` fixture, with `blockApiWrites` enabled. The local database holds real integration and SMS configuration,
  so local writes are not harmless.
- Schema for the storefronts' contract tests:
  `uv run --no-sync python manage.py spectacular --settings=tests.settings --format openapi-json --file /tmp/django-shop-schema.json`,
  then set `API_SCHEMA` to that path. Refresh the storefront's `tests/.cache/openapi.json` after backend changes.
- Rule out backend latency, a stale server or schema and PostgreSQL connection exhaustion (threaded runserver with
  persistent connections) before blaming a Playwright timeout on the storefront.
