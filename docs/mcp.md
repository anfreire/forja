# The MCP server

One tool, `compress(path, output?)` — the same single capability, offered
to an agent. It takes a path rather than bytes: megabytes of base64
through a model's context is the opposite of compression. It compresses in
place unless `output` says otherwise, and in place is safe: the result is
never larger and never below the quality floor, so overwriting is at worst
a no-op. It returns the one-line receipt.

A path only means something on the machine that holds the file, so the
door to pick follows from where the files live. Agents on the forja host —
or sharing a directory with it — speak to the served door below. An agent
somewhere else entirely has no path to offer: hand its bytes to the
[API](api.md) instead, which is the door where bytes travel.

## HTTP, the served door

```sh
docker compose --profile mcp up      # streamable HTTP at http://localhost:8001/mcp
```

```json
{ "mcpServers": { "forja": { "url": "http://localhost:8001/mcp" } } }
```

The container serves `FORJA_WORK` (default: the directory compose runs
from) mounted at `/work`, so `compress("/work/photo.png")` means
`$FORJA_WORK/photo.png`. One server carries every client — one person's
fleet of agents, or several people pointed at one host — throttled to
`FORJA_JOBS` searches at once; point `FORJA_WORK` at the directory they
share.

The port binds to loopback by default. An MCP door on the LAN is an
unauthenticated hand on everything under `FORJA_WORK` — widen `FORJA_BIND`
deliberately, and read [docs/config.md](config.md) before you do.

## stdio, for a client that runs its own

The client starts the container itself and hands it a directory:

```json
{
  "mcpServers": {
    "forja": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "-v", ".:/work", "forja-api", "forja-mcp"]
    }
  }
}
```

Same speech: `compress("/work/photo.png")` means `./photo.png`. Without a
volume there is nothing for a path to reach.

## Pace

`FORJA_JOBS` (default 2) bounds how many compressions run at once across
tool calls, the same bound the HTTP door keeps. An agent fanning out calls
waits its turn instead of multiplying gigabyte working sets; each call
returns when its own forge is done, minutes included.
