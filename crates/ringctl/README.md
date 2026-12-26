# ringctl

The way into a running program, beside ringtrace's way out. The program publishes its keys and verbs, maps a 0600 file, and looks at one
word at each frame border; `ringctl` (any number of senders) writes commands there and gets one JSON line each: `taken` with the frame it
acts from, `refused` with why, or `no answer` with why. Each answer is also a ringtrace event (id 0x10) with the same sequence number.
No network, no socket, no path or code in a command. Layout: `include/ringctl.h`.

```rust
let ring = ringctl::Server::create(path, vec![ringctl::Key::new("fog", ringctl::Kind::Int(0, 3), "fog level")])?;
// each frame border:
for (seq, request) in ring.frame(frame) { ring.answer(seq, frame, apply(request)); }
```

```sh
ringctl -r RUNDIR list
ringctl -r RUNDIR set fog=1          # all keys of one command change at one border
ringctl -r RUNDIR walk steps.txt     # commands and `wait frames N` / `wait seconds S`, one table
```

In a `runkit-experiment` adapter:

```json
"control": {"argv": ["ringctl", "-r", "{app_run_dir}", "set", "{assign...}"], "ok_regex": "\"status\":\"taken\"", "frame_regex": "\"acts_from\":(\\d+)"}
```

`walk` ends with `walk sent=N answered=N of=N`; the three differ, and the exit is not 0, when an order was refused or not answered. A whole
list given to every run of an arm, once the program is ready:

```json
"orders": {"argv": ["ringctl", "-r", "{app_run_dir}", "-t", "10", "walk", "{file}"], "file": "steps.txt", "arms": ["walk"]}
```

The run lasts until the last order; the first one without an answer ends it at once, VOID. The table is `orders.tsv` in the run's folder.

Tests: `cargo test -p ringctl --release -- --nocapture` (taken and refused, four senders, full ring, long and junk commands, hostile
cells, a half write, a dead program's file, rights, a link; the cost of an empty ring).
