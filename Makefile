# Shortcuts for the verification commands in AGENTS.md.

.PHONY: test lint

# tests.settings takes DATABASE_URL from the environment, then .env.
test:
	uv sync --locked
	uv run --no-sync python manage.py test tests errors filemanager --settings=tests.settings --noinput

# Lints tracked files only, skipping local untracked clones.
lint:
	git ls-files -z '*.py' | xargs -0 uv run --no-sync flake8
