# Setup prompt for Claude Code: install bd_kit_lab on this machine

You (Claude Code) are going to set up the "plain" protein-design toolbox for the person sitting at this computer, connect it
to the Duke DCC cluster, and leave behind the context you will need to operate it in later sessions.

There is also `setup.py`, which does these same phases as a terminal wizard for colleagues who do not have Claude.
Do NOT just run it: you are here because the person has you, and the value you add is judging what to do when a step
does not go as written (a key that exists but is not installed, a lab directory nobody can write to, a tool blocked by
somebody else's permissions). Use it as the specification of the happy path, and keep its properties: every cluster
write described and confirmed first, and the key install left to the person because of the Duo prompt.

Read first, in this order: `CLAUDE.md` (rules and architecture), `docs/PIPELINE_GUIDE.md` (plain-language overview).
Then work through the phases below IN ORDER. Do not skip a phase and do not batch phases together.

## Ground rules for this setup
- Talk to the person in their language (English or Portuguese). Keep messages short: what you are about to do, whether it is
  local or on the cluster, and what you need from them.
- **Stop and ask before anything that writes on the cluster** (creating directories, copying files, submitting a job). Read-only
  commands are fine. At each checkpoint marked CONFIRM, wait for an explicit yes.
- Some steps need the person to act themselves (password, Duo two-factor prompt, choosing a directory). Tell them exactly what to
  type. In Claude Code they can run a command inside this session by prefixing it with `!`.
- Never print, copy, upload or commit a private key. Showing the public key (`.pub`) is fine.
- If a step fails twice, stop, show the error, say what you think it means and what you tried, and ask. Do not loop.
- Do not modify, copy or change permissions of anything under other people's directories on the cluster. If something is
  inaccessible, record it and move on (Phase 5 explains how).
- Do not publish anything or contact anyone outside this machine and the cluster.

## Phase 0: Orientation (local, read-only)
1. Detect the OS and shell. On Windows use PowerShell for every `launch.py`/`plain_api.py` call (Git Bash rewrites arguments
   that start with `/`; if you must use it, `export MSYS_NO_PATHCONV=1`). On macOS/Linux use the default shell.
2. Check Python: `python --version` (3.9 or newer; `python3` on macOS/Linux). The toolbox itself is standard-library only.
   Check `ssh -V` and `scp` exist. If Python or OpenSSH is missing, tell the person how to install it and stop.
3. Confirm this folder is where the person wants to keep the toolbox permanently. A good place is a normal local folder such as
   `C:\Users\<you>\bd_kit_lab` or `~/bd_kit_lab`, not a temporary download folder, not a path with spaces. If they want
   it elsewhere, ask them to move the folder and restart Claude Code inside it. Do not move it yourself.
   **Keep the folder named `bd_kit_lab`.** That is not cosmetic. `setup.py` calls `write_profile` without
   `repo=`, and `plain/profile.py` then takes `Path(out).resolve().parent.name`, so THE FOLDER NAME BECOMES
   the name of this person's own directory on the cluster. A folder called `bd_kit` therefore builds a cluster
   directory called `bd_kit`, which is the OTHER kit's name, and two kits sharing one directory in one account is
   the failure this repo was restructured to prevent: neither push uses `--delete`, so the directory becomes the
   union of both and the last pusher wins on a shared filename, with no error. This line said `bd_kit` until
   2026-12-08 while `START_HERE.md` said `bd_kit_lab`, so the two front doors contradicted each other.
4. Ask the person, in ONE message, for: (a) Duke NetID, (b) whether they already have an SSH key for the cluster,
   (c) whether they connect from campus or off campus (off campus may need the Duke VPN; if the connection in Phase 2 times
   out, say so and ask), (d) which lab or group directory they normally use on the cluster.

## Phase 1: Local checks (no cluster)
1. Create the console's virtual environment FIRST, because a third of the test suite lives behind it. Either run the
   launcher for this platform (`Plain Console.bat`, `plain-console.command`, `plain-console.sh`), which creates
   `ui/.venv`, installs `ui/requirements.txt` and then stops because there is no profile yet, or do it by hand:
   `python -m venv ui/.venv` then `ui/.venv/Scripts/python -m pip install -r ui/requirements.txt`
   (`ui/.venv/bin/python` on macOS and Linux). It needs the internet, about a minute and about 50 MB.
2. `ui/.venv/Scripts/python tests/run_tests.py --strict` (or `ui/.venv/bin/python ...`). It must end with
   `skipped 0`. Do NOT use `python -m unittest discover -s tests/unit` for this check: without FastAPI it prints
   `OK (skipped=50)`, and those 50 are the whole console (typed form, preflight, submit, outputs, cancel). A skip
   is not a pass.
3. `python -m py_compile launch.py plain_api.py setup_profile.py`.
4. Report the result in one line, including the skipped count. If the venv cannot be created (no internet, blocked
   proxy), say so plainly, note that the console is unavailable on this machine, run the suite with the system
   Python anyway, and go on with the command line only.

## Phase 2: SSH access to dcc-login.oit.duke.edu (the cluster; the person does the interactive part)
The toolbox calls `ssh` with `BatchMode=yes`, so it needs key authentication that works without any prompt.
If the kit was downloaded with the bootstrap prompt, SSH already works: run the test in step 2, and skip the rest if it prints `ok`.
1. Check for `~/.ssh/id_ed25519` and `~/.ssh/id_ed25519.pub`. If absent, create a key (ask first):
   `ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ""`
   A key with no passphrase is the simplest. A key WITH a passphrase works only if it is loaded in an ssh-agent; otherwise every
   call fails under BatchMode. Let the person choose and explain the trade-off in two sentences.
2. Test: `ssh -o BatchMode=yes -o ConnectTimeout=15 <netid>@dcc-login.oit.duke.edu "echo ok; hostname"`.
   - `ok`: go to Phase 3.
   - `Permission denied`: the public key is not registered yet. It does NOT go in `~/.ssh/authorized_keys` on the cluster:
     the DCC's sshd uses `AuthorizedKeysCommand /usr/local/bin/ldap-authkey.sh`, which reads the `sshPublicKey` attribute from
     `idms-authdir.oit.duke.edu`, and the two paths its `AuthorizedKeysFile` names (`/var/lib/ssh/<netid>/authorized_keys` and
     `/<netid>/.ssh/authorized_keys`) cannot be created by an ordinary user. Appending to the home file is a no-op there.
     Tell the person to register it themselves, because it needs their NetID password and a Duo prompt: open
     <https://idms-web-selfservice.oit.duke.edu/advanced>, find "Manage Your Public SSH Keys", then "See More about SSH keys",
     paste the contents of `~/.ssh/id_ed25519.pub` into the new-key box and click "Add Key". Print the public key for them to
     copy. Then repeat the test; it can take a moment to propagate.
   - Timeout: ask about VPN or network, do not retry in a loop.
3. Optional but recommended: add a `Host dcc-login.oit.duke.edu` block with `User <netid>` and `IdentityFile` to `~/.ssh/config`
   (show the block, ask, then write it).

## Phase 3: Choose and verify the cluster working directory (read-only first)
The toolbox writes runs, copies of small binaries and caches into one directory of the person's own. It must be writable by them
and have room for outputs (several GB to tens of GB over time). The 25 GB home directory fills quickly; prefer a lab or group
directory the person already uses if they have one.
1. Run over ssh, read-only: `echo $HOME; df -h $HOME | tail -1; ls -ld /hpc/group/dhvi 2>&1 | head -1; ls /hpc/group/dhvi 2>&1 | head -20; ls -d /cwork/<netid> 2>&1`.
   Look at the lab directory the person named in Phase 0 and at what exists for their NetID. Do NOT run `du` on a whole group
   directory.
2. Propose `<workdir>` (an absolute path under their own space, e.g. `<their dir>/plain`) and show free space. If you cannot tell
   whether they can write there, test only inside the directory they own (`test -w <parent> && echo writable`).
3. **CONFIRM** with the person: the exact `<workdir>` and the scratch location (default `/cwork/<netid>/scratch/plain`; if
   `/cwork/<netid>` does not exist, ask them for the scratch path they use).

## Phase 4: Write the profile (local)
1. `python setup_profile.py --netid <netid> --workdir <workdir>` (add `--key <path>` if the key is not `~/.ssh/id_ed25519`).
   This creates `cluster_profile.json` locally from `site_profile.json` and replaces every per-user path. If a non-default scratch
   path was chosen, edit `runs.scratch_dir` in `cluster_profile.json` (show the diff first).
2. Check that `ssh.user`, `ssh.remote_repo_dir`, `runs.*` and `tools.af3.msa_cache_dir` all point to THIS person's paths and that
   none contains another user's NetID. The `tools.*` paths legitimately point to shared installs owned by the lab; leave them.
3. `python launch.py tools` must list the tools. `python plain_api.py me` must show the person's NetID.

## Phase 5: Create the directories, then find out what this person can actually use
1. **CONFIRM**, then create the person's own directories in one ssh call:
   `mkdir -p <workdir>/plain_runs <workdir>/plain_bin <workdir>/msa_cache <repo_dir> /cwork/<netid>/scratch/plain`,
   where `<repo_dir>` is whatever `ssh.remote_repo_dir` says in the profile you just wrote. Read it from the file
   rather than typing a name: it is `<workdir>/<the folder this kit was cloned into>`, so two kits on one account
   never share a directory, which is how one pipeline ended up running another's entrypoint for weeks.
2. `python plain_api.py health`. This tests every path in the profile AS THIS USER (read, execute, write) and gives each tool a
   status: `ok`, `blocked` (exists but this user cannot read or execute it), `missing`, `unwired`.
   Also run `python plain_api.py runs --days 7` and `python plain_api.py queue`.
3. Write `docs/ACCESS_REPORT.md` locally: date, NetID, `user_paths_ok`, a table tool -> status -> problems. For the
   "what to do" column do NOT write your own sentence: `health` already attaches an `advice` block per tool (cause,
   action, whom to ask, what is usable instead), built from the failure, the owner of the directory that is actually
   closed, and the registry. Copy that. It is the same sentence the console and the preflight show, and inventing a
   second one is how two different instructions for the same problem end up in circulation. Do not attempt fixes.
   Two paths are empty in the shipped profile on purpose (`protonpotts.hbplus_path`, `pyrosetta.env_path`): they live
   under another person's directory, so the kit does not carry them. Those tools report `missing` with an `UNSET`
   problem until the person asks the lab for the path and puts it in `cluster_profile.json`.
4. Tell the person plainly which tools they can use today and which they cannot. Group them by purpose (design, sequence,
   structure prediction, scoring).
5. If `user_paths_ok` is false, stop: the working directory is not writable or does not exist. Fix that before going on.

## Phase 6: Put the cluster-side scripts in place and run one harmless job
1. **CONFIRM**, then `python launch.py push` (copies `scripts/` into `ssh.remote_repo_dir`; it writes only in their own space).
2. **CONFIRM**, then `python launch.py setup-bin` (dry listing) and, after they agree, `python launch.py setup-bin --yes`. This
   copies about 30 MB of CPU utilities (mmseqs, cd-hit, seqkit) into `<workdir>/plain_bin` and makes the copies executable.
3. Smoke test on a CPU node (no GPU, tiny): dry run first and show it:
   `python launch.py run seqkit --cpu -p infile=tests/smoke.fasta -p 'args=stats $IN' --label setup_smoke`
   (single quotes, so the shell does not expand `$IN`; the job script defines it.)
   After the person agrees, add `--submit`. Note the run id it prints (or read it with `plain_api.py runs --days 1`).
4. Follow it through the API: `plain_api.py runs`, then `plain_api.py log <run_id>` until the state is COMPLETED, then
   `plain_api.py outputs <run_id>`. Success means the log ends with `== finished rc=0` AND shows the seqkit stats table.
   Exit status alone is not success. If it fails, show the log tail and diagnose; do not resubmit more than once without asking.
5. Do NOT submit a GPU job during setup unless the person asks for it. Their first real GPU run happens in a normal session,
   with their own target, following the workflow in `CLAUDE.md`.

## Phase 7: Leave the context behind
1. Create `projects/` (if absent) with a `projects/README.md` of three lines: one folder per project, each with `LOG.md`
   (run ids, parameters, results, decisions) and its inputs.
2. Save to your persistent memory, if you have one, short entries (not secrets): this person's NetID and cluster `<workdir>`,
   that the toolbox lives in this folder, that `CLAUDE.md` holds the rules, the date of the access report, and which tools are
   usable for them. Also save that every `--submit` needs fresh approval.
3. Suggested, optional: offer to add an allow-list so read-only commands do not prompt each time. Create
   `.claude/settings.json` with exactly this content only if the person agrees:
   ```json
   {
     "permissions": {
       "allow": [
         "Bash(python plain_api.py:*)",
         "PowerShell(python plain_api.py:*)",
         "Bash(python launch.py tools:*)",
         "PowerShell(python launch.py tools:*)",
         "Bash(python launch.py recommend:*)",
         "PowerShell(python launch.py recommend:*)"
       ]
     }
   }
   ```
   Never add `launch.py run`, `ssh`, `scp` or `sbatch` to an allow-list: submissions must always ask.
4. Show them the console (the venv already exists from Phase 1). They start it by double-clicking the launcher for
   their platform: `Plain Console.bat` on Windows, `plain-console.command` on macOS, `plain-console.sh` on Linux.
   It opens `http://127.0.0.1:8765` in the browser and the window it leaves open is the server log; closing that
   window stops it. The page has: the runs with their logs, the outputs and the parsed results, a Tools screen that
   says per tool why it will not run and what to do, and a New run form that renders the exact sbatch, runs the
   preflight and can submit. Tell them three things about it: it binds to 127.0.0.1 only and every call carries a
   token embedded in the page, so another site in the same browser cannot drive it; everything it reads goes through
   a transport that refuses to write; and a submit from the page is a real job on their account, with their own
   approval, exactly like one from here. If they want a console that cannot submit at all, the launcher passes its
   arguments through: `plain-console.sh --read-only`.
5. Final message to the person, five lines maximum: what works, what is blocked and who to ask, where the access report is, the
   one-line way to start a new run ("tell me the target and goal"), and where the guide is (`docs/PIPELINE_GUIDE.md`).

## If something goes wrong
- `ssh` hangs or times out: network or VPN. Do not retry in a loop; ask.
- `Permission denied (publickey)`: key not installed or wrong key path. Re-do Phase 2.
- `health` shows `cluster_unreachable`: same as above.
- A tool is `blocked`: expected for some tools (see `CLAUDE.md`); it is an access question for the install owner.
- A job sits PENDING: `plain_api.py queue` shows who holds the partition. Waiting is normal on a shared small partition.
- Anything that looks like it would delete or overwrite data you did not create: stop and ask.
