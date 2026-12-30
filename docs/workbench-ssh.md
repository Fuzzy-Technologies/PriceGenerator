# Verify a Workbench preview over SSH

[Русская версия](workbench-ssh-ru.md) · [Terminal Workbench](terminal-workbench.md)

## Offline PTY check

From the checkout, install the candidate with `[terminal-png,test]` and run the
existing pytest acceptance profile on Linux.

```bash
python -I -m pytest -q -s --import-mode=importlib --acceptance --acceptance-profile=posix-pty
```

This launches the Workbench in a local PTY and observes terminal output under
positive, negative and unanswered capability queries and `NO_COLOR=1`.
It verifies emitted Sixel bytes or text, a real F2 refresh, resize and terminal
restoration. It requires no SSH server. Record actual remote rendering in the
separate manual acceptance case.

## Windows Terminal and a Linux host

Remote SSH acceptance is **SKIP**, pending an authorized Linux test environment
and a Sixel-capable Windows Terminal session.

1. Connect from Windows Terminal with OpenSSH using `ssh -t` and your
   authorized destination. Start outside `tmux`, with X11 forwarding off.
   Install the exact candidate wheel with `[terminal-png]` in a clean Python
   environment and work in a new directory outside the checkout.
2. Run `unset NO_COLOR`, then `python -m pricegenerator.workbench --preview png`.
   Enter seed 42, 160 candles, 60 seconds, model `regime_v3` and RNG `pcg64`.
   At 80×24 press F2 and verify a visible inline image with candles and
   volume. Change the seed to 73 and press F2 again. Verify the fresh first-48
   preview, resize to 120×32 and back, and check focus, redraw and absence of
   stray escape sequences at both sizes.
3. Save the settings with F5. Edit the seed, reopen the saved preset with F6
   and verify the restored seed. Export with F3, then quit with Ctrl+Q.
   Check the returned shell prompt, cursor and input echo. With the default
   prefix, run these commands on the remote host.

   ```bash
   python -m pricegenerator replay scenario.json --chunk-size 37 --output remote-replay.csv
   cmp scenario.csv remote-replay.csv
   ```

4. Repeat startup and F2 with
   `NO_COLOR=1 python -m pricegenerator.workbench --preview png`. Check the
   text chart and clean exit. Separately repeat on a client that lacks Sixel
   with `NO_COLOR` unset to verify automatic fallback. If `tmux` is available,
   repeat in it and record its actual capability and displayed result.

For each path, record PASS, FAIL or SKIP with a reason. Keep the candidate
version and SHA-256, Linux and Windows versions, Windows Terminal and SSH
client versions, PTY sizes, relevant terminal settings, startup and F2
times, and sanitized client screenshots at 80×24 and 120×32. Omit hostnames,
usernames and credentials. A PNG mode label or a saved PNG does not confirm
the inline client rendering.

If the probe cannot establish Sixel support, use the automatic text fallback
or select `--preview text` for a new session. For an empty or corrupted
preview inside a multiplexer, repeat directly over SSH and record both paths.
