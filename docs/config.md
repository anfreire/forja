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

## RAM is governed by jobs, not by a cap

One search is sequential — its encoders are pinned single-threaded to what
the corpus was measured with — so across images is the only parallelism
there is, and each image in flight holds working memory at the metric's
measured **~180 bytes per pixel**: a 12-megapixel photo peaks around
2.2 GB, and the API's 64-megapixel line bounds one slot at ~11.5 GB.
Budget `FORJA_JOBS × your biggest images` against your RAM; the default of
2 suits a machine with headroom.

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
has a 900-second line, and a starved quota can push a probe that would have
won past it, silently. Keep at least a core per job. The cap governs the
runtime only; the first `docker compose up` still compiles the encoder
toolchain at full speed.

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
