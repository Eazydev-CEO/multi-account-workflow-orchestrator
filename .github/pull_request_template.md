## What this changes

<!-- A short description, and the issue it closes if there is one. -->

## Why

<!-- The problem being solved. -->

## How it was verified

<!-- Commands run, and anything checked by hand. Screenshots for interface work
     (both themes, please). -->

```
ruff check .
python manage.py check
python manage.py makemigrations --check --dry-run
pytest
```

## Checklist

- [ ] `ruff check .`, `python manage.py check`, and `pytest` all pass
- [ ] No new migrations are missing (`makemigrations --check --dry-run`)
- [ ] No secrets, real credentials, personal data, or local paths are included
- [ ] Backend permission checks cover any new view or endpoint
- [ ] New org-scoped queries filter by `request.organization`
- [ ] Interface colours use theme tokens, and both themes were checked
- [ ] Any inline `<script>` carries `nonce="{{ request.csp_nonce }}"`
- [ ] Documentation updated (see the table in CONTRIBUTING.md)
- [ ] The change respects the compliance boundary — official provider APIs and
      approved credentials only
