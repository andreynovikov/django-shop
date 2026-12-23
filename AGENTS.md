# django-shop

How things work is in the module docstrings and `deploy/README.md`; this file holds the rules they don't make obvious.

## Scope and architecture

- Django backend for the Швейный Мир family of shops: Python 3.13, Django 6.1, DRF, PostgreSQL, Celery/Redis and memcached (versions in `pyproject.toml`/`uv.lock`). Verbose names and UI text are in Russian; keep them so. Code comments are in English.
- The backend lives on `main`; other branches (`sworld`, `family`, `janome`, `singer`, `dortak`) are Next.js storefronts. Never merge backend changes into them. Backend changes reach `main` only through a pull request from a feature branch, never by a direct push, so that automated code reviews run on them; only the fix of an emergency amendment made on the server (see `deploy/README.md`) is pushed to `main` directly. Backend work is finished when its pull request is merged into `main`: merge your own pull request once its automated review has no findings at all, and address any finding first; while the review is off (see "PR review" in `deploy/README.md`), merge it once the tests pass and the owner agrees. Storefront commits still go straight to their branches. The backend is deployed, once the pull request is merged, by the Backend deploy workflow or `sudo deploy-backend` (see "Backend deployment" in `deploy/README.md`). Say what a backend change needs beyond that deploy: the Ansible tag when nginx, units or storefront deployment change; manual data steps; migrations a rollback would leave applied.
- This file is the project's only instruction file; `CLAUDE.md` just imports it. Keep reusable preferences out of it (`~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`), and historical rollout status and private operational findings too. Current code and CI win over stale details.
- `sewingworld/` is the project package and an app: REST views and serializers by domain in `sewingworld/api/` and `sewingworld/serializers/` (shared pieces in `common.py`), the DRF router in `sewingworld/urls.py`, product filters and facets in `sewingworld/filters.py`, the admin site (`SWAdminSite`), SMS gateways (provider chosen in constance) and middleware.
- `shop/` holds the domain, models/admins split into `shop/models/` and `shop/admin/`; export new models through `shop/models/__init__.py` and its `__all__`. Order-admin logic goes in `order_supply.py`, `order_shipping.py`, `order_cdek.py`, `order_editing.py`, list filters in `order_filters.py`. The user model is `shop.ShopUser`.
- Settings are the package `sewingworld.settings`: add settings to the matching topic module. `ADMIN=True` loads `.env.admin` over `.env` and selects the 2FA admin; otherwise the public API at `/api/v0/` and payment/document endpoints. API and admin are separate uWSGI apps sharing the code.
- `blog` and `forum` are content apps. Forum models use legacy tables with `managed = False`; do not create migrations to manage them.
- `integrations/` holds the apps `ym`, `ozon`, `wb`, `yookassa`, `cdek` (no models: CDEK's accounts and shipments are `shop` models) and the helper `unisender`. The marketplaces' order exchanges (Ozon, WB, YM) share `integrations/orders.py`: put what they have in common there, and keep only their API, product lookup and status meanings in the app. Callbacks are under `/integrations/<app>/`, reached through the storefront hosts; the API host serves only `/api/v0/`. Task names are `integrations.<app>.tasks.<function>`, used by `shop/health.py`'s `OPERATIONS`, stored `HealthCheck` rows and the beat schedule; a rename needs forwarders from the old names while queued messages carry them. The bonus program is paused until the business revives it: keep its code (`Bonus`, `ShopUser.bonuses`, the 1C bonus import) though nothing updates the balances; the 1C stock/price import is active.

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

`make test` (sync and tests) and `make lint` are shortcuts for these; keep the `Makefile` in step with them.

Other commands (prefix with `uv run --no-sync`):

```bash
python manage.py runserver
python manage.py makemigrations <app>
celery -A sewingworld worker -Q default,priority,integrations,import,revalidation
celery -A sewingworld beat              # schedules are stored in the DB (django_celery_beat)
python manage.py rerun_task <task_id>   # re-run a stored Celery task result
python manage.py cleanup_legacy_phones  # repair or remove accounts whose phone is not +7; reports only, --apply changes
python manage.py cleanup_modulpos_orders  # take orders no longer sent off ModulPOS terminals; lists only, --apply changes
python manage.py cleanup_product_images  # link media/products/ files named after products, delete unused ones; lists only, --apply changes
python manage.py cleanup_legacy_links  # rewrite stored HTML's links to the old site's addresses (shop/legacy_links.py); lists only, --apply changes
python manage.py list_small_product_images  # products whose main image is under --min-size (400) px on its longer side; lists only
python manage.py update_fts_vector      # rebuild the product search's index, as shop.tasks.update_search_index does each night
python manage.py evaluate_search queries.txt  # how the product search answers a file of real queries; lists only
python manage.py backup_db --dry-run    # hourly pg_dump into restic; --kind full|hot|config|media forces a kind
python manage.py postman_spec /tmp/spec.json  # OpenAPI spec of the Postman collection, see postman/README.md
```

- Add new Python files to the lint invocation. `.flake8` ignores E501; follow PEP 8 and existing formatting otherwise.
- Use f-strings in new code; convert `%` formatting only in lines already being edited. Keep `%` in logging arguments, translated strings (`_('%(name)s') % {...}`) and SQL placeholders; move HTML snippets to `format_html`. When converting, mind tuple operands, width/precision and `%d`'s integer check.
- Tests are unittest/Django cases in `tests/` with explicit labels. Only `errors` and `filemanager` dependency tests belong in the suite.
- CI uses PostgreSQL 16; report any major-version difference. If the local role cannot create databases, use a private cluster on TCP `127.0.0.1`. Review generated migrations for unrelated model drift.
- Backup/restore checks need matching PostgreSQL client tools, `jq`, restic >= 0.17 and `restic-rest-server`. A skipped prerequisite check is not verification.
- Report changes, verification and unresolved issues. Check normal runtime settings too when changing deployment/environment configuration.

## API

- Before work on `/api/v0/`, its serializers, product filters, site selection or product query performance, or verification against the storefronts, read `sewingworld/api/README.md`.
- API code must use `request.site`. Product-list parameters are declared in `ProductFilterSet` and OpenAPI, and the storefronts' contract tests check the schema.

## Accounts and communication

- API phone validation accepts Russian `+7` numbers only, not Kazakhstan's +7 0xx, 6xx and 7xx (the shops don't deliver abroad); don't apply it to marketplace/system records. Registration and phone changes require an SMS code (`PhoneCode`). Silent checkout/preorder/warranty accounts stay unverified until SMS login; first verification resets email verification and voids earlier confirmation links. Until then the API puts no new address into the account's email, it only clears it; only an order gives one to an account without an address.
- Passwords: at least eight characters, no complexity rules, no lockout. Reveal an occupied email only after a correct SMS code.
- Customer mail requires `email_verified`; order mail waits for confirmation (see `shop/tasks/user_interaction.py`).
- Reading all users/orders takes `shop.api_read_users`/`shop.api_read_orders`, checked by `reads_all()` in `sewingworld/api/common.py` without the superuser shortcut. Writes stay limited to the caller's own records, and anyone else's account answers 404, as a missing one does.
- Keep basket restore/clear and logout as POST. Preserve CSRF/session protections and the cookie compatibility period below.

## Signals, tasks and stock

- Model saves enqueue SMS, mail, marketplace updates, POS sync and revalidation; orders of integrations with `uses_api=True` skip customer notifications. Queue work requiring committed state with `transaction.on_commit`.
- Keep the `before_task_publish` PENDING result records in `sewingworld/signals.py` (used for monitoring), not even as a lock-contention workaround.
- Preserve explicit task names `shop.tasks.<function>`: persisted schedules, queued tasks and stored results depend on them. Task bundles are in `shop/tasks/`; staff Telegram posts go through their own tasks (`notify_staff`, `notify_alerts`) so a Telegram failure never repeats a mail or fails an import. Queues: `default`, `priority`, `integrations`, `import`, `revalidation`; add a new one to `health.QUEUES`. A task's queue is its entry in `CELERY_TASK_ROUTES` (`sewingworld/settings/celery.py`), not a `queue=` option of the task (deprecated in Celery 5.7). Preserve retries/backoff.
- Marketplace tasks run on the `integrations` queue, wrap their API exchange in `health.monitor()` and raise `IntegrationFailure` with the reply's status and body (`shop/health.py`); a reply whose status `health.retryable()` accepts raises an `OSError`, which they retry. Monitoring outside Celery: "Health check" in `deploy/README.md`.
- Staff edit orders under `shop/order_lock.py`; background changes go through `update_order` (with `append` for added text), or a marketplace's `OrderExchange`, never a plain save.
- Admin notices (`sewingworld/notifications.py`) are a convenience: pages must work without them.
- The 1C import runs as an `ImportRun` on the `import` queue (`shop/models/import_run.py`, "The import worker" in `deploy/README.md`); stock corrections can't be saved while it runs, and the product page saves only the fields staff changed, keeping the prices it imported.
- `product.num = -1` means recount; keep `Product.save_stock()` so post-save receivers run. Count marketplace/feed stock in bulk with `Product.get_stocks()`; clamp computed stock at zero so it never becomes a perpetual recount marker.

## Revalidation

- Keep `shop/revalidation.py` tags aligned with storefront `lib/queries/cache-tags.ts`. A new model shown on a static page needs change receivers here and tags on frontend requests. Bulk updates collect IDs and call `revalidate_products()` once. Update `shop/signals.py`'s `REMEMBERED` when old slugs, URLs or relationships matter.

## Admin HTML and independent packages

- Admin icons are Tabler's (`ti ti-…` webfont, and `staticfiles/admin/img/` replacing Django's files with the same names, sizes and sprite layouts). When `tests/test_admin_icons.py` fails after a Django upgrade, rerun `manage.py admin_icons <@tabler/icons package dir>`.
- Clean editor HTML in admin forms, not storefront code or model `save()`: products, adverts and stores with `shop.tidy.tidy_html5`, news with strict cleanup.
- Use `HTMLTextarea` only for fields storefronts render as HTML, updating `tests/test_html_fields.py` with the form. Add new file-field `upload_to` folders to `FILEMANAGER_PROTECTED` in `sewingworld/settings/admin.py`.
- Mark functions handling secrets with `@sensitive_variables()`: `ErrorCaptureMiddleware` captures frames' locals, those of urllib, http.client and urllib3 below the call included, and the decorator also hides those. Give every call to another service a timeout (`tests/test_outbound_timeouts.py` reads the code for them).
- `errors`, `filemanager`, `reviews` and other independent packages are changed and tested in their own repositories and consumed as releases; never patch installed packages or rely on local clones. They release from annotated `vX.Y.Z` tags: get explicit push/release authorization. Afterwards `uv add --refresh-package <pkg> '<pkg>>=<version>'`. Independent apps need English catalogs as well as Russian; tests expecting English must activate `en`.

## Operations

- Infrastructure, deployment, Celery units, frontends, backups and monitoring: `deploy/README.md`; the Ansible playbook: `deploy/ansible/README.md`; Postman: `postman/README.md`. Read the relevant one before infrastructure changes.
- Change nginx in `deploy/ansible/roles/server/files/nginx/`, never on the server. Site logs go to `/var/log/nginx`, never into `/www`.
- Test playbook changes on a local systemd container with Pebble as the ACME server, never against production or Let's Encrypt.
- Preserve per-connection `lock_timeout=5s` and its propagation to `pg_dump` (`sewingworld/settings/__init__.py`). Put frequently changing models in `DB_BACKUP['HOT_MODELS']`, log tables in `EXCLUDE_DATA_APPS`.
- Keep `postman/prerequest.js`, `postman/test.js` and `tests/test_postman_spec.py` in sync; retain `allowSideEffects`. Look up current Postman IDs rather than assuming old ones.
- The repository is public. Never commit `SERVER.md`, `PROBLEMS.md`, `server_inspection.txt`, `inventory.yml`, credentials, TLS keys, `htpasswd` or quotations of their findings; hashes/tokens belong in ansible-vault. Consult those gitignored records for infrastructure details and known issues, and recheck code before acting.
