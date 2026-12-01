# django-shop

How things work is in the module docstrings and `deploy/README.md`; this file holds the rules they don't make obvious.

## Scope and architecture

- Django backend for the Швейный Мир family of shops: Python 3.13, Django 6.1, DRF, PostgreSQL, Celery/Redis and memcached (versions in `pyproject.toml`/`uv.lock`). Verbose names and UI text are in Russian; keep them so. Code comments are in English.
- The backend lives on `main`; other branches (`sworld`, `family`, `janome`, `singer`, `dortak`) are Next.js storefronts. Never merge backend changes into them. It is deployed by the Backend deploy workflow or `sudo deploy-backend` (see "Backend deployment" in `deploy/README.md`). Say what a backend change needs beyond that deploy: the Ansible tag when nginx, units or storefront deployment change; manual data steps; migrations a rollback would leave applied.
- This file is the project's only instruction file; `CLAUDE.md` just imports it. Keep reusable preferences out of it (`~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`), and historical rollout status and private operational findings too. Current code and CI win over stale details.
- `sewingworld/` is the project package and an app: REST views and serializers by domain in `sewingworld/api/` and `sewingworld/serializers/` (shared pieces in `common.py`), the DRF router in `sewingworld/urls.py`, product filters and facets in `sewingworld/filters.py`, the admin site (`SWAdminSite`), SMS gateways (provider chosen in constance) and middleware.
- `shop/` holds the domain, models/admins split into `shop/models/` and `shop/admin/`; export new models through `shop/models/__init__.py` and its `__all__`. Order-admin logic goes in `order_supply.py`, `order_shipping.py`, `order_editing.py`, list filters in `order_filters.py`. The user model is `shop.ShopUser`.
- Settings are the package `sewingworld.settings`: add settings to the matching topic module. `ADMIN=True` loads `.env.admin` over `.env` and selects the 2FA admin; otherwise the public API at `/api/v0/` and payment/document endpoints. API and admin are separate uWSGI apps sharing the code.
- `blog` and `forum` are content apps. Forum models use legacy tables with `managed = False`; do not create migrations to manage them.
- `integrations/` holds the apps `ym`, `ozon`, `wb`, `sber`, `yookassa` (no models) and the helpers `unisender`, `rarus` (not installed; nor is `mptt_urls`). Callbacks are under `/integrations/<app>/`, reached through the storefront hosts; the API host serves only `/api/v0/`. Task names are `integrations.<app>.tasks.<function>`, used by `shop/health.py`'s `OPERATIONS` and stored `HealthCheck` rows; keep `FORMER_NAMES` (and ym's `LEGACY_TASKS`) forwarders until the beat schedule and queues no longer use them. The bonus program and its 1C bonus import are retired despite remaining code; the 1C stock/price import is active.

## Dependencies and setup

- Use uv and `.venv`: `uv sync --locked`, then `uv run --no-sync`. Add direct dependencies with `uv add`, update with `uv lock --upgrade-package <name>`; keep `uv.lock` in step.
- Preserve the Django override required by django-celery-beat and django-prometheus, and the `django-more-admin-filters` fork on `simple-list-filter` (it provides `SimpleDropdownFilter`).
- Runtime needs a root `.env` (the required keys are those `tests/settings.py` defaults; integration credentials are read in `sewingworld/settings/integrations.py`) and a `logs/` directory. Never copy credentials into instructions or tracked files.
- `--settings=tests.settings` supplies env defaults and logging, but tests need PostgreSQL and a role with `CREATEDB`; set `DATABASE_URL` explicitly. Never substitute SQLite (arrays, JSON lookups, full-text search).
- Local untracked clones and the `more_admin_filters` symlink can shadow installed packages. For CI parity, export tracked plus intended new files to a scratch checkout and use locked dependencies.

## Verification

```bash
uv sync --locked
uv run --no-sync python manage.py check --settings=tests.settings
uv run --no-sync python manage.py test tests errors filemanager --settings=tests.settings
git ls-files -z '*.py' | xargs -0 uv run --no-sync flake8   # avoids local untracked clones
```

Other commands (prefix with `uv run --no-sync`):

```bash
python manage.py runserver
python manage.py makemigrations <app>
celery -A sewingworld worker -Q default,priority,integrations,import,revalidation
celery -A sewingworld beat              # schedules are stored in the DB (django_celery_beat)
python manage.py rerun_task <task_id>   # re-run a stored Celery task result
python manage.py cleanup_legacy_phones  # repair or remove accounts whose phone is not +7; reports only, --apply changes
python manage.py backup_db --dry-run    # hourly pg_dump into restic; --kind full|hot|config forces a kind
python manage.py postman_spec /tmp/spec.json  # OpenAPI spec of the Postman collection, see postman/README.md
```

- Add new Python files to the lint invocation. `.flake8` ignores E501; follow PEP 8 and existing formatting otherwise.
- Use f-strings in new code; convert `%` formatting only in lines already being edited. Keep `%` in logging arguments, translated strings (`_('%(name)s') % {...}`) and SQL placeholders; move HTML snippets to `format_html`. When converting, mind tuple operands, width/precision and `%d`'s integer check.
- Tests are unittest/Django cases in `tests/` with explicit labels. Only `errors` and `filemanager` dependency tests belong in the suite.
- CI uses PostgreSQL 16; report any major-version difference. If the local role cannot create databases, use a private cluster on TCP `127.0.0.1`. Review generated migrations for unrelated model drift.
- Backup/restore checks need matching PostgreSQL client tools, `jq`, restic >= 0.17 and `restic-rest-server`. A skipped prerequisite check is not verification.
- API/storefront verification: local Django with frontend `API_SERVER=http://127.0.0.1:8000` (its `.env` may point at production). Reuse the user's running server; restart your own `--noreload` server after backend changes and stop it only by its PID. Storefront Playwright tests live in `~/Workspace/cartzilla`; writing tests must use its `backend` fixture with `blockApiWrites` enabled. The local database holds real integration/SMS configuration, so local writes are not harmless.
- Schema for frontend contract tests: `manage.py spectacular --settings=tests.settings --format openapi-json --file /tmp/django-shop-schema.json`, set `API_SCHEMA` to it, and refresh frontend `tests/.cache/openapi.json` after backend changes.
- Rule out backend latency, stale servers/schema and PostgreSQL connection exhaustion (threaded runserver) before blaming Playwright timeouts on the frontend.
- Report changes, verification and unresolved issues. Check normal runtime settings too when changing deployment/environment configuration.

## Sites and API contracts

- `SiteProfile` extends `django.contrib.sites`. API code must use `request.site`. `settings.SITE_ID` (the main site, whose in-progress orders reserve stock) is distinct from request-site selection.
- `FrontendKeyMiddleware` (`/api/v0/`) and `SiteDetectionMiddleware` are documented in `sewingworld/middleware.py`; the latter is not a replacement for the key. Keyless writes require token authentication. Preserve browser `Origin` forwarding for CSRF checks. `SECURE_SSL_REDIRECT` stays off (nginx redirects).
- For site-specific tests, use the existing local `SiteProfile.frontend_key` and restore any key changed. Default-site reads can look correct even when a key is rejected.
- Declare product-list parameters in `ProductFilterSet` and OpenAPI: storefront contract tests reject unknown ones. Coordinate with storefront `src/lib/search-params.ts`.
- Preserve range syntax (`price=a-b`, `cost=a-b`), `variations=` meaning no variations, `ta=1` returning title strings; `text` with `ta` keeps relevance order, and empty `ordering=` must not discard it.
- `price` is list price, `cost` includes site discounts. Keep `Product.site_cost()` and SQL `Product.with_site_cost()` consistent; keep `price` compatibility and price bounds in sitemap/XML feeds.
- `Category.filters` metadata: `id`, `label`, `unit`, `choices`, `attrs.step/min_value/max_value`, `class`, `widget`. Preserve the strings `NullBooleanField`, `ChoiceField`, `MultipleChoiceField`, `ShopRangeWidget`, `ShopSliderWidget`. Facets reflect other active filters.
- `NonNullModelSerializer` omits null, empty-string and empty-list fields. Use `NumberReadOnlyField`/`IntegerReadOnlyField` for numeric properties and return annotations on serializer methods. Explicit schema response mappings must keep success responses alongside errors.

## Accounts and communication

- API phone validation accepts `+7` only; don't apply it to marketplace/system records. Registration and phone changes require an SMS code (`PhoneCode`). Silent checkout/preorder/warranty accounts stay unverified until SMS login; first verification resets email verification.
- Passwords: at least eight characters, no complexity rules, no lockout. Reveal an occupied email only after a correct SMS code.
- Customer mail requires `email_verified`; order mail waits for confirmation (see `shop/tasks/user_interaction.py`).
- Reading all users/orders takes `shop.api_read_users`/`shop.api_read_orders`, checked by `reads_all()` in `sewingworld/api/common.py` without the superuser shortcut. Writes stay limited to the caller's own records.
- Keep basket restore/clear and logout as POST. Preserve CSRF/session protections and the cookie compatibility period below.

## Signals, tasks and stock

- Model saves enqueue SMS, mail, marketplace updates, POS sync and revalidation; orders of integrations with `uses_api=True` skip customer notifications. Queue work requiring committed state with `transaction.on_commit`.
- Keep the `before_task_publish` PENDING result records in `sewingworld/signals.py` (used for monitoring), not even as a lock-contention workaround.
- Preserve explicit task names `shop.tasks.<function>`: persisted schedules, queued tasks and stored results depend on them. Task bundles are in `shop/tasks/`; staff Telegram posts go through their own tasks (`notify_staff`, `notify_alerts`) so a Telegram failure never repeats a mail or fails an import. Queues: `default`, `priority`, `integrations`, `import`, `revalidation`; add a new one to `health.QUEUES`. Preserve retries/backoff.
- Marketplace tasks wrap their API exchange in `health.monitor()` and raise `IntegrationFailure` with the reply's status and body (`shop/health.py`). Monitoring outside Celery: "Health check" in `deploy/README.md`.
- Staff edit orders under `shop/order_lock.py`; background changes go through `update_order` (with `append` for added text), never a plain save.
- Admin notices (`sewingworld/notifications.py`) are a convenience: pages must work without them.
- The 1C import runs as an `ImportRun` on the `import` queue (`shop/models/import_run.py`, "The import worker" in `deploy/README.md`); products can't be saved while it runs.
- `product.num = -1` means recount; keep `Product.save_stock()` so post-save receivers run. Count marketplace/feed stock in bulk with `Product.get_stocks()`; clamp computed stock at zero so it never becomes a perpetual recount marker.

## Revalidation and performance

- Keep `shop/revalidation.py` tags aligned with storefront `lib/queries/cache-tags.ts`. A new model shown on a static page needs change receivers here and tags on frontend requests. Bulk updates collect IDs and call `revalidate_products()` once. Update `shop/signals.py`'s `REMEMBERED` when old slugs, URLs or relationships matter.
- Apply product serializers' `prefetch()` before serialization; reuse prefetched `site_prices`, batch stock, avoid wide-row `DISTINCT` through many-to-many joins, keep `pk` as an ordering tie-breaker.
- Use `count_queries` in `tests/clients.py` so query counts don't grow with result size. psycopg 3, pooling and extra indexes measured no gain: look at query counts and Python work first. A driver migration must also handle psycopg2 `cursor.copy_from` in the stock import.
- Benchmarks: measure cold/warm stock, roll back incidental writes, set the frontend key and allowed host, and clear `connection.queries_log` (9,000-query cap).

## Admin HTML and independent packages

- Admin icons are Tabler's (`ti ti-…` webfont, and `staticfiles/admin/img/` replacing Django's files with the same names, sizes and sprite layouts). When `tests/test_admin_icons.py` fails after a Django upgrade, rerun `manage.py admin_icons <@tabler/icons package dir>`.
- Clean editor HTML in admin forms, not storefront code or model `save()`: products, adverts and stores with `shop.tidy.tidy_html5`, news with strict cleanup.
- Use `HTMLTextarea` only for fields storefronts render as HTML, updating `tests/test_html_fields.py` with the form. Add new file-field `upload_to` folders to `FILEMANAGER_PROTECTED` in `sewingworld/settings/admin.py`.
- Mark functions handling secrets with `@sensitive_variables()`: `ErrorCaptureMiddleware` captures frames' locals.
- `errors`, `filemanager`, `reviews` and other independent packages are changed and tested in their own repositories and consumed as releases; never patch installed packages or rely on local clones. They release from annotated `vX.Y.Z` tags: get explicit push/release authorization. Afterwards `uv add --refresh-package <pkg> '<pkg>>=<version>'`. Independent apps need English catalogs as well as Russian; tests expecting English must activate `en`.

## Operations

- Infrastructure, deployment, Celery units, frontends, backups and monitoring: `deploy/README.md`; the Ansible playbook: `deploy/ansible/README.md`; Postman: `postman/README.md`. Read the relevant one before infrastructure changes.
- Change nginx in `deploy/ansible/roles/server/files/nginx/`, never on the server, and check a change doesn't reintroduce a weakness recorded in `PROBLEMS.md`. Site logs go to `/var/log/nginx`, never into `/www`.
- Test playbook changes on a local systemd container with Pebble as the ACME server, never against production or Let's Encrypt.
- Preserve per-connection `lock_timeout=5s` and its propagation to `pg_dump` (`sewingworld/settings/__init__.py`). Put frequently changing models in `DB_BACKUP['HOT_MODELS']`, log tables in `EXCLUDE_DATA_APPS`.
- Keep `postman/prerequest.js`, `postman/test.js` and `tests/test_postman_spec.py` in sync; retain `allowSideEffects`. Look up current Postman IDs rather than assuming old ones.
- The repository is public. Never commit `SERVER.md`, `PROBLEMS.md`, `server_inspection.txt`, `inventory.yml`, credentials, TLS keys, `htpasswd` or quotations of their findings; hashes/tokens belong in ansible-vault. Consult those gitignored records for infrastructure details and known issues, and recheck code before acting.

## Compatibility work requiring coordination

- Keep `CookieRenameMiddleware`, the legacy `sessionid` fallback and their tests until at least **2026-12-07**. Coordinate cleanup with all five storefronts' legacy `csrftoken` support after verifying the transition completed; the date alone does not confirm it.
- `SEARCH_FACETS` still includes `price` and `cost`. Remove the old facet only once consumers use `cost`; retain the `price` API contract. The user updates category filter/order data manually after frontend deployment (no data migration); do not assume that happened.
