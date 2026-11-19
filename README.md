# pipeline_plain lab kit

A protein-design toolbox for the Duke DCC cluster, driven through Claude Code, with a local console
(a web page on your own machine) for your runs, their outputs and what each tool needs.

**New here? Read [START_HERE.md](START_HERE.md).** It is three steps: clone this repository, let Claude
Code set the machine up, then double-click the launcher for your system.

| | |
|---|---|
| [START_HERE.md](START_HERE.md) | Install and first run |
| [docs/PIPELINE_GUIDE.md](docs/PIPELINE_GUIDE.md) | What the pieces are and how to launch work |
| [CLAUDE_SETUP_PROMPT.md](CLAUDE_SETUP_PROMPT.md) | The one-time setup Claude follows |
| [CLAUDE.md](CLAUDE.md) | The rules and context Claude loads in this folder |

Everyone runs it as themselves: your own NetID, your own SSH key, your own directories on the cluster.
There is no shared server and nothing here holds a credential. Your profile (`cluster_profile.json`) is
created locally by the setup and is not tracked.

Private on purpose: it describes where the lab's installs live on the cluster.
