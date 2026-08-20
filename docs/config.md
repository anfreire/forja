# Governing the forge

forja has no quality knobs — the search decides everything about the bytes,
and no setting here changes any result by a single byte. What an operator
governs is how much of the machine the forge may hold at once — and, for
the one door that works on files, which files. Four environment variables,
read by `docker compose`; put them in the command, the environment, or an
`.env` file beside `compose.yaml`.

| variable     | default     | what it governs                                  |
| ------------ | ----------- | ------------------------------------------------ |
| `FORJA_JOBS` | `2`         | searches at once, per served container           |
| `FORJA_CPUS` | uncapped    | CPU cap per served container (e.g. `4`, `1.5`)   |
| `FORJA_BIND` | `127.0.0.1` | the address published ports bind to              |
| `FORJA_WORK` | `.`         | the directory the MCP door serves as `/work`     |

## RAM governs itself, by pixels

A search runs its codec ladders in parallel, but the working set belongs
almost entirely to the metric — measured at **~180 bytes per pixel** while
one measurement runs, with every encoder far behind. The metric admits
measurements against that number directly: each one is charged its actual
pixels against a budget of **half the memory the process can see** (the
cgroup limit inside a fenced container, the machine's total otherwise),
first come, first admitted. Small images run beside each other; a
12-megapixel photo is charged ~2.2 GB; one over the whole budget runs
alone. There is nothing to set: `FORJA_JOBS` paces how many *images* are
in the fire at once, and the RAM peak holds at any setting.

There is deliberately no RAM-cap knob. A cgroup memory cap does not ration
the search — it kills a probe mid-encode, and the search reads a killed
probe as a candidate that lost: results quietly degrade toward "unchanged".
Never below the quality floor — nothing ships without its own measured
score — but quietly weaker, which is the one failure mode this tool does
not accept from its own configuration. Starve parallelism, not memory. If
the host must be fenced anyway, docker's `mem_limit` exists; use it knowing
the above.

## CPU, honestly

`FORJA_CPUS` only slows the forge — with one caveat: every encoder probe
has a 900-second line, and a starved quota can push a probe that would
have won past it. The search defends itself — a ladder whose probe times
out in company is rerun alone, nothing else of that search beside it, so
its own parallelism never costs a candidate — but what else loads the
machine is yours to govern, and a hard-starved quota is quiet for
nobody. A search now spreads across cores, so give it several; the cap
governs the runtime only, and the first `docker compose up` still compiles
the encoder toolchain at full speed.

## The rest

- **Network.** Ports bind to loopback. `FORJA_BIND=0.0.0.0` offers the LAN
  an unauthenticated door that reads and writes what it is shown — choose
  that deliberately.
- **Files.** Only the MCP door touches the filesystem: `FORJA_WORK` is
  everything a `compress(path)` can reach, and everything a widened
  `FORJA_BIND` offers the network. The API and the page carry bytes and
  mount nothing.
- **Scratch.** A search writes gigabyte-scale intermediates to the
  container's `/tmp`. That is disk by default; leave it disk — a tmpfs
  there turns scratch into RAM.
- **Time.** A real photo takes minutes; the corpus's slowest measured
  search took 3285 s. The web proxy waits two hours before calling
  something wrong. The API and CLI wait forever.
- **GPU.** No encoder in the image touches one. There is no GPU knob
  because there is no GPU path.
