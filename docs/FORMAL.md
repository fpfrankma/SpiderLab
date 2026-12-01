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
  `lean/<Lib>/<Q>/` (`<Lib>` is the project's Lean library), with the informal claim quoted beside its theorem.
- Each theorem is registered in `lean/formal-claims.json`:

  ```json
  [{"claim": "Q-012:C2", "part": "the n = 7 instance", "scope": "part",
    "theorem": "Lab.Q012.instance7", "module": "Lab.Q012.Instance7"}]
  ```

- `scope` is `full` when the theorem is the whole claim, and `part` when it is a stated part of it. An entry that
  doesn't say is read as a part.
- Its verdict is the kernel check of its worktree, run when its turn ends:
  - `confirmed`: every registered theorem passed, and at least one of them is registered for the question it was
    queued on;
  - `problems found`: one or more failed;
  - `inconclusive`: nothing was registered, or nothing for its own question (the worktree also carries other
    questions' theorems; passing those confirms nothing about this one), or the build ran out of memory or time.
- Its kind is recorded when its session is created, so renaming the session doesn't skip the kernel check.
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
  - an option that weakens checking, by any spelling (`debug.*`, `«debug».skipKernelTC`, `trust`), the name
    `skipKernelTC` or `addDeclWithoutChecking` anywhere, and `decide +native`.

  The scan follows every import form (`public`, `private` and `meta import`, `import all`), and a char literal such
  as `'"'` or a raw string can't hide code from it.
- **A clean lakefile.** `lakefile.lean` / `lakefile.toml` set no option that weakens checking (`leanOptions`,
  `moreLeanArgs`, `-D` flags).
- **The shared Mathlib.** `lean/.lake/packages` must be the shared store for the pins (the junction made with the
  worktree), not a copy of the session's own.
- **A clean build.** The project's own build output is cleared, then `lake build +<module>` must succeed.
- **Only standard axioms.** `#print axioms <theorem>` must list only `propext`, `Classical.choice` and `Quot.sound`,
  and the axiom check must finish: one that errors, or stops for want of memory or time, doesn't pass.
- **A commit, not a working tree.** Spider Lab first commits the worktree's `lean/` files (build output aside) in a
  commit of its own, so what the check vouches for is in a commit, and pushed with the session's work. A check that passes
  while `lean/` still has changes no commit holds (the commit couldn't be made) is `inconclusive`, never `confirmed`.
- **The commit it checked.** The result records the worktree's commit, and marks it dirty when a tracked file changed or
  a file under `lean/` isn't tracked (a proof never `git add`ed builds, but isn't in the commit): the verdict then covers
  the working tree, not the commit, and says so.

The result goes to the steward with the agent's report, and is shown in the session as "Kernel check: passed/FAILED"
with each theorem's axioms.

Large finite facts (a big graph's planarity witness, independence bounds, certificates) must be proved by
`decide` or by reflection: a checker function proved correct, then run by the kernel. That is slower to write than
`native_decide`, but it leaves nothing to trust beyond the kernel.

## Registry rules

`labs.audit` flags any claim whose standing is `formalized` without a passing kernel check and a confirmed statement
audit recorded for its question.

Each claim on the Lab page shows three separate marks:

- **proof checked**: a blind derivation or adversarial audit completed;
- **re-run**: an evidence reproduction completed;
- **Lean**: "✓ Lean" (or "Lean, parts" for a `part`) once a formalization **and** a statement audit naming the claim
  are recorded as confirmed; "Lean, kernel only" when only the formalization is; "Lean, listed" while a theorem is
  registered but no passing check is recorded. A line recording problems found, inconclusive or failed never counts.
  (Until 2026-11-29 any completed formalization line did, so a failed kernel check read as "✓ Lean" and passed the
  publication gate.) The publication gate for a lab that formalizes before publishing needs "✓ Lean", or the record's
  `formal_exception`.

They never stand in for each other.

**The Lean proof ships with the result** (the director's rule, 2026-11-30), in a lab that formalizes before
publishing. Publish does the whole release; the director's part is creating the result's repository, public.

- The record's `release: owner/repo@tag` names the result's own repository and this version's tag. `release_tree`
  names the staged folder, laid out exactly as the repository should be. `release_base` names the commit of the
  repository's main it was staged on; leave it out for an empty repository.
- The gate asks GitHub without credentials, so only what anyone can see counts. The repository must be public, and its
  main must still be at `release_base`. The staged folder must pass the same checks as a publication's files and carry
  a Lean project: a folder with `lean-toolchain`, a lakefile and Lean sources.
- Publish asks GitHub again at the click. It pushes the folder as one commit on main, holding exactly the blobs the
  gate scanned (built with git plumbing, so no line-ending filter touches a byte). The commit and tag are authored by
  `publish.author`, a GitHub noreply identity. Then it tags the commit, and writes the index entry in the lab's
  publication repository, which links the release.
- Once the tag is public, Publish only links it, and that tag must carry the Lean project.
- Publish refuses a publication repository that isn't public, and a release into a lab's research repository or the
  index.
- A GitHub release (and with it a Zenodo DOI) is still the director's click on the tag's page.

The record's `formal_exception` is the explicit way to leave Lean out, and the director reads it in the dialog. A lab
without the switch can still name a release, and Publish pushes and tags it the same way, with no Lean requirement.

## Known limits

- **Planarity isn't in Mathlib.** A formalization has to define it combinatorially, e.g. a rotation system with
  Euler's formula. The statement audit has to judge that definition, and the module's docstring must say that its
  equivalence to topological planarity is not proved there.
- **The kernel check trusts Lake and the Lean binaries at the pinned version.** It doesn't re-check the environment
  with `lean4checker`, so a metaprogram that adds a declaration without the kernel by a route the source scan doesn't
  spell out (an option name built at run time, say) isn't caught: the scan is a guard, and `#print axioms` trusts the
  environment. Replaying the environment with `lean4checker` would make it mechanical; it is the next step.
- **Logs.** Each check's full build and axiom output is kept, gzip-compressed, in `~/.mission-control/kernel-logs`
  for 14 days (config `kernel_logs.keep_days`); each session's newest log is always kept. The summary, axioms and commit
  stay in the session's record regardless.
- **CPU contention.** A clean build on this PC takes minutes, and longer while the farm and math jobs hold the CPU.
  The check runs once per formalization step, off the event loop.
