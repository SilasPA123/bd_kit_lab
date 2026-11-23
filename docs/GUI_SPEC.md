# Plain Console: design for a GUI that needs no Claude

Written 2026-11-18. This is the design, not a record of built software. Nothing in it exists yet except
where it says "built". It continues `docs/UI_PLAN.md` in the development repo (pipeline_plain), whose
phase 1 is built and shipped in this kit as `ui/server.py` plus `ui/static/index.html`.

## Who this is for

A lab member with a Duke NetID and DCC access, a laptop, and no Claude. They must be able to set the machine
up, pick a tool, set its parameters, submit a job, follow it, and get the outputs back, without reading code
and without a terminal except for one authentication step.

The audience for the Claude route does not change. Both front ends sit on the same Python package, so a
behaviour fixed in one is fixed in the other.

## Decisions taken

1. **Local app, one per user.** A FastAPI server bound to 127.0.0.1 and a page in the browser, continuing
   `ui/server.py`. Each person uses their own NetID, their own SSH key, their own directories. No server holds
   anyone's credentials, because there is no server.
2. **All 28 wired tools, forms generated from a schema.** Not a curated subset. This makes the schema layer
   (below) the first and largest piece of work.
3. **The GUI does the first-run setup itself**, including the SSH key, so the kit stands alone without Claude.
4. **Zero build step.** Plain HTML, CSS and vanilla JS served by FastAPI, as today. No npm, no bundler, no
   framework. A lab kit that needs a toolchain to start is a lab kit nobody starts. Third-party JS is limited
   to one file, the structure viewer (3Dmol), vendored into `ui/static/vendor/`.
5. **The cluster stays the source of truth.** Run state comes from `sacct` and from files in the run directory.
   Any local index is a cache that can be thrown away and rebuilt.
6. **Nothing is submitted that the user has not seen.** The write path is plan, then review, then submit with a
   token, described under "The write path".

## Authentication: the one interactive step

The toolbox calls `ssh` with `BatchMode=yes`, so everything after setup needs key authentication that works
with no prompt at all. Getting the key onto the cluster the first time needs a Duke password and a Duo
approval. The console does not take part in that.

- The console finds or creates `~/.ssh/id_ed25519` (it asks before creating one, and explains the passphrase
  trade-off in two lines).
- For the install step it **spawns a real terminal of the operating system** and hands it the command, then
  returns to waiting. On Windows: `cmd.exe /k <command>` through `subprocess.Popen` with `CREATE_NEW_CONSOLE`,
  preferring Windows Terminal when `wt.exe` exists. On macOS: `open -a Terminal` with a one-line script. On
  Linux: the first of `x-terminal-emulator`, `gnome-terminal`, `konsole`.
- That child process gets its own console. The console passes **no** `stdin`, `stdout` or `stderr` pipe, so
  there is no channel on which a password could reach this process even by accident. It captures nothing,
  echoes nothing to the page, and writes nothing about it to disk.
- The command itself is shown on the page and can be copied, so a user who prefers their own terminal is not
  forced through the button.
- Success is established by the console alone, afterwards, with
  `ssh -o BatchMode=yes -o ConnectTimeout=15 <netid>@<host> "echo ok"`. The only thing recorded is that this
  test passed, with a timestamp, in `cluster_profile.json`.
- A key with a passphrase works only while an `ssh-agent` holds it. The console detects that case and opens a
  terminal for `ssh-add` the same way, with the same rules.
- `known_hosts`: on the first connection the console shows the host key fingerprint and asks, instead of
  silently accepting it. It never uses `StrictHostKeyChecking=no`.

**Written into the UI, not only into this document:** the console never asks for, stores, forwards or reads a
password, a Duo code or a key passphrase. The setup screen says so where the button is, because that is where
the user needs to believe it.

## The schema layer (the piece that does not exist yet)

`plain/registry.py` documents parameters as prose: `num_designs="int, default 10"`. That is right for a
developer reading the catalogue and useless for generating a form. A form built on it would be 153 text boxes.

Add `plain/schema.py`: for every wired tool, one entry per parameter with

| field | meaning |
|---|---|
| `type` | `str`, `int`, `float`, `bool`, `choice`, `file`, `dir`, `range` (for `50-120`), `kv` (for `extra`) |
| `required` | drives the red asterisk and the submit gate |
| `default` | the same default the adapter already applies, written once and read by both |
| `choices` | for `mode`, `recycle`, `output_format`, `msa_mode` and friends |
| `min`, `max`, `step` | numeric bounds that are real, not decoration |
| `tier` | `basic` or `advanced`, which decides whether the field is behind the fold |
| `help` | one sentence, the current registry prose, cleaned up |
| `upload` | true when the parameter is in the adapter's `FILE_PARAMS` |
| `pattern` | for strings with a real grammar (contigs, hotspots, `key=value`) |

Three rules keep this honest:

1. **One test asserts that schema and registry agree**, in both directions, for every wired tool. A new tool
   without a schema entry fails the test rather than appearing in the GUI as a blank form.
2. **The schema does not re-implement the defaults.** Where the adapter already has one, the schema points at
   it. Two copies of a default drift, and the GUI would then show a number the job does not use.
3. **The existing render snapshots are the safety net.** `tests/unit/test_render_snapshots.py` in the
   development repo pins the rendered `sbatch` for all adapters. The schema work must leave every snapshot
   byte-identical. If a snapshot changes, the refactor changed behaviour.

### What the catalogue was missing (found and fixed, 2026-11-18)

The registry documented 153 parameters. The adapters read 195. A form generated from the registry alone would
have been missing 45 parameters across 13 tools, five of them uploadable files:

| tool | was undocumented |
|---|---|
| `rfd4_search` | 20, because it shares rfd4's helpers and the catalogue described only its own six |
| `rfd4` | `spec`, `name`, `task`, `seed`, `no_seq`, `min_seg`, `t_latent`, `hotspot_atoms`, `save_chain_of_interest` |
| `esmfold2` | `designed_chains`, `revision`, `esmc_path`, `allow_download` |
| `bindcraft` | `script`, `filters` |
| `mpnn` | `tied_positions_jsonl`, `bias_by_res_jsonl` |
| `mmseqs2`, `cdhit`, `seqkit` | `infile` |
| `rfd3` | `pdb` |
| `boltz` | `accelerator` |
| `colabdesign` | `source_tree` |
| `mosaic` | `data` |
| `bindcraft2` | `args` |

`esmfold2`'s `revision` and `esmc_path` were added to the schema before the pins moved: the shared
`esmfold2_module` lock file now owns them and `fold_esmfold2.py` ignores both, so the catalogue marks
them IGNORED rather than hiding them, because a profile in the wild still carries values for them.
The field that does still change behaviour is `allow_download`, which lifts the offline guard.

Four parameters are reachable in the shared rfd4 helpers only through a branch another tool takes
(`preset` for `rfd4`; `fraction`, `t_backbone`, `t_latent`, `tsr_k` for `rfd4_search`). They are deliberately
absent from the schema, listed in `UNREACHABLE` in the test with the reason, so no form offers a dead field.

## The write path

Three calls, so that a submit is always the user's second deliberate act.

1. `POST /api/runs/plan`. No side effects at all: no upload, no `mkdir`, no `sbatch`. It returns the run id,
   the run directory, the list of files it would upload with their sizes, the Slurm block, a walltime and
   GPU-hour estimate, the current `dhvi-gpu` queue, the result of each precondition check, and a
   `plan_token` that is a hash of the exact script.
2. The review screen shows all of that, with the script itself. Changing any field voids the token.
3. `POST /api/runs` with `plan_token` and `confirm: true`. The server re-renders the script, compares the hash,
   and refuses if it differs. The same token twice returns the first job id rather than submitting again.

Preconditions checked in `plan`, each as a visible pass or fail with a reason:

- the output directory is empty (a populated one makes several tools exit 0 having done nothing)
- the tool is `ok` for this user in the most recent `health`, and refused with the reason if it is `blocked`
- every file parameter exists locally, or is an absolute remote path that exists
- free space in the working directory
- concurrent GPU jobs of this user, with an extra confirmation above one, and again above about 12 GPU-hours
- the GPU type requested has idle capacity, with the alternative shown when it does not

Guardrails that are not checks: the only write routes are submit, fetch and cancel; cancel accepts only this
user's own job ids; every submit appends the run id, the script hash and the timestamp to a local `audit.log`;
the loopback bind, per-session token and Origin check that `ui/server.py` already enforces stay as they are.

## Screens

Mockup: https://claude.ai/artifact/UBJ4XnR78akx4n6fgsJUZZ (clickable, six screens, invented data).

1. **Setup**, first run only. Five steps: this computer, SSH key, put the key on the cluster (the terminal
   step), NetID and directories, create the directories and run `health`. Ends by writing
   `cluster_profile.json` and `docs/ACCESS_REPORT.md`.
2. **Runs**. The `dhvi-gpu` state at the top, because it decides whether submitting now is reasonable. Then the
   run table from `sacct`, with state chips, and a `no artifact` chip for a COMPLETED run whose `out/` is empty.
3. **New run**. Tool picker grouped by category, each tool carrying its access status, blocked tools visible
   but not selectable. Then the generated form: basic fields, an advanced fold, a Slurm fold.
4. **Review and submit**. The plan, the checks, the exact script, and a typed confirmation.
5. **Run detail**. Tabs for outputs (size-checked selective download), results (the parsed metrics table,
   keeping Histidine count as a column), log (live tail, opening at the first error line for a failed run),
   script, inputs. A 3Dmol viewer for a downloaded structure.
6. **Tools and access**. The `health` table, what was tested, and for each blocked tool what to ask its owner
   for. The console never changes anyone's permissions.

## Picking hotspots off the structure (built 2026-11-18, step 2b)

Typing `[A1156,A1192]` from memory is how a campaign ends up aimed at the wrong patch, and the numbering that
matters is the input file's own, not a renumbered copy. So the New run screen draws the target and lets the
person click it.

- `GET /api/structure?path=...` reads the file where it already is: a local path with `open()`, a cluster path
  with `cat` through the same read-only transport the rest of the API uses. Nothing is uploaded to be looked at,
  and `plain/structure.py` parses PDB by column (never by splitting on whitespace) and the first model only.
  Refused: any suffix that is not a structure, anything over 5 MB, anything missing on both sides. Each is a
  message on the page, not a stack trace.
- The page draws it with 3Dmol.js and colours by chain. Clicking a residue toggles it; typing in the field
  re-reads it; the chips below the viewer remove one. The two directions stay in step because both write the
  same `S.hot` list.
- Which field a click writes to, and how it is spelled, come from `role` and `syntax` in `plain/schema.py`.
  rfd1 wants `[A30,A33]` and rfd4 wants `A56,A115`; a tool whose hotspots live inside a JSON config (bindcraft)
  or a spec (rfd3) gets the viewer for looking, with no field to write.
- 3Dmol.js 2.4.2 is vendored at `ui/static/vendor/3Dmol-min.js` (513 KB, served by the one file route in
  `ui/server.py`, which takes a plain `.js` or `.css` name and nothing else). The page loads that copy first and
  falls back to cdnjs only if it is missing, so a machine with no internet works and deleting the file is a
  supported way back to the CDN. The form and the script preview never depend on it.

Ranges work the same way, with a radio that says what a click adds. Two clicks open and close a range, drawn in
orange, and then the buttons that appear are the ones that tool can take:

| Role | Field it writes | What it writes | Tools |
|---|---|---|---|
| `contigs` (`rfd_binder`) | `contigs` | `[A11-95/0 60-80]`, with the binder length typed beside the button | rfd1 |
| `segments` (`comma`) | `target_contig`, `contigs` | `C30-80,C100-140`, appended one range at a time | rfd4, rfd4_search, rfdesign |
| `resrange` + `chain` | `residues`, `chain` | `30-80` and `C`, the pair rfd4 builds its spec from | rfd4, rfd4_search |
| `chains` | `chains` | the chain being shown, as a button in the toolbar | mpnn |

The binder length is deliberately NOT read off the structure: it is the part of a contig that has nothing to do
with the target, so it stays a field. Writing into a field that lives in the advanced fold opens the fold, so
nothing is ever written where the person cannot see it.

Verified in the browser against the TNF trimer (3 chains, 456 residues), with 3Dmol served from the vendored
copy and no CDN request: a real click on the canvas produced `[B142]` in the rfd1 hotspots field and
`ppi.hotspot_res=[B142]` in the rendered script; a two-click range produced `[A11-95/0 60-80]`, then
`[A11-95/0 90]` after changing the length; typing `[B20-60/0 55-70]` by hand moved the orange range to B20-60;
rfd4 took `30-80` plus chain `C`, and two ranges accumulated as `C30-80,C100-140` in the advanced field.

## The preflight (built 2026-11-18, step 3)

`plain/plan.py` renders the exact script and then answers the questions that need the cluster. It creates nothing,
uploads nothing and submits nothing, and everything it asks goes in ONE `bash -s` round trip (`stat`, `ls`, `df`,
`squeue`, `sinfo`) through the same `ReadOnlyTransport` the rest of the API uses. `sinfo ` was added to that
transport's allow-list; `scontrol` stays refused, because it can write.

Both front ends call the same function, so a problem reads the same in either: `launch.py plan <tool> -p ...`
(`--json`, `--quick` to skip the access and history lookups) and `POST /api/runs/plan` for the page.

| Check | Verdict it can give | Why it is here |
|---|---|---|
| Tool access | pass / fail / unknown | from the cached `health`; a blocked tool names what to ask its owner for |
| Input *param* | pass / fail | a local file is listed as an upload with its real size; an absolute cluster path is checked where it is; a relative path is refused rather than resolved against somebody's cwd |
| Output directory | pass / fail | the run dir must be new; a reused id means a label is needed |
| Directory *param* | pass / warn | a populated output directory is how BindCraft and friends exit 0 having done nothing. Warn, never fail: reusing one on purpose is legitimate |
| Free space | pass / warn / fail | `df` on the runs directory, labelled as the filesystem, because `df` cannot see a group quota |
| Your GPU jobs | pass / warn | above one, the partition is shared and this asks for confirmation |
| GPU availability | pass / warn / fail | idle GPUs of the requested type, with the types that are free named when it is not |
| Reserved GPU time | pass / warn | `--time` x GPUs, with a warning above 12 GPU-hours |

Three rules the checks follow: a check that could not be made is `unknown`, never `pass`; every number comes from the
cluster or is absent (the comparison beside the reservation is the median Elapsed of this user's own finished runs of
that tool, and with no history it says so); and Slurm is asked with `%` codes and a delimiter, never fixed-width `-O`
fields, because a narrow `sinfo -O NodeHost:18` runs the node name into the next column and an invalid `squeue -O`
field name is dropped with exit code 0. Both were seen on this cluster while building this.

The page shows the verdict, the rows, the walltime and history, the Slurm block, idle GPUs per type, the first 16
characters of the `plan_token`, and the script. Editing any field voids the plan and says so, because a plan describes
one exact script. There is no submit button yet and no route that could serve one.

The Slurm fold's placeholders now come from the profile (`slurm_defaults` in `/api/schema`) and switch to the
`cpu_slurm` block when `cpu` is ticked. They were hardcoded examples before, and `time` showed 04:00:00 in a field
flagged `profile` while the job would get 12:00:00.

Verified: 139 unit tests with no cluster; the demo page driven in the browser (plan rendered, two warnings, the GPU
hint naming the idle types, editing a field discarding the plan); and two real read-only plans against dcc-login, one
CPU (`mpnn`, which found 76 past runs and a median of 0.01 h) and one GPU (`rfd1` with a local input listed as a
284.4 KB upload, 4 of 4 a6000 idle, which matched `sinfo` run by hand).

## Sending a plan (built 2026-11-18, step 4)

`POST /api/runs` takes a `plan_token` and a confirmation, and nothing else that matters. The tool, the parameters and
the run id come from the plan the server stored when it showed it, so what is sent is the version that was reviewed,
not a parameter set the page re-assembled afterwards. The script is then re-rendered from those stored parameters and
compared with the token, which catches an adapter or a profile that changed in between.

Reading and writing are different objects, deliberately. The page reads through `ReadOnlyTransport`, which refuses
`mkdir`, `cat >`, `scp` and `sbatch`, every one of which a submit needs; writing goes through a `Writer`
(`SshWriter`, or `FakeWriter` in tests, so no test can reach ssh). `ui/server.py --read-only` simply does not build
one, and that server answers the submit route with 403 instead of being a different program.

What a submit refuses, each with its own status code: a token this server does not know (409, plans live in memory on
purpose, since a plan describes the cluster as it was a moment ago); a plan whose script no longer renders the same
(409); a plan that had a failing check (409); a plan needing confirmation without one (428); and a token already
submitted, which returns the first job id rather than queueing a second job, because that is what a double click
looks like. Every submit appends two JSON lines to a local, git-ignored `audit.log`, one before and one after, so an
attempt that died between `sbatch` and the reply is still visible.

The page asks for a typed confirmation, the tool's own name, when the plan has anything flagged `confirm`, and a
plain button otherwise. Typing in that field enables the button in place rather than redrawing, because a redraw
would take the focus out of the field on every keystroke.

Verified: 166 unit tests with no cluster, including the refusals above and a server-level plan-then-submit; the whole
flow driven in the browser against `FakeWriter` (the typed gate rejecting `rfd`, accepting `rfd1`); and then, with the
user's go-ahead, one real job.

**The live run, 2026-11-18.** `ui/server.py` against the real profile, `mpnn` on a 94.8 KB local PDB, two sequences,
submitted from the page. Job 62110609, partition `common`, COMPLETED in 9 s, rc=0, two real ProteinMPNN sequences of
length 152 in `out/seqs/`. The run then appeared in the page's own run list with its log readable, so the round trip
closes where it started.

The claim the design exists for was checked by hash, not by eye: `sha256` of `job.sbatch` as it landed on the cluster
is `37647e2312fedcde...`, byte for byte the `plan_token` the page computed from the script it had displayed. Sending
the same token again returned job 62110609 with `submitted: false` and queued nothing.

**A defect the live run exposed.** The audit log is a record of real submissions, and the test suite was writing into
it: `create_app` had no way to be given another path, so every server-level submit test appended entries for jobs that
never existed, under the real user's name and pointing at real run directories. `create_app(..., audit_log=...)` now
takes one, the tests pass a temporary file, and a test asserts the kit's `audit.log` is unchanged by a full run. The
12 invented lines were removed and the 2 real ones kept. A log that a test can write is not evidence of anything.

## Getting the outputs back (built 2026-11-18, steps 6 and 7)

A run's `out/` is listed with one `find -printf` through the read-only transport: path, size, mtime, and a kind read
off the suffix (structure, sequence, metrics, log, other). Suffix only, on purpose: opening every file to tell what it
is would be one round trip each, and the point of this is one call. The listing is cached for a minute, because a
finished run's outputs do not change and a tab click should not be an ssh.

Downloading refuses two things, and both matter more than they look. **A path that is not in the listing this server
produced** is refused outright: the page sends paths back, and without that check a download button is a way to read
any file the account can read. **A total over 200 MB** is refused without an explicit yes; the page shows the size and
offers it again, and nothing is copied while the question is open. Downloads go through a `Fetcher` (`SshFetcher`, or a
fake in tests), so no test can reach scp, and they land in `outputs/<run_id>/` keeping the layout under `out/`.

The Results tab parses only what has already been downloaded, with no cluster call, so a wrong parser costs a re-read.
It reads ProteinMPNN FASTA headers, AF3 and AlphaFast summary confidences, and small CSVs. Three decisions in it are
deliberate: record 0 of an MPNN FASTA is kept and flagged `input`, because it is the backbone's own sequence and what
`seq_recovery` is measured against; a monomer's `iptm` stays null and is drawn as "-", because 0 would rank a monomer
above a complex; and a file whose format it does not know is counted as skipped rather than guessed at. Histidine
count and percentage are columns of every sequence, not an option, because the pH-selective campaigns in this lab are
built on interface histidines.

Cancel is armed by one click and done by a second, and the second button carries the job id it will act on. The server
asks `squeue -h -j <id> -u <me>` before it scancels anything: asking for a job id alone would happily describe, and
then cancel, someone else's job. Re-run reads the `plain.json` that submit now writes into the run directory before it
calls sbatch, and fills the New run form from it, pointing file parameters at the OLD run's `inputs/` (where those
files certainly still are, unlike this machine). A run without that file says so instead of reconstructing parameters
out of the rendered shell lines, which would be guesswork in a form that looks authoritative.

Verified: 210 unit tests with no cluster, including both refusals, a read-only console that can download but not
cancel, and the suite leaving the kit's `outputs/` untouched; then the four tabs driven in the browser against fake
fixtures.

**Live, 2026-11-18.** Against the real profile: the outputs of run `20261118_214153_mpnn_uitest` listed (one file,
784 B, kind `sequence`), downloaded into `outputs/<run_id>/seqs/`, and parsed by the Results tab into three rows,
the input row flagged, 3 histidines in the native TNF chain A and **0 in both designs** (the kind of thing this tab
exists to make visible at a glance). Re-run on that run correctly refused: it predates `plain.json`.

Then one deliberate CPU job to exercise the rest: `mpnn`, 1000 sequences, partition `common` (never the shared GPU
partition for a test), planned and submitted from the page as job 62113333, armed and cancelled from the drawer while
RUNNING, after which the run list showed CANCELLED and the cancel button was gone. Re-run on that one, submitted by
this code, filled the form from its `plain.json`: tool, all three parameters, label, `cpu` ticked, partition and time.

**A defect the live cancel exposed.** `audit.log` recorded `"run_id": "plain_mpnn"`, which is the job's NAME, not a
run id. The route knows the real run id, so `cancel()` now takes it and the queue row's name goes in `job_name`. The
wrong label was in a durable record, which is where a mislabel is worst: by the time the log is the only evidence,
nobody can tell it was ever wrong.

**A stale promise, found by this step.** The New run tab still carried a note saying submitting "does not exist yet",
two steps after it did, and the header still showed a `read-only` pill on a console that could submit. Both are now
driven by what the server says (`/api/me` carries `read_only`), and `PageTests` in `tests/unit/test_server.py` pins
the page against denying a capability it has. A page that lies in the reassuring direction is worse than one that
says nothing.

## When a tool will not run (built 2026-11-19)

`health` was already precise about WHAT is wrong: it checks every path in the profile as the user who runs it, and
tells a venv whose Python cannot be executed from a directory that does not exist. What it could not do was tell a
lab member what to do about it. `bindcraft2: blocked, NOACCESS /hpc/home/xyz12/.local/...` is a diagnosis for
whoever built the kit and a dead end for everybody else: is the tool broken, not installed, or simply somebody
else's, and who is that somebody?

`plain/advice.py` turns the same facts into one cause, one action and the alternatives, from three sources that
are deliberately kept apart:

- **The failure statuses** give the cause, in words rather than in profile keys: "its virtual environment exists,
  but a directory on the way to it is closed to your account".
- **The cluster gives the owner.** The health script now has a `whose` helper that walks up from a failed path
  until something can still be seen, and prints that directory and its owner. The first directory you cannot
  enter is exactly where the permission stops, so that is the person to ask, and for a missing path the deepest
  directory that does exist is where the trail ends. It only runs for a path that already failed.
- **`registry.ACCESS` gives what the cluster cannot know:** whether an install job exists (`maintenance/*.sbatch`,
  in the lab's toolbox copy, never in this kit), whether this user can fix it alone (`setup-bin` copies mmseqs,
  cd-hit and seqkit into their own space, which is the one case that needs nobody's permission), and whose the
  install is (lab, another group, or an OIT module).

Plus one thing that is none of the three: the **alternatives are the tools that came back `ok` in that same health
run**, filtered to the same category or an overlapping `best_for`, so the suggestion cannot go stale and never
offers a tool that is itself broken.

Two rules it keeps:

- **Never invent an action.** A tool with no ACCESS entry and no discoverable owner gets the generic action for
  its status, which is still true. A made-up install command sends someone to run a job that does not exist.
- **One sentence, everywhere.** The advice is attached to `health`, so the Tools screen, the New run form and the
  preflight all print the same words. Two screens explaining the same failure differently send the person to ask
  which one is right, and `PageTests` now fails if the page starts writing advice of its own.

In the page: the tool card leads with the advice and keeps the raw paths under it for whoever is debugging; the
alternatives are buttons (in the tools list a capture-phase listener catches them, because the expanded panel
stops the click bubbling); and the New run form warns **before** the fields, since filling in eight parameters for
a tool this account cannot reach is work nobody gets back.

Verified 2026-11-19 against the fake transport, with three failures seeded one per shape (a venv behind a private
home, an env that is simply absent, a shared binary with no execute bit): the card, the New run banner and
`POST /api/runs/plan` printed the same sentence, and clicking `colabdesign` in bindcraft2's "usable instead" moved
the form to colabdesign and dropped the banner. 236 tests pass.

Then against the real cluster, read-only. For spa29 every tool is `ok`, so nothing there exercises `whose`; a
throwaway profile pointing one tool at `/root/not_a_venv` and another at a path that does not exist did: the
first came back blocked, walked up to `/root` and named its real owner, and the second came back missing with no
owner to ask. That probe is also what showed the first version advising someone to "ask root for `chmod 711`",
which is how `/opt/apps` and the OIT module tree would have read. A system owner now points at the lab and Duke
OIT instead, since that is the only move anybody has.

**Something this exposed.** `health` keys its verdicts by path, and 13 paths in the real profile belong to two
tools (af3 and alphafast share a model directory, boltz and mosaic a weights directory), so one `OK` can overwrite
another tool's failure for the same path. That is correct only while the check KIND comes from the profile key
rather than from the tool, which is true today in both profiles and is now pinned by a test. A future tool whose
`source_bin` is another tool's `install_path` would otherwise decide the verdict by whichever line printed last.

## Launching it

**Built and validated, 2026-11-19.** The colleague must not have to know what a venv is. One file per
platform, next to `START_HERE.md`: `Plain Console.bat` (Windows), `plain-console.command` (macOS),
`plain-console.sh` (Linux). First run creates `ui/.venv`, installs `ui/requirements.txt`, starts the server
and opens the browser; later runs start it straight away. The window stays open and is the server's log. No
admin rights, no PATH changes, nothing installed outside the folder. Arguments pass through, so
`plain-console.sh --read-only` gives a console that cannot submit.

Three details that are not decoration:

- **The install marker.** `ui/.venv/.ready` is written only after `pip install` succeeds. Testing for the
  venv directory instead would skip the install forever after one interrupted first run, and the console
  would then fail on `import fastapi` with no way back short of deleting the folder.
- **CRLF.** `.gitattributes` gives `*.bat` `eol=crlf`. The repo is otherwise LF, and cmd.exe mis-parses a
  batch file with LF line endings in exactly the places this one uses them (labels and `goto`).
- **No profile, no console.** Both launchers stop with the setup sentence when `cluster_profile.json` is
  absent, which is the state every new machine starts in.

Verified on Windows: with no profile it prints the setup instruction and exits 1; first run built the venv,
wrote the marker and served the page (`200`, and `/api/me` without the token is `401`); second run started
in seconds; the suite then ran under `ui/.venv` with **246 tests and 0 skipped**, against 50 skipped under
the system Python.

## Build order, with the validation ladder

Each step ends with: fake transport tests, then read-only against the cluster, then one tiny CPU job, then one
short GPU job into an empty output directory.

1. **Built, 2026-11-18.** `plain/schema.py`: 195 parameters over the 27 tools with an adapter (140 basic, 55
   advanced, 43 uploaded, 27 required), plus `RUN_FIELDS` for the job itself. `optimize_mpnn` is declared a
   driver and has no form. `tests/unit/test_schema.py`: 14 tests, among them the AST agreement test and the
   default-equivalence test. `registry.params` now documents every parameter. The suite is 49 tests and all 49
   snapshots are byte-identical, so nothing about a rendered job changed.
2. **Built, 2026-11-18.** `GET /api/schema`, `plain/validate.py` and `POST /api/preview`: the form is generated
   from the schema, validated on the server (every problem at once, not the first), and the only output is the
   exact sbatch script, rendered with no cluster call at all. An adapter that refuses a combination becomes a
   message, not a crash, and so does a profile missing a key. 2b added the structure viewer above.
3. **Built, 2026-11-18.** `plain/plan.py`, `POST /api/runs/plan`, `launch.py plan`, and the review panel. See
   "The preflight" below.
4. **Built and validated live, 2026-11-18.** `plain/submit.py`, `POST /api/runs`, the submit panel. See
   "Sending a plan" below.
5. **Built, 2026-11-19, as a terminal wizard rather than a page.** `setup.py`, offered by the launcher when there
   is no profile. A page was the wrong shape for it: the console cannot start before there is a profile, and the one
   step nobody can automate (installing the public key, which needs a Duo approval) has to happen in a terminal
   anyway. So the wizard runs in the window the launcher already opens. Nine steps, read-only until step 6, and
   every cluster write is printed and confirmed first. It shares `setup_profile.write_profile` with the documented
   CLI, and step 7 prints the same `advice` sentences as the Tools screen instead of inventing a second wording.
   Validated live on 2026-11-19 through steps 1 to 7 (ssh, the writable-directory probe, the profile, mkdir,
   health, `docs/ACCESS_REPORT.md`); steps 8 and 9 shell out to `launch.py push` and `launch.py run ... --submit`
   and were exercised only through their decline branch, because they write on the cluster.
   This can still only be fully proven on a machine that has never connected: a second computer or a fresh user
   account, not one already set up.
6. **Built, 2026-11-18.** `plain/outputs.py`, `plain/metrics.py`, `GET /api/runs/{id}/outputs` and `/metrics`,
   `POST /{id}/fetch`, and the Outputs and Results tabs. See "Getting the outputs back" below. The structure
   viewer for a downloaded result is NOT part of it: the viewer draws a target to pick hotspots off, and
   drawing a design next to its target needs a pairing rule the metrics parser does not have.
7. **Built, 2026-11-18, except projects.** Cancel and re-run: `POST /{id}/cancel`, `GET /{id}/rerun`, and the two
   buttons in the run drawer. "Projects" (a folder picker, one folder per piece of work) is deliberately left out:
   it is a different feature from these two and belongs with the setup wizard, which decides where a person's
   files live.

8. **Built, 2026-11-19.** Demo mode (`--demo`, `plain/demo.py`): the console against fixtures, with no cluster
   and no setup. It swaps exactly one object, the transport, so every read path runs its real code; it creates
   no writer, so submitting and cancelling are impossible rather than refused; and it falls back to
   `site_profile.json`, so a folder that has never been set up can still open it. The launchers let `--demo`
   past their "this machine is not set up yet" gate for that reason.

   The design question here was not how to fake a cluster but how to make the fake impossible to mistake for
   one. Four places say it, and they share one string (`demo.NOTE`): the banner, which has no close button;
   `/api/me`; the refusals, which name demo mode and not `--read-only`, because naming the wrong one sends
   somebody looking for a flag they never passed; and the text of each fixture itself, so a log or a downloaded
   file that leaves the page still says what it is. Downloads and staged files go to `outputs/demo/` and
   `uploads/demo/`, never among the real ones.

   What this cost in fidelity is worth recording: the fixtures had to use AF3's real file names
   (`_summary_confidences.json`, not `_confidences.json`) before `metrics.collect` would read them, and the
   "file not on the cluster" answer had to be `structure._NO_FILE` exactly, or a missing file came back as a
   broken one. Both were caught by tests, and both are the same lesson: a fixture that is close is a fixture
   that demos the wrong behaviour.

9. **Built, 2026-11-19.** The Design tab: the brief (`plain/brief.py`), chains (`plain/chain.py`) and presets
   (`plain/presets.py`). Three translations, not three new ways to reach the cluster. Every stage still becomes
   an ordinary plan with its own token, and `POST /api/chain` still refuses anything that was not shown first.

   **The brief.** A binder is described by four facts, and every generator spells them differently: rfd1 takes
   one contig string (`[A310-503/0 60-100]`) plus bracketed hotspots; rfd4 takes the chain, the range and the
   length as separate fields and hotspots without brackets; rfd3 is driven by a JSON spec; bindcraft reads a
   settings file where the hotspots are bare numbers with no chain letter. The reason this is worth a module is
   that a wrong spelling does not fail. It runs, ignores the field, and gives back designs that bind nothing in
   particular, hours later. So each translation returns a note saying what was written where, and the notes are
   shown next to the fields rather than hidden behind a tooltip.

   Two refusals were worth more than the translations. A brief cannot drive mosaic, colabdesign, boltzgen,
   rfdesign, evopro or bindcraft2, and each one says why instead of appearing as an option that silently does
   nothing. And bindcraft refuses a LOCAL target before any job exists: it reads the target from inside its
   settings file, which is uploaded as one opaque blob, so a local path would be written into it unchanged and
   the job would die minutes into a GPU reservation.

   **Chains.** A chain is a list of stages, each its own run directory, sbatch script and job. A stage names
   the stage it follows (the previous one by default), so it is a DAG and not only a line. Two conversions are
   all the kit actually needs, and both run INSIDE the job, in the script that was reviewed: `rfd3_to_pdb.py`
   (diffusion mmCIF to ProteinMPNN PDB; target chain A, binder chain B renumbered from 1, roles decided by SIZE
   and refused outright when the two chains are the same size) and `make_af3_inputs.py` (ProteinMPNN FASTA to
   AF3 JSON, with the target read from the backbone each sequence was designed on, so a sequence cannot be
   paired with the wrong target). The dependency goes to sbatch as `--dependency=afterok:<id>`, never into the
   script, because the job id does not exist when the script is rendered and hashed.

   Three details earned their keep. A chained stage's input does not exist yet, so its check says "does not
   exist yet: stage 1 produces it" rather than "missing": a red check nobody can act on is a red check people
   learn to submit past. ESMFold2's `designed_chains` defaults to A, but in a chain the designed chain is
   whatever ProteinMPNN was given, so the link fills it from the previous stage; left alone it would have
   reported every per-chain metric for the target. And a chain is all or nothing at plan time, because it
   cannot be at submit time: stage 3 can only be queued after stage 2 has a job id, so a refusal partway
   through leaves earlier jobs in the queue, and the error names them with their job ids.

   **Presets.** A preset is a brief plus a chain, and the useful part is the list of what it does NOT do. An
   `opt_v2` preset that quietly skipped the hotspot check, the best-sequence-per-backbone pick, the ipTM gate
   and the monomer consistency check would produce output that looked like opt_v2's and was not comparable
   with it, so those five gaps travel with the preset into the UI. The `bdark` preset is listed and refuses:
   its binders come from a dual-target driver that optimises one sequence through both AF2 multimers at once,
   and generating against one target then folding against a second is a different, worse method that would be
   wearing the name. (Both of those changed in step 11: the presets carry their filters now, and the
   dual-target preset is offered as the VALIDATION half, with the generation still named as missing.) `presets.dropped_params` is a test that every parameter a preset sets still exists; it
   caught `temperature` against the adapter's `temp` on the first run.

10. **Built, 2026-11-20.** A target by its accession (`plain/pdbfetch.py`, `POST /api/target/fetch`).
    The box that holds a structure path keeps working exactly as it did; next to it there is now an
    accession field, and `5DJT` or `P01375` fills the box with the path of a file this console just
    downloaded into the same staging directory a picked file lands in. Nothing downstream changes,
    which is the point: `core.prepare_files` still scp's that path at submit time.

    Three decisions are worth keeping. The AlphaFold file name is **asked for, never built**: the
    model version is part of the name, every tutorial shows `-model_v4.cif`, and the file that
    actually arrived while this was being tested was `v6`. A template would have worked until the
    day it silently did not. The reply carries the **chain list** with the solvent chains marked,
    because a fetched entry is almost always a complex (5DJT came back as LOV2 plus Zdk2, 144 and
    59 residues) and designing against the wrong chain is a run that works perfectly and means
    nothing. And the route is gated on the **staging directory, not the writer**: the only thing it
    writes is a file on this computer, so `--read-only` refuses it for the same reason the file
    picker refuses, and a demo console allows it because trying the interface out is what a demo is.

    It is also the one route in the kit that reaches the internet, so it reaches exactly two named
    public databases and sends them an accession and a generic client name. No NetID, no path, no
    file, nothing about what is being designed. The tests inject the opener and never make a
    request; the live check was done by hand (5DJT, 1TNF, P01375).

11. **Rebuilt, 2026-11-20.** The Design tab is the **Pipeline tab**, and the kit can express a funnel.

    The criticism that caused it was exact: runs were being submitted one tool at a time, and the
    presets admitted as much. `plain_funnel` carried the line "no filter between stages: every
    sequence from stage 2 is folded in stage 3", and the preset named after pipeline_opt_v2 skipped
    the hotspot check and the ipTM gate, which are most of what opt_v2 IS. A pipeline without its
    filters is not a cheaper version of that pipeline; it is a different experiment with the same
    tools, and its output looks comparable while not being.

    **Filters are stages.** Four of them (`filter_backbones`, `filter_seqs`, `filter_structures`,
    `combine_targets`), each an ordinary CPU job running one stdlib script from `scripts/`. Making
    them stages rather than a post-processing step inside another tool bought three things: they
    reuse plan, preview, submit, runs and logs unchanged; a threshold can be changed and re-run for
    the price of one CPU job without generating anything again; and they appear as literal nodes in
    the flowchart, which is the honest picture of where work is dropped. The thresholds are ported
    from pipeline_opt_v2's own scripts, not invented: 6.0 A CA to CA with any hotspot a pass, the
    best `global_score` per backbone (its stage 2.6), at most 40 percent of one residue, ipTM 0.70
    and mean binder pLDDT 70 (its stage 4.6).

    Three invariants are pinned by tests, each of them a way a filter could quietly ruin a campaign:
    a threshold that is switched off keeps everything rather than nothing; an absent number is never
    read as zero, because a monomer has no ipTM and rejecting it for failing a question nobody asked
    is worse than not asking; and `seed-*/` directories are skipped, which in pipeline_bdark is the
    difference between a correct count and re-admitting designs the hotspot stage had deliberately
    moved away. ipSAE, pDockQ and the Ramachandran outlier fraction are NOT computed here, and so no
    gate offers them: a flag for a number nobody computes is a gate that silently passes everything.

    **A pipeline is roles plus filters.** `plain/pipeline.py` holds no pipeline object. It answers
    five questions about the list of steps the page is holding, and every answer is recomputed from
    that list: what can fill each role, what fits in each gap, what else could do a given step, what
    the whole thing means, and what will be run. What is legal is `chain.LINKS` and nothing else, so
    a filter may sit between A and B exactly when there is a link from A to it and from it to B.
    Adding one link makes new positions legal everywhere at once, and no code here has to learn it.

    Two small mechanisms made the shapes this lab actually runs expressible. A **root** step reads a
    directory that already exists instead of an earlier step, which is how a dual-target run starts
    from sequences and how a funnel is restarted half way down. A step with **several parents** is
    the AND-gate. Together they are `bdark_validate`, which was listed as unavailable before and is
    now offered: one sequence set, folded against two targets, ranked by `min()` across them. What
    is still missing is named rather than approximated, and it is the generation: bdark's binders
    come out of BindCraft's dual driver, which optimises one sequence through both AF2 multimers at
    once with an adaptive weakest-link weight.

    **The tab.** Three role slots, each naming what fills it and offering what else could (and
    marking a tool this account cannot run, where it is picked rather than after a plan fails); a
    flowchart with one node per step, each saying what it does in its own numbers, filters marked as
    dropping work, and every edge carrying the parameter it fills and the link's own sentence; the
    filters that may be inserted in each gap, with the refused ones shown struck through and
    carrying the reason; and a final check that renders the exact script for every step.

    Four bugs, all found by using it or by a test asking an obvious question:
    - a stage request coerced `after` to a single int, which would have turned a dual-target
      pipeline into a linear one that folded against the first target twice and said nothing;
    - the check went straight to `/api/chain/plan`, so a filter added by hand gated on no hotspots
      while the same filter from a preset had them. It builds first now, on both paths;
    - the AND-gate was offered in every gap, where it cannot be wired. `insertable` now asks the
      graph, not only the pair of neighbours;
    - a link's DEFAULT values were never marked as "created later", and one of them is a path (the
      confidence gate's `inputs_dir`), so a correct funnel planned as broken.

    Nothing in this has run on a real cluster. The four filter scripts and the two converted ones
    need `launch.py push` first, and the first live use should be one short chain with few designs.

## Open questions

- Nine tools are blocked for everyone but their owner, because their Python interpreter sits under a home
  directory that is not traversable. The GUI reports this correctly, names the owner it found, and cannot fix
  it. The fix is `chmod 711 ~/.local` on the owner's account. (See "When a tool will not run" above.)
- The AF3 weights have their own terms of use. Whether shared lab use is covered is a question for the PI, not
  for this code.
- `health` can only prove the colleague case when a colleague runs it. Everything here is written from one
  account's point of view until that happens.
