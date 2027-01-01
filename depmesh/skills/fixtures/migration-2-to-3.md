# `depmesh` Configuration Migration from 2 to 3

Use this step for configuration version 2. Start with `depmesh -p llm skill migrations` to preserve the original and record expected results.

## Find Names to Change

Version 3 requires relation IDs, property names and fileset names to start with an ASCII letter or underscore. Later characters can also be ASCII digits. Fileset names also allow dots and hyphens after the first character. Names are case-sensitive. Uppercase ASCII letters are now allowed in relation IDs and property names.

1. Look for leading digits in `relations` keys, `reverse_id` values and property names. Check every fileset name against the new rule, including quoted names. For example, `2.guides`, `.docs` and `user guides` all need new names. If all names already comply, skip the renames and check symlinks below.
2. Choose a distinct replacement for each affected name. For example, use `_2_links` for `2_links` if that ID is free in both directions. Ask the developer to approve new property names. Keep the same meaning for each property.
3. Rename each declaration. Quote dotted fileset keys in TOML. Update fileset references and property selectors in fileset definitions and on both sides of rules. Keep glob captures and variables unchanged.
4. Update any scripts or other configuration files that use the old names. Preserve the direction of each CLI `-r` filter.

## Check Symlinks

Version 3 globs follow file and directory symlinks. For example, if `docs/shared` points outside the project, `@/docs/**/*.md` can now select `@/docs/shared/guide.md`. Each matching path counts separately.

Check which filesets can gain members. Ask the developer whether to keep new relationships or narrow the selections. If names already comply and selections need no edits, change only the top-level `version = 2` to `version = 3`. Otherwise set `version = 3` after the edits.

## Preserve a Link from the README to a Guide

In this example, both relation IDs, the property name and the fileset name `2.guides` start with digits. The fileset declaration and the rule use the same replacement names, `docs.guides` and `doc_kind`.

### Version 2

```toml
version = 2

[filesets]
readme = "@/README.md"

[filesets."2.guides"]
files = "@/docs/guide.md"
properties = { 2_kind = "guide" }

[relations.2_links]
reverse_id = "2_linked_by"
rules = ['readme => 2.guides[2_kind="guide"]']
```

### Version 3

```toml
version = 3

[filesets]
readme = "@/README.md"

[filesets."docs.guides"]
files = "@/docs/guide.md"
properties = { doc_kind = "guide" }

[relations.docs_Links]
reverse_id = "linked_by"
rules = ['readme => docs.guides[doc_kind="guide"]']
```

## Add Policies Separately

Version 2 had no policy definitions. You can finish the migration without adding policies. To add a policy in version 3, run `depmesh -p llm skill configuration` for examples. Describe each status once in the top-level `[statuses]` table. In each policy's `statuses` array, list the allowed names in processing order, including `pending` and at least one result status. Define exactly one processor for `pending`. Use an `action_request` processor if the caller should assess each pair.

## Verify the Result

Preview affected filesets with `depmesh -p llm filesets members NAME` and check for unexpected paths through symlinks.

```bash
depmesh -p llm relations
depmesh -p llm filesets inspect @/docs/guide.md
depmesh -p llm dependencies -r docs_Links @/README.md
depmesh -p llm dependencies -r linked_by @/docs/guide.md
```

For this example, expect the IDs `docs_Links` and `linked_by`. The guide should belong to `docs.guides` with `doc_kind` set to `guide`. The first dependency query should return only `@/docs/guide.md` and the reverse query only `@/README.md`. Use your project's paths and IDs to compare the results with the original relationships.
