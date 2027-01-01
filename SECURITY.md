# Security

Report a vulnerability [in private](https://github.com/SaladDay/teem/security/advisories/new), not in an issue. You get an answer within a
week. Only the newest version is fixed.

What we promise, and what we want to hear about when it does not hold:

- The web page, OpenCode's server and the tools of the agents listen on this machine only, and nobody sees or does anything there without a key.
- Your own OpenCode settings, sessions and keys are read, never changed.
- Your keys and all conversations, which are in the folder of a run, can be opened by your user only.

What we do not promise. Each agent has a folder of its own, but nothing holds it there. Teem is not a sandbox:

- An agent runs commands with the rights of your user. What it reads (a web page, a file, an issue) can talk it into something. For work on
  things you do not trust, run the whole program in a virtual machine.
- The folder of a run holds your keys and everything that was said. Treat it like a password file, and do not attach it to an issue.
- The address that `teem web` prints has the key in it. Whoever has it can read your API keys and has a shell as you.
- Going on with a run loads Python objects from its folder, and `teem enter` starts the program that is named there. A folder made by somebody
  else can run anything on your machine.

## A fence

Most of what goes wrong is no attack, but a mistake. On Linux, with the package `bubblewrap`, this runs the same program so that it can write only
into the folder you are in, and reaches neither Docker nor your other programs:

```bash
bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid --tmpfs /tmp --tmpfs /run \
  --ro-bind-try /run/systemd/resolve /run/systemd/resolve --bind "$PWD" "$PWD" python program.py
```

Add `--bind ~/.cache ~/.cache` for uv and pip, and `--tmpfs ~/.docker` if you have Docker Desktop, whose socket is there. Inside, agents can still read your files, use the network and disturb each other. `teem` and
`teem web` work from outside. Newer versions of Ubuntu may not let normal users do this.

Without bubblewrap, a rule in OpenCode stops the ordinary commands, though not a script that calls them. It holds for the agents whose class comes from this one:

```python
class Careful(Agent):
    harness = OpenCode(config={"permissions": [
        {"action": "shell", "resource": "docker *", "effect": "deny"},
        {"action": "shell", "resource": "pkill *", "effect": "deny"},
    ]})
```
