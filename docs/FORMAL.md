# Formal verification: Lean 4 + Mathlib in the labs

A claim is **formalized** when two independent things are true, and Spider Lab records both:

1. **Lean's kernel accepts the proof.** Spider Lab's own kernel check (`mc/formal.py`) decides this, not the agent
   who wrote the proof.
2. **The Lean statement says what the claim says.** A statement audit decides this, by a different model family from
   the formalizer.

Each on its own proves little. A kernel-checked theorem can state the wrong thing (a weakened claim, a vacuous
hypothesis, a definition that makes it trivial), and a faithful statement means nothing without a proof the kernel
accepts.

## The toolchain

The lab repository's `lean/` Lake project pins **Lean** (`lean-toolchain`, v4.37.0-rc1 for the math lab) and **Mathlib
with its dependencies** (`lake-manifest.json`, Mathlib 31ce06ea).

Mathlib's prebuilt packages are stored once at `~/.mission-control/lean/<pins>/packages`. The key is computed from every
package's pinned commit, so a new pin gets a new store. Every session worktree with a `lean/` project gets
`lean/.lake/packages` linked to that store (a directory junction on Windows, made when the worktree is created). So:

- no session downloads Mathlib, builds it, or carries its own 7 GB copy;
- every session builds against byte-identical dependencies.

To move to a new Mathlib: update the pins on the research branch by hand, populate the new store with
`lake exe cache get` in one checkout, then copy that checkout's `.lake/packages` to the new key. A formalization never
changes the pins; the kernel check fails any that does.

## The check kinds

Both go through the work queue like any other check (`queue_check` / `mc tool ... check <question> <kind>`) and appear
on a question's page.

**`formalization`**
- The agent works in its worktree's `lean/` project. Each result goes in its own module under
  `lean/PrivateMath/<Q>/`, with the informal claim quoted beside its theorem.
- Each theorem is registered in `lean/formal-claims.json`:

  ```json
  [{"claim": "Q-048:C5", "part": "the 218-vertex instance: chi_f = 285/88", "scope": "part",
    "theorem": "PrivateMath.Q048.B3.chiF_eq", "module": "PrivateMath.Q048.Example218"}]
  ```

- `scope` is `full` when the theorem is the whole claim, and `part` when it is a stated part of it.
- Its verdict is the kernel check of its worktree, run when its turn ends:
  - `confirmed`: every registered theorem passed;
  - `problems found`: one or more failed;
  - `inconclusive`: nothing was registered.
- The defaults run it on Codex.

**`statement`**
- A statement audit reads `formal-claims.json`, each theorem's statement and every definition it depends on, and
  compares them with the claims. It checks:
  - encodings;
  - definitions;
  - quantifiers and their order;
  - hypotheses that are missing, extra or vacuous;
  - boundary cases;
  - anything weaker than the claim.
- A `part` is acceptable only when its entry names exactly which part.
- It always runs on the other model family from the question's latest formalization. Spider Lab switches it
  there even when it is queued on the same family.

## What the kernel check enforces

For each registered theorem:

- **Unchanged pins.** `lean-toolchain` and `lake-manifest.json` match the pinned ones on the repository's base branch
  (line endings aside).
- **Clean sources.** Its module and every project file it imports, comments and strings stripped, contain none of the
  following:
  - `sorry` or `admit`;
  - an `axiom`, `opaque` or `unsafe` declaration;
  - `native_decide` (it trusts compiled code and adds `Lean.ofReduceBool`);
  - `implemented_by` or `extern`;
  - an option that weakens checking.
- **A clean build.** The project's own build output is cleared, then `lake build +<module>` must succeed.
- **Only standard axioms.** `#print axioms <theorem>` must list only `propext`, `Classical.choice` and `Quot.sound`.

The result goes to the steward with the agent's report, and is shown in the session as "Kernel check: passed/FAILED"
with each theorem's axioms.

Large finite facts (a 218-vertex graph's planarity witness, independence bounds, certificates) must be proved by
`decide` or by reflection: a checker function proved correct, then run by the kernel. That is slower to write than
`native_decide`, but it leaves nothing to trust beyond the kernel.

## Registry rules

`labs.audit` flags any claim whose standing is `formalized` without a passing kernel check and a confirmed statement
audit recorded for its question.

Each claim on the Lab page shows three separate marks:

- **proof checked**: a blind derivation or adversarial audit completed;
- **re-run**: an evidence reproduction completed;
- **Lean**: shows "Lean ✓" or "Lean, part" once a completed formalization check names the claim, and "Lean, listed"
  while a theorem is registered but no check has been recorded yet.

They never stand in for each other.

## Known limits

- **Planarity isn't in Mathlib.** A formalization has to define it combinatorially, e.g. a rotation system with
  Euler's formula. The statement audit has to judge that definition, and the module's docstring must say that its
  equivalence to topological planarity is not proved there.
- **The kernel check trusts Lake and the Lean binaries at the pinned version.** It doesn't re-check the environment
  with `lean4checker`. Adding that is a possible next step.
- **CPU contention.** A clean build on this PC takes minutes, and longer while the farm and math jobs hold the CPU.
  The check runs once per formalization step, off the event loop.
