# Marketplace and carrier OpenAPI fixtures

These snapshots contain the operations used by the marketplace and carrier HTTP mocks
and their referenced validation schemas. Tests load them locally. Each
snapshot records its source URL and SHA-256 or its upstream commit.

- `yandex_market.json` contains the four order operations and the stock update used by the `ym` app from the
  [Yandex.Market Partner API specification](https://github.com/yandex-market/yandex-market-partner-api).
  Its upstream license is in [yandex_market.LICENSE](yandex_market.LICENSE).
- `yandex_market_notifications.json` contains the callback contract from the
  [Yandex.Market Notification API specification](https://github.com/yandex-market/yandex-market-notification-api).
  Its upstream license is in [yandex_market_notifications.LICENSE](yandex_market_notifications.LICENSE).
- `ozon.json` contains FBS posting listing, posting details, and stock updates. The
  [published Ozon schema](https://docs.ozon.ru/api/seller/swagger.json) returned
  HTTP 403 after redirects from the development environment. This snapshot uses a
  [pinned public mirror of the published schema](https://github.com/MissiaL/ozon-api/blob/2f240188c7a6fec4d4c185eb2b6bc935c2c7983b/references/ozon-seller-openapi.json).
- `wb_items.json` contains card lookup, warehouse retrieval, and stock updates
  from the [Wildberries product schema](https://dev.wildberries.ru/api/swagger/yaml/en/02-items.yaml).
- `wb_orders.json` contains new orders, order listing, and status polling
  from the [Wildberries FBS orders schema](https://dev.wildberries.ru/api/swagger/yaml/en/03-orders-fbs.yaml).
- `cdek.json` contains CDEK's token, order, tariff, printed form, webhook, city search, city, delivery point,
  payout registry and receipt operations from the [CDEK API v2 schema](https://gateway.cdek.ru/api-cdek-docs/web/docs/merged/file/openapi_api_v2_integration.json)
  behind [apidoc.cdek.ru](https://apidoc.cdek.ru).

The Ozon extractor keeps RFC 3339 validation for posting dates and removes
two literal format placeholders used as regex patterns. It limits the posting
list's status filter to the values the API accepts, which the schema leaves
free. For stock rows it
uses the documented choice of `offer_id` or `product_id` and omits the stale
requirement for the undefined `quant_size` field.

The CDEK extractor follows what CDEK's test environment answered: moments with
offsets like `+0000`, which RFC 3339 doesn't allow, so a pattern replaces the
`date-time` format; a JWT, not a UUID, as the access token; 401 for wrong
keys; and, for an unknown order, 400 (by number) or 404 (by UUID) with the
errors inside the `requests` of the usual order reply, as for an order it
refuses to create or delete; no price for a tariff that the asked services
don't go with, which has only its errors; lists of cities and points, where the schema has a
single object; and the names of the printed forms' statuses, which are blank in
the schema.

Check out the desired revisions of the Yandex.Market schemas and
download the Ozon, Wildberries and CDEK schema files. Regenerate the fixtures from
the backend checkout.

```sh
uv run --no-sync python tests/data/marketplaces/refresh.py yandex_market /path/to/yandex-market-partner-api
uv run --no-sync python tests/data/marketplaces/refresh.py yandex_market_notifications /path/to/yandex-market-notification-api
uv run --no-sync python tests/data/marketplaces/refresh.py ozon /path/to/swagger.json
uv run --no-sync python tests/data/marketplaces/refresh.py wb_items /path/to/02-items.yaml
uv run --no-sync python tests/data/marketplaces/refresh.py wb_orders /path/to/03-orders-fbs.yaml
uv run --no-sync python tests/data/marketplaces/refresh.py cdek /path/to/openapi_api_v2_integration.json
```

If refreshing Ozon from a mirror, pass its pinned download URL with
`--source-url`. Review the generated diff and run `tests.test_ym`,
`tests.test_ozon`, `tests.test_wb` and `tests.test_cdek` against PostgreSQL.
