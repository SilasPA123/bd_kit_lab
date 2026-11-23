# pipeline_plain: a short guide for lab members

This guide explains, in plain language, what the toolbox is, how it is built, what the API is for, and how to ask
Claude Code to start new design runs. You do not need to read the code. Claude reads it for you.

## 1. What it is

pipeline_plain is a **toolbox for protein design on the Duke DCC cluster**. It is not one fixed pipeline. It is a set of
independent steps (tools). For each problem you pick the tools you need, run them one at a time, look at the result, and
decide the next step.

Examples of tools: RFdiffusion (RFD1, RFD3, RFD4) and BindCraft to generate binders, ProteinMPNN to design sequences,
AlphaFold3 / AlphaFast / ESMFold2 / Boltz to predict structures, and small utilities such as MMseqs2 and seqkit.
`python launch.py tools` lists everything, with what each tool needs and returns.

Everything runs on the cluster as an `sbatch` job. Your laptop only prepares inputs, sends the job, and reads results back.

## 2. The big picture

```
 YOUR MACHINE                                    DUKE DCC CLUSTER (SLURM)
 ------------                                    ------------------------
 Claude Code  --reads rules-->  CLAUDE.md
      |
      |  python launch.py run <tool> ...         shared installs (read/execute only)
      v                                          /hpc/group/...  rfd3, af3, mpnn, ...
 launch.py -> adapter writes the job script            ^
      |                                                | used by
      |  ssh + scp (your key, your NetID)              |
      +----------------------------------------> YOUR directory (<workdir>)
      |                                            plain_runs/<run_id>/
      |  python plain_api.py ...  (read-only)        |   inputs/   what you sent
      +<---------------------------------------      |   out/      what the tool made
        runs, logs, queue, files                     |   job.sbatch  the exact script
                                                     |   slurm_<jobid>.log
```

Three ideas to remember:

1. **Each person uses their own account.** Your NetID, your SSH key, your directory. Nothing is shared except the tool
   installs, which everyone can read and run but nobody except the owner can change.
2. **A run is just a folder.** Every run gets an id like `20261111_143000_rfd3_myproject` and its own directory with its inputs,
   outputs, log and the exact script that was submitted. Nothing is hidden in a database.
3. **Nothing is submitted by accident.** `launch.py run` prints the job (a "dry run") unless you add `--submit`, and Claude asks
   you before every submission.

## 3. What is in the folder

| Path | What it does |
|---|---|
| `CLAUDE.md` | The rules and architecture that Claude loads automatically in this folder |
| `CLAUDE_SETUP_PROMPT.md` | The one-time setup prompt (Claude follows it to install everything) |
| `launch.py` | Main command line: pick tools, dry-run or submit jobs, push scripts |
| `plain_api.py` | **Read-only** command line to see runs, logs, queue, outputs, and to download results |
| `site_profile.json` | Template with the shared tool locations on the cluster |
| `setup_profile.py` | Creates your own `cluster_profile.json` (NetID, key, directories) from the template |
| `plain/` | The code: tool catalogue (`registry.py`), one adapter per tool (`adapters.py`), job rendering (`core.py`), API (`api.py`) |
| `scripts/` | Small scripts that run on the cluster inside a job |
| `optimization/` | Multi-round redesign of an existing binder (advanced, see its README) |
| `ui/` | Optional local web page (read-only) |
| `projects/` | Your own work: one folder per project with inputs and a `LOG.md` |
| `outputs/` | Files you downloaded from the cluster |

## 3b. Setting a machine up

`python setup.py`, or just double-click the launcher, which offers it. Nine steps, about five minutes, and it asks
before anything that writes on the cluster. One step it cannot do for you: adding your public key to your cluster
account needs your Duke password and a Duo approval, so it prints the exact line to run in another window and waits.
If you use Claude Code, `CLAUDE_SETUP_PROMPT.md` is the same setup with someone who can diagnose what goes wrong.

## 4. The API: what it is for

The API is the **read-only window** onto your runs. It answers "what is running, what finished, what did it print, what files
did it make" without being able to change anything. It has two forms:

- **Command line** (what Claude uses): `python plain_api.py <command>` prints JSON.
- **Local console**: double-click `Plain Console.bat` (Windows), `plain-console.command` (macOS) or `plain-console.sh`
  (Linux). The first run builds its own virtual environment inside the folder; after that it opens
  `http://127.0.0.1:8765`: your runs and their logs, the outputs and the parsed results, a Tools screen that says why a
  tool will not run and what to do, and a New run form that shows the exact `sbatch`, runs the preflight and can submit.
  It listens on your own machine only, every call carries a token embedded in the page, and everything it reads goes
  through a transport that cannot write. Start it with `--read-only` if you want one that cannot submit at all.
  Its **Pipeline tab** is where a whole funnel is built rather than one tool at a time; section 5b says what that means.

| Command | Answers |
|---|---|
| `health` | Which tools can **you** use? Tests every path as your account: `ok`, `blocked`, `missing` |
| `runs` | Your jobs of the last days: state (PENDING, RUNNING, COMPLETED, FAILED), tool, elapsed time |
| `queue` | Who holds the GPU partition right now (it is small and shared by the whole institute) |
| `log <run_id>` | Tail of the run's log |
| `script <run_id>` | The exact `sbatch` script that was submitted |
| `outputs <run_id>` | Files in the run's `out/` with sizes |
| `fetch <run_id>` | Download the outputs to `outputs/<run_id>/` (size-checked, can filter with `--only "*.csv"`) |

Why read-only matters: the API runs every cluster call through a filter that refuses submits, cancels, deletes and file
writes. The one exception is `fetch`, which is a plain download (scp) of one run's output folder to your machine after a size
check. You can let Claude watch your runs all day without any risk to your jobs or your data. Submitting is a separate,
deliberate command.

## 5. Running things with Claude Code

Open Claude Code **inside this folder**. It loads `CLAUDE.md` and knows the rules. First time only: tell it
"Read CLAUDE_SETUP_PROMPT.md and set this machine up". After that, talk to it about your science.

A typical session:

1. **You say what you want.** "I want de novo binders against the extracellular domain of UniProt P12345, around 60 to 90 residues,
   hotspots at residues 56 and 115."
2. **Claude prepares inputs.** It fetches the sequence from UniProt (never from memory), checks length and domain boundaries,
   gets or builds the structure, and saves them in `projects/<name>/`.
3. **Claude suggests a route.** From `python launch.py recommend binder`, for example RFD3 -> ProteinMPNN -> ESMFold2 screen
   -> AlphaFast validation, with the reason for each step and what is untested.
4. **Dry run.** Claude shows you the job script, the GPU and time it asks for, and the queue. You can change any parameter.
5. **You approve, Claude submits** with `--submit` and notes the run id in `projects/<name>/LOG.md`.
6. **Claude follows the run** with `plain_api.py` and tells you when it finishes or fails, with the log tail if it fails.
7. **Results.** Claude downloads only what is needed, parses the tables (ipTM, ipSAE, pDockQ, pLDDT, residue composition),
   validates with an independent predictor, and writes what it found in `LOG.md`.

Prompts that work well:

- "What tools can I use right now?" (it runs `health`)
- "What is running? Anything finished?" (it runs `runs` and `queue`)
- "Why did run 20261111_143000_rfd3_x fail?" (it reads the log and the script)
- "Show me the top 10 designs from that run by ipSAE and download only their structures."
- "Dry run only: AlphaFast on the sequences in projects/x/seqs.fa against my target."
- "Resume project x" (it reads `projects/x/LOG.md` and the run list)

## 5b. Pipelines: the three steps and the filters between them

A pipeline here is three steps and whatever you put between them:

1. **backbone generation** (RFD1, RFD3, RFD4, BindCraft, and the rest),
2. **sequence design** (ProteinMPNN, soluble weights, no fixed positions),
3. **structure validation** (AF3, AlphaFast, ESMFold2).

The filters are the part worth understanding, because they are what makes a funnel a funnel. Generation is
cheap and prediction is not, so what decides whether a campaign is affordable is what gets thrown away in
between, and on what grounds. Four are available, each an ordinary CPU job of its own:

| Filter | Where it goes | What it drops |
|---|---|---|
| `filter_backbones` | after a generator | a backbone whose binder does not reach the hotspots (CA to CA, 6.0 A, any one of them a pass) |
| `filter_seqs` | after ProteinMPNN | all but the best sequence per backbone, plus anything over a composition or length limit |
| `filter_structures` | after a predictor | anything under an ipTM, pLDDT, pTM or ranking-score floor, with the survivors' inputs re-emitted so a second predictor folds exactly them |
| `combine_targets` | after two predictors | the AND-gate: ranks by `min()` across targets, and a design that is missing on one side never passes |

One thing about the first of those is worth knowing, because it looks like a detail and is not. The hotspots
you write in the brief are residues of your target FILE, and the filter measures on the generator's OUTPUT. Those
are not always the same numbering: RFD3 hands the target back numbered from 1 whatever range it was pointed at.
So the brief's target range travels to the filter as well, and the hotspots are mapped onto each structure by
position, after checking that the target chain really has as many residues as the range. If nothing maps, the
stage says so and stops rather than reporting every design as a miss, which is what it did the first time a real
chain ran through it: a backbone contacting two of three hotspots at 5.3 and 5.9 A was dropped as "0 of the 0".

That last one is why "screen everything with ESMFold2, gate, then run AF3 only on what is left" is one run
here instead of two runs and a spreadsheet. Each filter writes a `report.tsv` saying what it kept, what it
dropped and why, so the funnel can be read afterwards.

Two honest limits. **ipSAE, pDockQ and the Ramachandran outlier fraction are not computed in this kit**, so no
filter offers them; the thresholds that do exist are the ones ported from pipeline_opt_v2's own scripts. And a
filter is a separate job, so changing a threshold and re-running it costs one CPU job and leaves the
generation alone, which is the point of making them stages rather than options on another tool.

The presets in the Pipeline tab are the lab's own funnels with their filters and thresholds already set
(`plain_funnel`, `opt_v2`, `bdark_validate` for a dual-target binder, and `quick_screen`, which has no filters
and says so). Each one also lists what the pipeline it is named after does that this kit does not, which is
the part to read before comparing your numbers with somebody else's.

## 6. Rules you will see Claude follow

- It always shows the dry run and asks before **each** submission.
- It never runs heavy work on the login node.
- It checks the queue and keeps your GPU use modest (one job at a time by default, a question before more).
- It never writes into, or changes permissions on, other people's directories. If a tool is `blocked`, it tells you whom to ask.
- It checks free space before downloading, and refuses very large downloads without your say-so.
- It never sends your sequences to public web services, and never uses your SSH key for anything but the cluster.
- It treats "exit code 0" as weak evidence and looks for the real output files.
- It says plainly what is verified and what is a hypothesis, and it flags preprint tools as such.

## 7. How to read results (short and honest)

- Predicted confidence scores (ipTM, ipSAE, pDockQ, pLDDT) are **model outputs, not binding**. Use them to rank and to
  discard, not to prove. A single number (ipTM alone) should not choose your shortlist.
- Re-validate designs with a predictor different from the one that generated them. In this lab's earlier work, a generator's own
  confidence correlated poorly with an independent AF3 prediction.
- Look at sequence composition. High alanine content in ProteinMPNN output has been a known failure mode.
- Keep the Histidine count and other properties that matter for your question as columns in your tables.
- AF3 weights are covered by their own terms of use. If you are unsure that your use is covered, ask your PI.

## 8. Troubleshooting

| Symptom | Likely cause and what to do |
|---|---|
| `Permission denied (publickey)` | The key is not on the cluster, or `ssh.key_path` is wrong. Redo the SSH step in the setup prompt |
| ssh hangs or times out | Network or VPN. Try again on campus or on the Duke VPN |
| `health` says `blocked` for a tool | That install is not readable or executable by you yet. Ask its owner. Do not work around it |
| `health` says `missing` | The path in the profile does not exist (moved or not installed). Report it to the owner |
| Job stays `PENDING` | The partition is busy. `queue` shows who holds it. This is normal on a small shared partition |
| Job `COMPLETED` but no output files | Exit 0 is not proof. Read the log. A populated output directory makes some tools skip work |
| Odd path like `C:/Program Files/Git/...` in an argument | Git Bash rewrote a `/hpc/...` path. Use PowerShell or set `MSYS_NO_PATHCONV=1` |
| `sbatch` complains about line endings | A script was written with Windows `\r\n`. The toolbox sends bytes to avoid it; keep that in new code |
| Download refused as too big | Narrow it with `--only "*.csv"` or check free disk space, then raise `--max-mb` |

## 9. Keeping the toolbox up to date

The kit is a snapshot (see the date in `CLAUDE.md`). Tool installs on the cluster belong to the lab members who built them,
and they can change. When something that used to work stops working, run `health` first. New versions arrive through git: run `git pull` in this
folder. Your own `cluster_profile.json`, `projects/`, `outputs/` and `ui/.venv` are not tracked, so a pull never touches
them. If `git pull` reports a conflict in a file you edited yourself, keep your copy and tell the person who maintains
the kit.
