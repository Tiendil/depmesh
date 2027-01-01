# `depmesh` Initialization

To upgrade an existing configuration, run `depmesh -p llm skill migrations`. The `init` command only creates new files.

## Create the Starter

Run this command in the project root to create `depmesh.toml`.

```bash
depmesh -p llm init
```

Initialization creates only the configuration file and never overwrites an existing entry. To choose another target, use `depmesh -p llm --config ./backend/depmesh.toml init`. The target directory becomes the project root.

The version 3 starter defines one relation with two directions, `governs` and `governed_by`. The example filesets, rules, status definitions and `conformance` policy are commented out. Leave the optional `[journal]` example commented out for console progress alone.

To try the example, uncomment the `[filesets]` table and the `rules` array. Adjust the paths to your project so the rules connect files. Each connected source and target pair forms a link.

Uncomment the top-level `[statuses]` table and the entire `conformance` policy, including its `statuses` array and `processors.assess` table. Run `depmesh -p llm tasks process conformance --scan` to create a task for each link and see the first action request. Choose `passed` or `failed` with the supplied command. Depmesh rescans and shows the next request, if any.

For fileset, property, rule, and policy syntax with TOML examples, run `depmesh -p llm skill configuration`.

## Find Relations in Your Project

Keep the starter relation if it fits. Define your own relations for the lookups people need, using the project's vocabulary.

Pick a file people often change. Identify the other files they consult, update, or regenerate when it changes. Check contributor guides, build tasks, and recent changes to confirm what connects each pair.

| Project | Where to look | Example IDs (canonical / reverse) |
|---|---|---|
| API or SDK | Code generation tasks that turn `api/orders.yaml` into `clients/orders.ts` | `generates` / `generated_from` |
| UI library | Component directories pairing `Button.tsx` with `Button.stories.tsx` | `has_story` / `story_for` |
| Monorepo | Package directories with their own `package.json` and `CHANGELOG.md` | `has_changelog` / `changelog_for` |
| Data pipeline | Import jobs pairing `data/orders.csv` with `schemas/orders.json` | `has_schema` / `schema_for` |
| Multilingual documentation | Parallel language directories with `en/install.md` and its translation `fr/install.md` | `has_translation` / `translation_of` |

## Choose Filesets Before Writing Rules

Group the files on each side by their role. Give each group a fileset name. A single document can have its own fileset. Decide which members should match using the project's paths and naming conventions.

The configuration skill illustrates two ways to connect files.

- `governs` connects one Python specification to every file in the `production` fileset.
- `tested_by` pairs each module with its corresponding test. The test's `named_for` property identifies the module by path.

Use a property when a shared value determines which files form a pair. Ask the developer to approve new property names or changes to their meaning.

If only changed targets need assessment, keep the full relation and use a Git fileset to filter processing. Using that fileset in the rule itself would make the relationships change with the diff.

## Describe Both Directions

Name each direction and describe the files it returns. Call the queried file an “artifact” by default. If the description calls the results “artifacts,” name the queried file's role.

The starter illustrates this with two descriptions.

- `governed_by` — Specifications that apply to the artifact.
- `governs` — Artifacts governed by the specification.

## Check the Configuration

For each relation, pick a representative pair and list the results you expect in each direction. Check the descriptions, fileset memberships, and query results using your project's IDs and paths. Review any fileset commands before running them. `filesets inspect` can run every configured fileset command.

In the configuration skill's test example, `tested_by` should return the matching test and `tests` should return its module.

```bash
depmesh -p llm relations
depmesh -p llm filesets members production
depmesh -p llm filesets inspect @/src/app.py @/src/tests/test_app.py
depmesh -p llm dependencies -r tested_by @/src/app.py
depmesh -p llm dependencies -r tests @/src/tests/test_app.py
```
