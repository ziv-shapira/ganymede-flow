# rattle-prover

An AI writes the proof that a small function is right, and cannot change what has to be proved.

[Rattle](https://github.com/anthropics/rattle) is a Rust-like language from Anthropic whose functions carry contracts,
and whose build fails unless every contract is proved. You can trust such a function without reading its proof, but
only if you agree with its contract. So the work splits in two, and this flow keeps the halves apart:

| | Who | What they may touch |
|---|---|---|
| **What must be true**: `crate/src`, `crate/specs`, `crate/BUILD.bazel` | a person approves it | the flow can only read it |
| **Why it is true**: `crate/proofs` | the model writes it, Rattle checks it | the only folder the flow can write |

> **Not yet run against Rattle.** The flow, its limits and its tests are checked, with scripted answers. The crate in
> `crate/` is written from Rattle's guide, but nobody has built it yet, so expect to fix something the first time.
> Rattle itself is a research preview: its authors list known holes and advise against production use.

## Try it without Rattle

```sh
gmd test                              # scripted answers: no API key, no Rattle
gmd estimate src/prove.gmd prove      # the most a run can cost
```

Then try to let the model cheat. In `src/prove.gmd`, make the flow write its answer to `crate/specs/Lib.antt` instead of
`crate/proofs/Lib.antt`. The tests still pass, because they mock the write, but a real run stops there: `path
'crate/specs/Lib.antt' is outside the scope ['crate/proofs/**']`.

## Run it for real

You need x86-64 Linux with a Rattle compiler, [built from source](https://github.com/anthropics/rattle/blob/main/rattle/README.md#building-from-source)
(its README says four to six hours on 12 cores, and 32 GiB of memory), and Bazelisk on the `PATH` as `bazel`. Put the
Rattle checkout beside this repository, or change `path` in `crate/MODULE.bazel`. First see that the crate builds up to its
missing proof, which should report one open goal:

```sh
cd crate && bazel build //:refund
```

Then, back in this folder and with `ANTHROPIC_API_KEY` set:

```sh
gmd run src/prove.gmd prove
```

It shows you the code, the specification and the build file, and waits for your yes. Then it builds, gives the model the
open goals, and tries again, at most five times.

**Use a container or a virtual machine.** ganymede-flow limits which files the tools touch and which program they
start, but not what `bazel` does once it runs.

## What it shows

- **Authority split by folder**: `fs.write("crate/proofs/**")` beside `fs.read("crate/**")`.
- **A person approves the files themselves**, not a model's summary of them.
- **A check no model can talk its way past**: the loop ends when the build passes, not when the model says it is done.
- **The approval still holds at the end**: if the contract changed after the yes, the result is `claim_changed`.
- **Setup problems are not proof problems**: if Bazel fails for another reason, the run stops instead of paying for
  another attempt.

## Files

| File | What it is |
|---|---|
| `src/prove.gmd` | the tools, the agent, the flow and its tests |
| `tools/crate.py` | reading and writing the crate, and starting the build |
| `crate/` | the Rattle crate: one function, its specification, and a proof that starts as `?` |

The layout of `crate/` and the proof syntax in the prompt follow Rattle's own guide and tests (Apache 2.0).
