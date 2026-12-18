## Project context

`depmesh` is a Python CLI tool that helps coding agents understand dependencies between project artifacts.

Project behavior and architecture are specified in `./specs/`, indexed below.
Agents MUST read the relevant specifications before making changes.
Agents MUST NOT create, delete, or significantly change specifications without explicit developer instructions.
After adding, deleting, or significantly changing a specification, run `mise run harness:generate` to refresh the index in `AGENTS.md`.

The corresponding specifications in `llm-tool-cli` own the generic contracts for:

- configuration.
- paths.
- globs.
- output.

Depmesh's specifications define their application and tool-specific behavior.
