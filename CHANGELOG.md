# Changelog

Until 1.0 a minor version may break code. How to change yours is under "Breaking".

## Unreleased

First public version.

- In a tool, `knows=` takes an agent that is at work, also by name, so an agent can ask a copy of a busy colleague.
- `Worker(role="...")` says who this one is, besides the docstring of the class.
- `examples/hire.py`: whoever hires fills in name, role, boundary, goal and stop.
- Agents call the tools of shared objects from code, in OpenCode's Code Mode: several in one script, and only what it returns goes into the conversation.
- A record that an agent gets or gives can have a `Who` in it. Before, this ended the run.
- In the picture a line runs from one to another when something is said.
- Runs made before this cannot be opened any more.
