# pipeline_plain lab kit

A protein-design toolbox for the Duke DCC cluster, with a local console: a web page on your own
machine for your runs, their outputs, and what each tool needs in order to work for you.

**Already have the folder? Read [START_HERE.md](START_HERE.md).** Double-click the launcher for your
system and answer the setup questions. It checks for Python and offers to install it if the machine
has none. You do not need Claude, and you do not need to know what a virtual environment is.

Everything below is only about getting the folder onto a computer.

## Getting the code from GitHub

The kit lives at **https://github.com/SilasPA123/pipeline_plain_labkit**. It is private on purpose: it
describes where the lab's installs live on the cluster.

You do **not** need the `gh` command. `gh` is GitHub's optional extra CLI; if you see
`gh: command not found` or `'gh' is not recognized`, ignore it and use `git` as below.

### 1. Make sure you have access

A private repository you have not been added to answers **404 Repository not found**, not "permission
denied", so the usual conclusion ("I typed the URL wrong") is wrong. Before anything else:

1. Ask Silas to add your GitHub username as a collaborator. Send him the username, not your email.
2. Accept the invitation. It arrives by email, and it is also waiting at
   https://github.com/SilasPA123/pipeline_plain_labkit/invitations while you are signed in.
3. Open https://github.com/SilasPA123/pipeline_plain_labkit in a browser. If you can read this page
   there, your account has access. If you cannot, nothing below will work yet.

Signed in to more than one GitHub account in that browser? The one that matters is the one the
invitation was sent to.

### 2. Install git

Check first, in a terminal (PowerShell, Terminal, or any shell):

    git --version

If it prints a version, skip this step.

| System | How |
|---|---|
| Windows | `winget install --id Git.Git -e` in PowerShell, or the installer from https://git-scm.com/download/win if `winget` is not recognized either. Accept the defaults; they include the credential helper that signs you in through the browser |
| macOS | run `git --version` and accept the Command Line Tools prompt, or `brew install git` |
| Linux | `sudo apt install git` (Debian, Ubuntu) or `sudo dnf install git` (Fedora, RHEL) |

Then **close the terminal and open a new one**. A window that was already open keeps the PATH it started
with, so it will go on saying `git is not recognized` no matter what you install. This is the first thing
to try when an install seems to have done nothing.

One more Windows trap worth knowing: GitHub Desktop carries its own private copy of git and does not put
it on the PATH. So a machine can clone perfectly well with Desktop's buttons and still answer
`'git' is not recognized` in a terminal. Do not point your PATH at that copy; Desktop moves it on every
update and your PATH breaks silently. Install Git for Windows as above, which stands on its own.

Nothing in the kit itself ever runs git: it is needed only to get this folder and to update it. Once the
folder is on your machine, the launcher and the console work on a computer with no git at all.

### 3. Get the folder

Pick **one** of these. Put the folder somewhere permanent, for example `C:\Users\<you>\PipelinePlain`
or `~/PipelinePlain`. Not in Downloads, and avoid paths with spaces.

**a. GitHub Desktop (Windows and macOS, no terminal).** Install https://desktop.github.com, sign in
when it asks, then File, Clone repository, GitHub.com tab, pick `pipeline_plain_labkit`, choose where
it goes, Clone. This is the easiest route and it handles the sign-in for you.

**b. git clone over HTTPS (any system).**

    git clone https://github.com/SilasPA123/pipeline_plain_labkit.git

The first time, git asks who you are. On Windows and macOS a browser window opens, you sign in to
GitHub, and that is the end of it: the answer is stored and you are never asked again. On Linux there
is usually no browser helper, so use a token or ssh (see "If the sign-in will not work").

**c. Download a ZIP (last resort).** On the repository page: the green **Code** button, then Download
ZIP, then unzip it. It works, but it is not a clone, so there is no `git pull`: every later version has
to be downloaded and unpacked by hand, and you have to remember which files you changed. Use a or b if
you can.

### 4. Getting later versions

From inside the folder:

    git pull

That is the whole update path, and it is why cloning beats a ZIP. It is safe: your profile
(`cluster_profile.json`), your `outputs/` and the virtual environment are not tracked by git, so a pull
never touches them. If git refuses because you edited a tracked file, either keep your version with
`git stash`, pull, then `git stash pop`, or throw your version away with
`git checkout -- <the file git named>`.

### If the sign-in will not work

Two routes that do not depend on a browser popup. Either is fine; ssh is the sturdier one.

**ssh keys.** The same idea as your cluster key, for GitHub.

    ssh-keygen -t ed25519 -C "github"            # press Enter at every question
    # Windows: type %USERPROFILE%\.ssh\id_ed25519.pub
    # macOS, Linux: cat ~/.ssh/id_ed25519.pub

Paste what that printed into https://github.com/settings/keys, New SSH key. Then:

    ssh -T git@github.com                        # should greet you by username
    git clone git@github.com:SilasPA123/pipeline_plain_labkit.git

**A token instead of a password.** GitHub stopped accepting account passwords for git on 13 August
2021, so a token takes that place. At https://github.com/settings/tokens choose
**Tokens (classic)**, Generate new token, tick the **`repo`** scope, and copy the value once (it is
shown only then). Clone as in 3b and paste the token when git asks for a password; your username is
your GitHub username.

Use a classic token here, not a fine-grained one. A fine-grained token reaches only resources owned by
the single account you point it at, and GitHub's own
[token documentation](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
lists contributing to a repository where you are a collaborator as a current limitation, with classic
tokens as the answer. GitHub says it is working on closing that gap, so if you are reading this much
later, check that page again. Treat the token
like a password, and if the terminal keeps asking for it on Linux,
`git config --global credential.helper store` will remember it, in a plain text file in your home
directory, which is a real tradeoff and your call.

### Error messages and what they mean

| What you see | What it is |
|---|---|
| `gh: command not found`, `'gh' is not recognized` | You do not need `gh`. Use `git clone` (3b) |
| `remote: Repository not found`, 404 | Your account is not on the collaborator list yet, or the browser or git is signed in as a different GitHub account. Go back to step 1 |
| `fatal: Authentication failed`, `support for password authentication was removed` | Your account password is not accepted. Use the browser sign-in, a token, or ssh |
| `Permission denied (publickey)` | The ssh route, with the key not yet on https://github.com/settings/keys |
| Windows keeps using the wrong account | Control Panel, Credential Manager, Windows Credentials, delete the `git:https://github.com` entry, then clone again |
| macOS keeps using the wrong account | Keychain Access, search `github.com`, delete the internet password, then clone again |
| `git: command not found`, `'git' is not recognized` | Step 2. If you just installed it, open a NEW terminal |
| None of the above | Ask Silas for a copy of the folder. It is lab code, not a secret |

### If you do want `gh`

Nothing in the kit needs it, but it is pleasant. `winget install --id GitHub.cli` on Windows,
`brew install gh` on macOS, https://github.com/cli/cli#installation elsewhere. Then `gh auth login`
once per computer, `gh auth status` to see who you are, and
`gh repo clone SilasPA123/pipeline_plain_labkit`.

## Once you have the folder

| | |
|---|---|
| [START_HERE.md](START_HERE.md) | Install and first run |
| [docs/PIPELINE_GUIDE.md](docs/PIPELINE_GUIDE.md) | What the pieces are and how to launch work |
| `python setup.py` | The setup, step by step, in a terminal. The launcher offers to run it for you |
| [CLAUDE_SETUP_PROMPT.md](CLAUDE_SETUP_PROMPT.md) | The same setup for people who do use Claude Code |
| [CLAUDE.md](CLAUDE.md) | Rules and architecture, loaded automatically if you use Claude Code here |
| the console's Pipeline tab | Build a whole funnel: describe the binder once (it is translated into each generator's own spelling), pick what does backbone generation, sequence design and structure validation, and add the filters between them. A flowchart shows what every step does and what joins it to the next; the steps are queued in order, each waiting for the one before it. The presets start from a funnel this group already runs, filters and thresholds included, and each says what it leaves out |
| `plain-console.sh --demo` | A look at the console with no cluster and no setup: made-up jobs and results, a banner saying so, and nothing can be submitted. On Windows, `"Plain Console.bat" --demo` |

Everyone runs it as themselves: your own NetID, your own ssh key, your own directories on the cluster.
There is no shared server and nothing here holds a credential. Your profile (`cluster_profile.json`) is
created locally by the setup and is not tracked.
