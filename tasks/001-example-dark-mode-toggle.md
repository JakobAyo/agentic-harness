---
id: T-001
title: Add a dark mode toggle to the navbar
depends_on: []
verify:
  - npm run lint
  - npm run test
  - npm run build
---

## Goal

Add a dark mode toggle to the navbar that switches the app between light and
dark themes and remembers the user's choice across page reloads.

## Context

- The navbar lives in `src/components/Navbar.tsx`.
- The theme is provided by `ThemeProvider` in `src/theme/ThemeProvider.tsx`.
- Existing tests use Vitest + Testing Library (`*.test.tsx`).

## Acceptance Criteria

- [ ] A toggle control is visible in the navbar.
- [ ] Activating it switches between light and dark themes app-wide.
- [ ] The selected theme persists to `localStorage` and is restored on reload.
- [ ] A unit test covers the persistence behaviour.
- [ ] `npm run lint`, `npm run test`, and `npm run build` all exit 0.

## Out of Scope

- Per-component theme overrides.
- Server-side persistence of the theme preference.
