# pipeline_plain lab kit

A protein-design toolbox for the Duke DCC cluster, with a local console: a web page on your own
machine for your runs, their outputs, and what each tool needs in order to work for you.

**New here? Read [START_HERE.md](START_HERE.md).** Clone this repository, double-click the launcher for
your system, and answer the setup questions. You do not need Claude, and you do not need to know what a
virtual environment is.

| | |
|---|---|
| [START_HERE.md](START_HERE.md) | Install and first run |
| [docs/PIPELINE_GUIDE.md](docs/PIPELINE_GUIDE.md) | What the pieces are and how to launch work |
| `python setup.py` | The setup, step by step, in a terminal. The launcher offers to run it for you |
| [CLAUDE_SETUP_PROMPT.md](CLAUDE_SETUP_PROMPT.md) | The same setup for people who do use Claude Code |
| [CLAUDE.md](CLAUDE.md) | Rules and architecture, loaded automatically if you use Claude Code here |

Everyone runs it as themselves: your own NetID, your own ssh key, your own directories on the cluster.
There is no shared server and nothing here holds a credential. Your profile (`cluster_profile.json`) is
created locally by the setup and is not tracked.

Private on purpose: it describes where the lab's installs live on the cluster.
