# Agent skills published to every workspace session

Each `<name>/SKILL.md` here is copied to `~/.claude/skills/<name>/` by the
agent-workspace init container on every pod start, the same way
`code-tree-CLAUDE.md` becomes `~/code/CLAUDE.md`. Edit them here, not in
`~/.claude/skills`: the copy there is overwritten on the next restart.

To refresh without a restart:

    cp -R docs/agent-skills/<name>/. ~/.claude/skills/<name>/
