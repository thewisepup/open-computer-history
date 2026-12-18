# Computer History

A local activity layer that any AI assistant can query. It takes raw capture
from [ActivityWatch](https://activitywatch.net/) and a macOS capture agent
into a local SQLite store and, eventually, attributes it to projects and
types of work.

Everything runs on your Mac, is read-only toward ActivityWatch, binds only to
loopback and has no authentication.

- [AGENTS.md](AGENTS.md): start here, for setup, checks and where things are.
- [Check stages](docs/agents/checks.md) explains when each check runs.
- [docs/](docs/): the design ([DESIGN.md](docs/DESIGN.md)), the milestones
  ([milestones.md](docs/milestones.md)) and the product requirements
  ([PRD.md](docs/PRD.md)).
- [computer_history/cli/README.md](computer_history/cli/README.md): every
  `computer-history` command, with examples.
- [capture-agent/README.md](capture-agent/README.md): the Swift capture
  agent's build, install and test commands, and its spool record format.
