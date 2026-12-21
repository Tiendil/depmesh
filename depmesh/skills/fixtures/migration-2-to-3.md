# `depmesh` Configuration Migration from 2 to 3

Use this step for configuration version 2. Start with `depmesh -p llm skill migrations` to preserve the original and record expected results.

## Find Names to Change

Version 3 requires relation IDs, check names, and property names to start with an ASCII letter or underscore. It also allows uppercase ASCII letters, plus dots and hyphens after the first character. Names are case-sensitive.

1. Look for leading digits in `relations` keys, `reverse_id` values, property names, and any `checks` keys. If none start with a digit, change only the top-level `version = 2` to `version = 3` and verify the result.
2. Choose a distinct replacement for each affected name. For example, use `_2_links` for `2_links` if that ID is free in both directions. Ask the developer to approve new property names. Keep the same meaning for each property.
3. Rename each declaration and update its references. Preserve the direction of each check's `relation` and each CLI `-r` filter. Update any scripts or other configuration files that use the old names.
4. Update property selectors in fileset definitions and on both sides of rules. Keep fileset names, glob captures, and variables unchanged. Set the top-level `version = 3` after the edits.

## Preserve a Link from the README to a Guide

In this example, both relation IDs and the property start with digits. The replacement names illustrate the new syntax. Quote dotted keys in TOML and use the property name without quotes in a selector.

### Version 2

```toml
version = 2

[filesets]
readme = "@/README.md"

[filesets.documents]
files = "@/docs/guide.md"
properties = { 2_kind = "guide" }

[relations.2_links]
reverse_id = "2_linked_by"
rules = ['readme => documents[2_kind="guide"]']
```

### Version 3

```toml
version = 3

[filesets]
readme = "@/README.md"

[filesets.documents]
files = "@/docs/guide.md"
properties = { "doc.kind" = "guide" }

[relations."docs.Links"]
reverse_id = "linked-by"
rules = ['readme => documents[doc.kind="guide"]']
```

## Verify the Result

```bash
depmesh -p llm relations
depmesh -p llm filesets inspect @/docs/guide.md
depmesh -p llm dependencies -r docs.Links @/README.md
depmesh -p llm dependencies -r linked-by @/docs/guide.md
```

For this example, expect the IDs `docs.Links` and `linked-by` and the property `doc.kind` with value `guide`. The first dependency query should return only `@/docs/guide.md` and the reverse query only `@/README.md`. Use your project's paths and IDs to compare the results with the original relationships.
