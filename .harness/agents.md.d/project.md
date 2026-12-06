## Project context

`depmesh` is a Python CLI tool that helps coding agents understand dependencies between project artifacts.

Project behavior and architecture are specified in `./specs/`, indexed below.
Agents MUST read the relevant specifications before making changes.
Agents MUST NOT create, delete, or significantly change specifications without explicit developer instructions.
When adding, deleting, or significantly changing a specification, regenerate `AGENTS.md` with `mise run harness:agents.md:generate`.

The corresponding specifications in `llm-tool-cli` own the generic contracts for:

- configuration.
- paths.
- globs.
- output.

Depmesh's specifications define their application and tool-specific behavior.
