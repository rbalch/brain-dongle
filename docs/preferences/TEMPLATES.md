# Preference template

Keep one preference per file. Run `make preferences` to read the current set in
`build/preferences.md`. Run `make preferences-check` to check names and content.
Both commands skip this template.

Use `P-MMDD-<slug>.md`. Take the month and day from the date and the slug from the
title. Use lowercase letters, digits and single dashes. Stop at a word boundary
within 60 characters. Repeat the ID and title in the bold text. Indent any
continuation lines by two spaces. Edit existing preferences in place.

```markdown
---
id: P-0115-example-preference     # P-MMDD-<slug>
title: "Example preference."      # one line; quote it if it contains a colon; the body's bold lead, line breaks collapsed; the slug comes from it
date: '2026-01-15'                # quoted YYYY-MM-DD, the day it was distilled; MMDD matches the id
---
- **P-0115-example-preference: Example preference.** What the human prefers, and why. Where it
  came from (the answer, the PR, the date).
```
