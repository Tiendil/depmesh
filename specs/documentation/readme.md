# README Documentation

## Goal of the document

This document describes the root README's content, structure, and tone.

## Scope

This specification covers the root `README.md`.
The following are out of scope:

- publishing.
- generated help.
- detailed CLI/configuration syntax.
- agent development rules.
- other documentation.

## Audience

The README MUST primarily address humans discovering Depmesh.
It MAY discuss coding agents but MUST NOT duplicate the full built-in agent skills.
It SHOULD quickly explain:

- the problem and Depmesh's role.
- how to try main commands.
- where to find detailed usage and configuration documentation.
- how to develop the project.

## Source Material

The README MUST reflect current `./specs/` behavior and architecture.
It MAY use `pyproject.toml` for package identity, repository links, and installation context.
Existing prose MUST NOT override conflicting specs or metadata.

## Structure

The README MUST start with one project-name h1, followed by introductory paragraphs that SHOULD explain its value plainly.
The introduction SHOULD explain a problem a first-time reader can recognize.
It SHOULD compare the reader's existing workflow with what Depmesh lets them do when that comparison explains why the tool is useful.

These h2 sections MUST follow in order:

1. `Example`
2. `Rationale`
3. `Features`
4. `Quick Usage`
5. `Installation`
6. `Configuration`
7. `Specifications`
8. `Development`

`Example` MUST be the first h2.
`Features` MUST use compact bullets with bold feature names and short descriptions.
Additional h2 sections MUST NOT appear without updating this specification.
Helpful lower-level subsections MAY appear; deep implementation details SHOULD be avoided.

## Content Requirements

The README MUST explain:

- Depmesh is a CLI for discovering dependencies between project artifacts and running checks on related files.
- Useful results require useful project-specific `depmesh.toml` configuration.
- This repository uses Depmesh; its `depmesh.toml` is a real example.
- `depmesh init` creates starter configuration that should be reviewed and edited.
- Coding agents can help fill `depmesh.toml`.
- protocol audiences, command-specific defaults, and placement of global options before subcommands.
- buffered result delivery and final warnings.
- stdout output cells and nonzero exits for expected failures, distinguished from framework parsing diagnostics on stderr.
- configuration discovery, explicit selection, and the bases for configured paths and CLI inputs.
- merged, deduplicated multi-artifact queries, with grouped text output and individual dependency records for automation.
- The working-tree CLI runs on the host through mise with uv and an installed Python interpreter.
- Development tests run in Docker, with mise examples for building the image, running tests, and invoking the host CLI.
- The shared harness provides reusable instructions, specifications, skills, and workflow fragments without requiring its checkout for ordinary development.

The README MUST:

- link configuration descriptions to the configuration behavior spec.
- link command descriptions to the CLI behavior spec.
- link detailed-documentation guidance to the skill fixture spec or mention built-in skills.
- identify `./specs/` as the behavior and architecture source.
- link to the generated specification index in `AGENTS.md`.
- link the shared harness repository and describe preparation, approved updates, regeneration, and project source-lock verification.
- include PyPI installation examples with both `uv` and `pip`.
- include a short `AGENTS.md` snippet directing agents to use Depmesh.

The `Example` section MUST show only a dependency query with default human output, omitting the protocol option.
It MUST mention `-p llm` and `-p automation` for more structured output.

It MUST mention and illustrate these primary workflows:

- List relations — command example: `depmesh relations`.
- Query dependencies — command example: `depmesh dependencies ...`.
- Initialize configuration — command example: `depmesh init`.
- Read built-in skills — command example: `depmesh skill usage`.

The introduction and `Features` MUST explain that configured checks can automate assessments of related files.
`Quick Usage` MUST illustrate a two-stage check using this repository's `codex_cli` processors and link to their configuration.
The walkthrough MUST identify the prerequisites for running Codex and which commands can start a session.
It MUST show how to do the following in one [check context](../behavior/check_records.md#check-contexts).

- Scan the check without starting processors.
- Limit [processing](../behavior/cli.md#process-check-records) to a specific target and stop before independent review.
- Inspect the saved result and explain when review is needed.
- Resume from the saved report and inspect the reviewer's decision.

The README MUST explain [result reuse](../behavior/check_records.md#matching-and-reuse) when the file versions match.
It MUST explain how to reassess the same files after changing the assessment criteria.
It MUST distinguish suppressed output on failure from [processor results already saved](../behavior/processing.md#execution-and-resumption).

Human-facing examples SHOULD use command defaults.
Captured output MUST identify its protocol and follow the selected protocol's current formatting.
Examples showing generated ids MUST explain their placeholders or variability.

## Style

The README SHOULD be:

- concise.
- practical.
- confident.
- accurate.

It SHOULD use short explanations, bullets, and commands.

It SHOULD avoid promises of unimplemented behavior and exhaustive manual content; detailed guidance belongs in skills and specs.
